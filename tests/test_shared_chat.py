"""End-to-end local messenger tests. Only synthetic actors and temporary profiles."""
from contextlib import closing
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import desk
import localmail
from demo_adapter import Offline
from march4.store import Denied, open_existing


def finish(*actions, at=None):
    choice = {"mode": "wait"} if at is None else {"mode": "at", "at": at}
    if actions:
        choice["actions"] = list(actions)
    return choice


class SharedChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="march-chat-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, LOCALAPPDATA=str(self.home),
                         MARCH_OPEN_GPT_KEY="", MARCH_OPEN_DS_KEY="")
        env.start()
        self.addCleanup(env.stop)
        settings = desk.defaults(True)
        settings["GPT"]["rpm"] = 600
        self.folder = desk.activate(
            desk.registry(self.home), self.home / "profile", self.home / "backup",
            settings, mode="synthetic", confirmed="合成验收", order=("A", "B"))
        self.assertEqual(desk.mutable(self.folder)["mode"], "synthetic")
        desk.control(self.folder, "resume", True)
        self.now = int(time.time())

    def turn(self, actor, *choices, expected="applied", advance=0):
        """Drive one eligible turn and return exactly the frames seen by the adapter."""
        self.now += advance
        seen = []

        def choose(frames):
            seen[:] = frames
            return choices[len(frames) - 1]

        with desk.Loop(self.folder, Offline(choose), clock=self.now) as loop:
            start = loop.c.execute("SELECT count(*) FROM host_turn").fetchone()[0]
            for _ in range(80):
                if not loop.pump():
                    time.sleep(0.03)
                row = loop.c.execute(
                    "SELECT actor,phase,reason FROM host_turn ORDER BY rowid LIMIT 1 OFFSET ?",
                    (start,)).fetchone()
                if row and row["phase"] not in ("reserved", "unknown"):
                    self.assertEqual((row["actor"], row["phase"]), (actor, expected), row["reason"])
                    self.assertEqual(len(seen), len(choices))
                    return seen
        self.fail("No completed synthetic turn")

    def directory(self):
        return {item["id"]: item for item in localmail.threads(self.folder)}

    def test_initiate_follow_up_and_restore(self):
        self.turn("A", finish({"op": "chat_open", "title": "Books", "body": "First"},
                              at=self.now + 20))
        self.turn("B", finish())
        thread, = set(self.directory()) - {"main"}
        self.assertEqual(self.directory()[thread]["title"], "Books")
        frames = self.turn("A", {"lookup": "chat_list"}, {"lookup": "chat_read", "thread": thread},
                           finish({"op": "chat_send", "thread": thread, "body": "Second"}),
                           advance=20)
        first, = frames[-1]["observation"]["result"]["items"]
        self.assertEqual(first["text"], "First")
        self.assertEqual(localmail.timeline(self.folder, "A"), [])
        self.assertEqual(self.directory()[thread]["unread"], 2)
        rows = localmail.timeline(self.folder, "A", thread=thread)
        self.assertEqual([(m["side"], m["text"]) for m in rows],
                         [("them", "First"), ("them", "Second")])
        self.assertEqual(rows[0]["id"], first["id"])
        self.assertEqual(self.directory()[thread]["unread"], 0)
        desk.control(self.folder, "stop")
        destination = self.home / "readback"
        desk.restore(desk.snapshot(self.folder), destination)
        self.assertTrue(desk.compare(self.folder, destination))
        with self.assertRaises(ValueError):
            desk.mutable(destination)

    def test_signed_letter_can_be_answered_later(self):
        self.turn("A", finish({"op": "letter_interrupt", "enabled": True}))
        self.turn("B", finish())
        key = localmail.post(self.folder, "A", "Pencil")
        self.turn("A", {"lookup": "inbox", "delivery": key},
                  finish({"op": "ack_letter", "delivery": key}, at=self.now + 30))
        second = localmail.post(self.folder, "A", "Paper")
        self.turn("A", {"lookup": "inbox", "delivery": second},
                  finish({"op": "ack_letter", "delivery": second},
                         {"op": "local_reply", "delivery": second, "body": "Blue"}, at=self.now + 30))
        # Existing, single-thread archives can be opened without rewriting previous messages.
        old = localmail.timeline(self.folder, "A")
        self.assertEqual([m["text"] for m in old], ["Pencil", "Paper", "Blue"])
        with closing(open_existing(self.folder / "working.db", readonly=True)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='dialogue_out'").fetchone())
        localmail.create_thread(self.folder, "Other")
        self.assertEqual(localmail.timeline(self.folder, "A"), old)
        frames = self.turn(
            "A", {"lookup": "chat_read", "thread": "main", "limit": 1},
            {"lookup": "chat_read", "thread": "main", "before": old[-1]["id"]},
            {"lookup": "chat_find", "thread": "main", "query": "pencil"},
            finish({"op": "chat_send", "thread": "main", "reply_to": key, "body": "Green"}),
            advance=30)
        latest, earlier, match = [v["observation"]["result"] for v in frames[1:]]
        self.assertEqual(latest["next"], old[-1]["id"])
        self.assertEqual([m["id"] for m in earlier["items"]], [key, second])
        self.assertEqual([m["id"] for m in match["items"]], [key])
        rows = localmail.timeline(self.folder, "A")
        self.assertEqual([m["text"] for m in rows], ["Pencil", "Paper", "Blue", "Green"])
        self.assertEqual([m["reply_to"] for m in rows[2:]], [second, key])

    def test_visitor_event_cannot_read_another_thread(self):
        self.turn("A", finish({"op": "letter_interrupt", "enabled": True}))
        self.turn("B", finish())
        other = localmail.create_thread(self.folder, "Other")
        key = localmail.post(self.folder, "A", "Here")
        localmail.post(self.folder, "A", "Elsewhere", thread=other)
        frames = self.turn("A", {"lookup": "chat_list"}, {"lookup": "chat_read", "thread": other},
                           finish())
        self.assertEqual(frames[0]["event"]["id"], key)
        items = frames[1]["observation"]["result"]["items"]
        self.assertEqual([m["id"] for m in items], ["main"])
        self.assertEqual(frames[2]["observation"]["error"], "unavailable")
        self.assertNotIn("Elsewhere", str(frames))

    def test_revoked_source_stays_hidden(self):
        self.turn("A", finish({"op": "letter_interrupt", "enabled": True}))
        self.turn("B", finish())
        key = localmail.post(self.folder, "A", "Shared note")
        self.turn("A", {"lookup": "inbox", "delivery": key},
                  finish({"op": "ack_letter", "delivery": key}, at=self.now + 10))
        self.turn("A", {"lookup": "chat_read"},
                  finish({"op": "chat_send", "thread": "main", "body": "Follow-up"},
                         at=self.now + 20), advance=10)
        self.assertEqual(self.directory()["main"]["unread"], 1)
        localmail.revoke(self.folder, key)
        self.assertEqual(self.directory()["main"]["unread"], 0)
        frames = self.turn("A", {"lookup": "chat_read"}, finish(), advance=10)
        self.assertEqual(frames[-1]["observation"]["result"]["items"], [])
        self.assertEqual([m["text"] for m in localmail.timeline(self.folder, "A")], ["Shared note"])

    def test_chat_permission_and_actor_scope(self):
        with self.assertRaises(Denied):
            localmail.timeline(self.folder, "B")
        settings = desk.config(self.folder)
        settings["chat"] = False
        desk.update(self.folder, settings)
        message = finish({"op": "chat_open", "body": "Unauthorized"})
        self.turn("A", message, expected="invalid")
        settings = desk.config(self.folder)
        settings["chat"] = True
        desk.update(self.folder, settings)
        self.turn("B", message, expected="invalid")
        self.assertEqual(list(self.directory()), ["main"])
        self.assertEqual(localmail.timeline(self.folder, "A"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
