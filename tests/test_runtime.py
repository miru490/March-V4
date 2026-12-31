"""Synthetic-only smoke tests. Every run starts with an empty temporary directory."""
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
for variable in ("MARCH_OPEN_GPT_KEY", "MARCH_OPEN_DS_KEY"):
    os.environ.pop(variable, None)

import channels
import connector
import desk
import release
import window
from demo_adapter import Offline, answer, submit
from march4.store import Denied, open_existing


class IsolatedRuntime(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="march-open-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = str(self.workspace)
        if old is None:
            self.addCleanup(os.environ.pop, "LOCALAPPDATA", None)
        else:
            self.addCleanup(os.environ.__setitem__, "LOCALAPPDATA", old)

    def create(self):
        base = window.prepare_demo()
        self.assertEqual(base, self.workspace / "MarchV4Open" / "demo")
        d = desk.find(desk.registry(base))
        self.assertTrue(d.is_relative_to(base))
        self.assertEqual(desk.mutable(d)["mode"], "synthetic")
        self.assertTrue(desk.readlife_from(d)["stopped"])
        return d

    def rows(self, d, sql):
        with closing(open_existing(d / "working.db", readonly=True)) as db:
            return [tuple(row) for row in db.execute(sql)]

    def run_until_quiet(self, d, choose=answer):
        with desk.Loop(d, Offline(choose)) as loop:
            for _ in range(60):
                if not loop.pump():
                    return
                time.sleep(0.12)
        self.fail("offline loop never became idle")

    def test_profile_separation(self):
        d = self.create()
        self.assertFalse(release.live_registry().exists())
        self.assertEqual(desk.find(desk.registry(window.prepare_demo())), d)
        self.assertEqual(self.rows(d, "SELECT count(*) FROM calls05"), [(0,)])
        self.assertEqual(self.rows(d, "SELECT count(*) FROM opening04"), [(0,)])
        self.assertEqual(self.rows(d, "SELECT count(*) FROM denied_hashes"), [(0,)])
        profile = desk.mutable(d)
        with self.assertRaises(ValueError):
            release.check_profile(dict(profile, release="another-release"))
        with self.assertRaises(ValueError):
            release.check_profile(dict(profile, registry=str(release.live_registry())))
        with self.assertRaises(ValueError):
            release.check_profile(dict(profile, transport="live"))
        with self.assertRaises((OSError, PermissionError)):
            connector.worker(d, "0" * 32, attempt={})
        self.assertFalse((d / "attempts").exists())

    def test_mail_snapshot_and_restore(self):
        d = self.create()
        desk.control(d, "resume", True)
        self.run_until_quiet(d)
        self.assertEqual(self.rows(d, "SELECT actor,mode FROM host_actor ORDER BY actor"),
                         [("A", "wait"), ("B", "wait")])
        with self.assertRaises(Denied):
            desk.localmail.post(d, "B", "offline")
        for i in range(2):
            text = f"离线测试 {i}\n第二行\n"
            event = f"{i + 1:032x}"
            delivery = desk.localmail.post(d, "A", text, event=event)
            self.assertEqual(desk.localmail.post(d, "A", text, event=event), delivery)
            self.run_until_quiet(d)
            thread = desk.localmail.chat(d, "A", with_status=True)
            self.assertEqual(len(thread), i + 1)
            self.assertEqual(thread[-1]["text"], text)
            self.assertTrue(thread[-1]["delivered"] and thread[-1]["signed"])
        self.assertFalse(desk.panel(d)["pending"])
        self.assertEqual(self.rows(d, "SELECT count(*) FROM desk_out"), [(2,)])
        desk.control(d, "stop")
        backup = desk.snapshot(d)
        restored = self.workspace / "readback"
        desk.restore(backup, restored)
        self.assertTrue(desk.compare(d, restored))
        with self.assertRaises(ValueError):
            desk.mutable(restored)

    def test_early_mail_and_no_replay(self):
        d = self.create()
        for text in ("hello", "second", "third"):
            desk.localmail.post(d, "A", text)
        desk.control(d, "resume", True)
        self.run_until_quiet(d)
        early = desk.localmail.chat(d, "A")
        self.assertEqual([m["text"] for m in early], ["hello", "second", "third"])
        self.assertTrue(all(m["delivered"] for m in early))
        previous = self.rows(d, "SELECT req FROM calls05 ORDER BY rowid")
        desk.control(d, "stop")
        desk.control(d, "resume", True)
        self.run_until_quiet(d)
        self.assertEqual(previous, self.rows(d, "SELECT req FROM calls05 ORDER BY rowid"))
        desk.control(d, "stop")

    def test_metered_partial_output(self):
        _, packet = submit({"mode": "wait"})
        obj = json.loads(packet)
        obj.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        result = channels.parse("GPT", channels.encode(obj), 200)
        self.assertEqual(result["state"], "no_decision")
        self.assertNotIn("answer", result)
        obj["usage"]["total_tokens"] += 1
        self.assertEqual(channels.parse("GPT", channels.encode(obj), 200)["state"], "usage")

    def test_missing_store_is_not_recreated(self):
        absent = self.workspace / "missing.db"
        with self.assertRaises(desk.sqlite3.Error):
            open_existing(absent, readonly=True)
        self.assertFalse(absent.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
