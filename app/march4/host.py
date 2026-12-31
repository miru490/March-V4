"""Durable offline scheduler. Only trusted adapters may use the host directly.

prepare -> dispatch -> finish are distinct durable boundaries. No model,
channel or other untrusted callback runs while holding a database transaction.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from . import basis, controls, hr_schema

from . import (
    agenda,
    archive,
    commitments,
    conditions,
    predicate_jobs,
    events,
    inbox,
    interaction,
    ledger,
    materials,
    rules,
    segments,
    switches,
    watch,
)
from . import directory, reentry, session, wire, work
from .choices import apply_actions
from .store import Conflict, Denied, Unavailable, canonical, digest, open_db, write

APPLICATION_ID = 0x4D415234  # MAR4
HOST_VERSION = 8
from release import GPT_MODEL as DEFAULT_MODEL
SCHEMA = """
CREATE TABLE IF NOT EXISTS host_settings (
  key TEXT PRIMARY KEY, value INTEGER NOT NULL
);
INSERT OR IGNORE INTO host_settings VALUES ('service',1);
CREATE TABLE IF NOT EXISTS host_actor (
  actor TEXT PRIMARY KEY, model TEXT NOT NULL, entry TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1,
  mode TEXT NOT NULL DEFAULT 'first' CHECK(mode IN ('first','at','wait','pause')),
  due INTEGER, my_space TEXT NOT NULL DEFAULT '{}',
  projection TEXT, projection_fault INTEGER NOT NULL DEFAULT 0,
  granted INTEGER NOT NULL DEFAULT 1, process_visible INTEGER NOT NULL DEFAULT 0,
  last_turn INTEGER NOT NULL DEFAULT 0,
  CHECK ((mode='at') = (due IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS host_turn (
  op TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES host_actor(actor),
  revision INTEGER NOT NULL, cause TEXT NOT NULL, delivery TEXT, ceiling INTEGER NOT NULL,
  phase TEXT NOT NULL CHECK(phase IN ('reserved','unknown','cancelled','applied','late','invalid')),
  prepared INTEGER NOT NULL, sent INTEGER, cost INTEGER, evidence TEXT,
  response_hash TEXT, packet_hash TEXT, reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS host_one_turn ON host_turn(actor,revision)
  WHERE phase IN ('reserved','unknown','invalid');
CREATE TABLE IF NOT EXISTS host_change (
  actor TEXT NOT NULL, revision INTEGER NOT NULL, mode TEXT NOT NULL, due INTEGER,
  origin TEXT NOT NULL, PRIMARY KEY(actor,revision)
);
"""

# An opportunity can still be open after its last receipt. Only show the
# operator (and the authorized process indicator) genuinely in-flight calls.
_IN_FLIGHT = """
    SELECT t.op,t.actor,t.cause,t.sent,t.ceiling,r.request_id
    FROM host_turn t LEFT JOIN model_request r ON r.turn=t.op
      AND r.step=(SELECT MAX(step) FROM model_request WHERE turn=t.op)
    WHERE t.phase='unknown' AND (r.state IS NULL OR r.state='unknown')
"""


def _time(value: int) -> str:
    if type(value) is not int or not 0 <= value <= 253402300799:
        raise ValueError("time must be whole Unix seconds")
    return (datetime(1970,1,1,tzinfo=timezone.utc) + timedelta(seconds=value)).isoformat()


def _decision(data: dict, sent: int) -> tuple[str, int | None, str | None]:
    if not isinstance(data, dict) or set(data) - {"mode", "at", "my_space"}:
        raise ValueError("only mode, at and my_space are accepted")
    mode = data.get("mode")
    if mode not in ("wait", "pause", "at") or ("at" in data) != (mode == "at"):
        raise ValueError("choose wait, pause, or at with a future timestamp")
    if mode == "at":
        _time(data["at"])
        if data["at"] <= sent:
            raise ValueError("next time must be later than the opportunity")
    note = None
    if "my_space" in data:
        note = canonical(data["my_space"])
        if not isinstance(data["my_space"], dict) or len(note.encode()) > 8192:
            raise ValueError("my_space must be an object within 8192 bytes")
    return mode, data.get("at"), note


def _install(db: sqlite3.Connection, *, upgrade_from_v1=False, upgrade_from_v2=False, upgrade_from_v3=False, upgrade_from_v4=False, upgrade_from_v5=False, upgrade_from_v6=False, upgrade_from_v7=False):
    # Reject unlabelled existing databases. Scripts are constant application code.
    db.execute("BEGIN IMMEDIATE")
    try:
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        existing = db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if app_id != APPLICATION_ID and (existing or app_id or version):
            raise Conflict("not a March V4 database")
        if app_id == APPLICATION_ID:
            if version == 1 and upgrade_from_v1 is not True:
                raise Conflict("open an isolated copy with upgrade_from_v1=True")
            if version == 2 and upgrade_from_v2 is not True:
                raise Conflict("open an isolated copy with upgrade_from_v2=True")
            if version == 3 and upgrade_from_v3 is not True:
                raise Conflict("open an isolated copy with upgrade_from_v3=True")
            if version == 4 and upgrade_from_v4 is not True:
                raise Conflict("open an isolated copy with upgrade_from_v4=True")
            if version == 5 and upgrade_from_v5 is not True:
                raise Conflict("open an isolated copy with upgrade_from_v5=True")
            if version == 6 and upgrade_from_v6 is not True:
                raise Conflict("open an isolated copy with upgrade_from_v6=True")
            if version == 7 and upgrade_from_v7 is not True:
                raise Conflict("v7 requires an isolated, explicit upgrade")
            if version not in (1, 2, 3, 4, 5, 6, 7, HOST_VERSION):
                raise Conflict("unsupported schema version")
            if version < HOST_VERSION and db.execute(
                """SELECT 1 FROM host_turn WHERE phase IN ('reserved','unknown') LIMIT 1"""
            ).fetchone():
                # A reserved or issued choice belongs to the earlier protocol.
                raise Conflict("resolve the earlier turn in its original runtime first")
            if version < HOST_VERSION:
                hr_schema.prior_ok(db)
            if version < 7:
                events.upgrade_delivery_views(db)
            # Additive and empty on upgrade. Never infer past sends from the archive.
            db.execute(events.EMISSION_SCHEMA)
            db.execute(interaction.SCHEMA)
            db.execute(segments.SCHEMA)
            session.install(db)
            hr_schema.install(db, version)
            if version != HOST_VERSION:
                db.execute(f"PRAGMA user_version={HOST_VERSION}")
            db.commit()
            return
        # Execute full statements including triggers without executescript's implicit COMMIT.
        for schema in (
            SCHEMA,
            ledger.SCHEMA,
            materials.SCHEMA,
            events.SCHEMA,
            rules.SCHEMA,
            commitments.SCHEMA,
            watch.SCHEMA,
            archive.SCHEMA,
            switches.SCHEMA,
        ):
            sql = ""
            for char in schema:
                sql += char
                if char == ";" and sqlite3.complete_statement(sql):
                    db.execute(sql)
                    sql = ""
            if sql.strip():
                db.execute(sql)
        db.execute(interaction.SCHEMA)
        db.execute(segments.SCHEMA)
        session.install(db)
        hr_schema.install(db)
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute(f"PRAGMA user_version={HOST_VERSION}")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _reader_set(readers):
    if (type(readers) not in (tuple, list, set, frozenset)
            or any(type(x) is not str or not x.strip() for x in readers)):
        raise ValueError("expected a collection of actor names")
    return frozenset(readers)


def _source_preview(db, actor):
    """Current visibility only. No subscription or material is opened or pinned."""
    topics, shared = db.execute(
        """SELECT EXISTS(
             SELECT 1 FROM evt_edges e JOIN evt_topics t USING(owner,topic,version)
             WHERE e.reader=? AND e.owner!='' AND e.merge_mode IS NULL
             AND t.description IS NOT NULL
           ), EXISTS(
             SELECT 1 FROM mat_access m JOIN mat_items i USING(key)
             WHERE m.actor=? AND i.owner!=?
           )""", (actor, actor, actor)
    ).fetchone()
    return {"unsubscribed_topics": bool(topics), "shared_materials": bool(shared)}


def _wait_guide():
    """Static description of existing independent agenda and clock choices."""
    return {
        "mode": "at 设置主时钟，wait 清除主时钟但保留独立日程，pause 暂停自动唤醒。",
        "action": {"op": "plan", "key": "<新日程键>", "ref": "<自由文本>",
                   "at": "<未来 Unix 整秒或 null>",
                   "when": {"any": [{"kind": "material", "key": "<材料键>", "min_version": "<正整数>"}]}},
        "trigger": "日程由宿主检查。可见材料当前版本≥阈值（含已有版本）或 at 到时，先到者唤醒一次，同秒按时间。正文另读。",
        "edit": "lookup=agenda 按 key 查看。成功处理唤醒后原日程不再提醒。set_condition 用原 key、日程 version、when、at 重设。",
    }


def _source_guide():
    """Static protocol metadata, independent of every database and task."""
    return {
        "topics": {"lookup": "discover", "delivery": "subscribers_at_emit",
                   "replay": False, "interrupt": "optional"},
        "materials": {"lookup": "catalog", "read": {"lookup": "segment", "key": "<key>"},
                      "access": "while_authorized", "default_version": "latest"},
    }


class Host:
    """Local, trusted control plane. One database is one founding environment."""

    def __init__(self, path: str | Path, *, create=True, upgrade_from_v1=False, upgrade_from_v2=False, upgrade_from_v3=False, upgrade_from_v4=False, upgrade_from_v5=False, upgrade_from_v6=False, upgrade_from_v7=False, clock=None,
                 source_guide_for=(), source_preview_for=(), basis_changes_for=(),
                 frame_correction_for=(), settled_resume_for=(), space_guide_for=(),
                 notice_guide_for=(), wait_guide_for=(), wait_preview_for=(),
                 timing_for=(), revisit_for=(),
                 inbox_preview_for=(), reentry_notice_for=(), prior_notice_for=()):
        # Independent and off by default. A preview counts as private observation.
        self._source_guide_for = _reader_set(source_guide_for)
        self._source_preview_for = _reader_set(source_preview_for)
        self._basis_changes_for = _reader_set(basis_changes_for)
        self._frame_correction_for = _reader_set(frame_correction_for)
        self._settled_resume_for = _reader_set(settled_resume_for)
        self._space_guide_for = _reader_set(space_guide_for)
        self._notice_guide_for = _reader_set(notice_guide_for)
        self._wait_guide_for = _reader_set(wait_guide_for)
        self._wait_preview_for = _reader_set(wait_preview_for)
        self._prior_notice_for = _reader_set(prior_notice_for)
        self._inbox_preview_for = _reader_set(inbox_preview_for)
        self._reentry_notice_for = _reader_set(reentry_notice_for)
        self._timing_for = _reader_set(timing_for)
        self._revisit_for = _reader_set(revisit_for)
        if clock is not None and not callable(clock):
            raise TypeError("trusted queue clock must be callable")
        # Live hosts sample the system clock. Simulation supplies its own clock
        # in the same Unix-second time domain as start/dispatch.
        self._explicit_clock = clock is not None
        self._queue_clock = clock if clock is not None else lambda: int(time.time())
        self.db = open_db(path, create=create)
        try:
            if not create and self.db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                raise Conflict('无法识别原有工作库，已保留原件')
            _install(self.db, upgrade_from_v1=upgrade_from_v1, upgrade_from_v2=upgrade_from_v2,
                     upgrade_from_v3=upgrade_from_v3, upgrade_from_v4=upgrade_from_v4,
                     upgrade_from_v5=upgrade_from_v5, upgrade_from_v6=upgrade_from_v6, upgrade_from_v7=upgrade_from_v7)
        except BaseException:
            self.db.close()
            raise
        self.ledger = ledger.Ledger(self.db)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def bind(self, actor: str, model: str, entry: str):
        if not actor or not model or not entry:
            raise ValueError("missing actor configuration")
        with write(self.db):
            self.db.execute(
                "INSERT OR IGNORE INTO host_actor(actor, model, entry) VALUES(?,?,?)",
                (actor, model, entry),
            )
            row = self._actor(actor)
            if (row["model"], row["entry"]) != (model, entry):
                raise Conflict("explicit migration needed to change model or entry")
            if self.db.execute(
                "INSERT OR IGNORE INTO host_change VALUES(?,1,'first',NULL,'founding')", (actor,)
            ).rowcount:
                archive.record(self.db, "founding", {"actor": actor})

    def found(self, *, units=10, order=("A", "B")):
        """Each registration commits separately, so re-entry repairs partial founding."""
        if not self.db.execute("SELECT 1 FROM host_settings WHERE key='funded'").fetchone():
            with write(self.db):
                if self.db.execute(
                    "INSERT OR IGNORE INTO host_settings VALUES('funded',1)"
                ).rowcount:
                    self.ledger.start("meter-only" if units is None else "initial", 0 if units is None else units)
        for actor in order:
            self.bind(actor, DEFAULT_MODEL, "inbox" if actor == "A" else "process")
        with write(self.db):
            marker = self.db.execute("SELECT 1 FROM host_settings WHERE key='hr_founding'").fetchone()
            fresh = self.db.execute("SELECT from_version FROM hr_meta").fetchone()[0]==0
            if not marker and fresh:
                if all(self.db.execute("SELECT 1 FROM host_actor WHERE actor=?", (k,)).fetchone() for k in ("A","B")):
                    self.relate("A","B",True)
                    self.relate("B","A",True)
                self.db.execute("INSERT INTO host_settings VALUES('hr_founding',1)")

    def _actor(self, actor):
        row = self.db.execute("SELECT * FROM host_actor WHERE actor=?", (actor,)).fetchone()
        if not row:
            raise Unavailable("unknown actor")
        return row

    def _turn(self, op):
        row = self.db.execute("SELECT * FROM host_turn WHERE op=?", (op,)).fetchone()
        if not row:
            raise Unavailable("unknown operation")
        return row

    def _service(self):
        return bool(
            self.db.execute("SELECT value FROM host_settings WHERE key='service'").fetchone()[0]
        )

    def set_service(self, online: bool):
        if type(online) is not bool:
            raise ValueError("expected boolean")
        with write(self.db):
            self.db.execute("UPDATE host_settings SET value=? WHERE key='service'", (bool(online),))
            if not online:
                for t in self.db.execute(
                    "SELECT op FROM host_turn WHERE phase='reserved'"
                ).fetchall():
                    self._cancel(t["op"], "service unavailable")

    def _cancel(self, op, reason):
        if self.db.execute(
            """UPDATE host_turn SET phase='cancelled',reason=?
                              WHERE op=? AND phase='reserved'""",
            (reason, op),
        ).rowcount:
            self.ledger.release(op)

    def _advance(self, row, origin, mode, due, note=None):
        actor = row["actor"]
        old = self._pending(row)
        if old and old["phase"] == "reserved":
            self._cancel(old["op"], "schedule changed")
        if old and old["phase"] == "unknown":
            request = interaction.latest(self.db, old["op"])
            if request and request["state"] == "continue":
                self._close_continuation(old)
        rev = row["revision"] + 1
        self.db.execute(
            """UPDATE host_actor SET revision=?,mode=?,due=?,
                           my_space=COALESCE(?,my_space) WHERE actor=?""",
            (rev, mode, due, note, actor),
        )
        self.db.execute(
            "INSERT INTO host_change VALUES(?,?,?,?,?)", (actor, rev, mode, due, origin)
        )
        archive.record(
            self.db, "schedule", {"actor": actor, "revision": rev, "mode": mode, "due": due}
        )
        return rev

    def replan(self, actor, expected, decision, now):
        """Explicit personal choice including recovery after invalid output."""
        _time(now)
        plan = _decision(decision, now)
        with write(self.db):
            row = self._actor(actor)
            if row["revision"] != expected:
                raise Conflict("stale schedule")
            agenda.set_rest(self.db, actor)
            return self._advance(row, "personal", *plan)

    def grant(self, actor, enabled: bool):
        if type(enabled) is not bool:
            raise ValueError("expected boolean")
        with write(self.db):
            row = self._actor(actor)
            if bool(row["granted"]) != bool(enabled):
                self._advance(row, "grant changed", row["mode"], row["due"])
                self.db.execute(
                    "UPDATE host_actor SET granted=? WHERE actor=?", (bool(enabled), actor)
                )

    def relate(self, reader, source, allowed):
        """Trusted establishment of a technical relationship only."""
        if type(allowed) is not bool or reader==source:
            raise ValueError("expected two distinct actors and a boolean")
        with write(self.db):
            self._actor(reader)
            self._actor(source)
            if allowed:
                self.db.execute("INSERT OR IGNORE INTO hr_links VALUES(?,?)",(reader,source))
            else:
                self.db.execute("""DELETE FROM hr_process WHERE
                       (reader=? AND source=?) OR (reader=? AND source=?)""",(reader,source,source,reader))
                self.db.execute("DELETE FROM hr_links WHERE reader=? AND source=?",(reader,source))

    def share_process(self, actor, visible: bool):
        """A legacy maintenance switch may close grants. It cannot manufacture consent."""
        if type(visible) is not bool:
            raise ValueError("expected boolean")
        if visible:
            raise Denied("only an authenticated native choice can open a peer view")
        with write(self.db):
            self._actor(actor)
            self.db.execute("DELETE FROM hr_process WHERE source=?",(actor,))

    def process_view(self, actor, *, turn=None):
        """Only time-bounded, directed pending-result facts. Identity is a different lookup."""
        with write(self.db):
            self._actor(actor)
            if turn is None or turn["actor"]!=actor:
                return []
            now = controls.open_at(self,turn)
            if now is None:
                return []
            peers=self.db.execute("""SELECT g.source FROM hr_process g
                JOIN host_actor s ON s.actor=g.source JOIN host_actor r ON r.actor=g.reader
                WHERE g.reader=? AND s.granted AND r.granted AND g.start<=? AND g.until>?
                ORDER BY g.source""",(actor,now,now)).fetchall()
            return [dict(source=row["source"],pending_result=bool(self.db.execute(
                      _IN_FLIGHT+" AND t.actor=? LIMIT 1",(row["source"],)).fetchone()))for row in peers]

    def project(self, actor, keys):
        """An optional replaceable selection of fields for the next heartbeat."""
        if keys is not None and (
            type(keys) is not list or len(keys) > 128 or not all(isinstance(k, str) for k in keys)
        ):
            raise ValueError("expected a list of space keys or None")
        with write(self.db):
            self._actor(actor)
            self.db.execute(
                "UPDATE host_actor SET projection=?,projection_fault=0 WHERE actor=?",
                (None if keys is None else canonical(keys), actor),
            )

    def _space(self, row):
        space = json.loads(row["my_space"])
        if row["projection"] is None:
            return space
        try:
            keys = json.loads(row["projection"])
            if type(keys) is not list or not all(type(k) is str for k in keys):
                raise ValueError
            return {k: space[k] for k in keys}
        except (ValueError, KeyError, TypeError, RecursionError):
            self.db.execute(
                "UPDATE host_actor SET projection='[]',projection_fault=1 WHERE actor=?",
                (row["actor"],),
            )
            return {}

    def repair_view(self, actor):
        with write(self.db):
            row = self._actor(actor)
            return {
                "mode": row["mode"],
                "revision": row["revision"],
                "my_space": json.loads(row["my_space"]),
                "projection_fault": bool(row["projection_fault"]),
                "programs": rules.Rules(self.db, actor).programs(),
                "originals": materials.Materials(self.db, actor).originals(),
            }

    def _pending(self, row):
        # A new schedule or a re-grant cannot decide whether an old call happened.
        turn = self.db.execute(
            """SELECT * FROM host_turn WHERE actor=? AND
            (phase='unknown' OR (revision=? AND phase IN ('reserved','invalid')))""",
            (row["actor"], row["revision"]),
        ).fetchone()
        if turn is None:
            return inbox.failed_recheck(self.db, row) or reentry.previous(self.db, row)
        if turn["phase"] == "unknown" and not self._current(turn):
            request = interaction.latest(self.db, turn["op"])
            if request and request["state"] == "continue":
                self._close_continuation(turn)
                return None
        return turn

    def _cause(self, row, now):
        if row["mode"] == "pause":
            return None, None
        prior = inbox.recheck_source(self.db, row, now)
        if prior is not None and now < prior["sent"]:
            # A clock correction must not create a partial or early retry.
            return None, None
        if row["mode"] == "first":
            return "first", None
        if row["mode"] == "at" and row["due"] <= now:
            return "clock", None
        rest = agenda.sleep_until(self.db, row["actor"])
        if rest is not None:
            # A later primary clock survives a shorter rest.
            return ("rest", None) if now >= rest else (None, None)
        if prior is not None:
            # Clock rechecks cannot accidentally consume another event.
            if prior["delivery"] is not None:
                return "event", prior["delivery"]
            if prior["cause"] == "agenda":
                return "agenda", None
            return None, None
        due = agenda.next_time(self.db, row["actor"])
        if due is not None and due <= now:
            return "agenda", None
        if row["granted"] and conditions.scan(self.db, row["actor"], now, first=True):
            return "agenda", None
        delivery = events.Events(self.db, row["actor"]).next_interrupt()
        return ("event", delivery) if delivery is not None else (None, None)

    def _valid(self, turn, row, now):
        if turn["revision"] != row["revision"] or not row["granted"] or not self._service():
            return False
        if now < turn["prepared"] or row["mode"] == "pause":
            return False
        # Until dispatch, a reservation must yield to a newly due timer.
        # Once dispatched, only _current decides whether a receipt can commit.
        return self._cause(row, now) == (turn["cause"], turn["delivery"])

    def _current(self, turn):
        row = self._actor(turn["actor"])
        return (
            turn["phase"] == "unknown"
            and row["revision"] == turn["revision"]
            and row["granted"]
            and conditions.current(self.db, turn)
            and (
                turn["delivery"] is None
                or events.Events(self.db, row["actor"]).interrupt_allowed(turn["delivery"])
            )
        )

    def _close_continuation(self, turn):
        # A query was paid for but there is no in-flight request to reconcile.
        self.db.execute(
            """UPDATE host_turn SET phase='late',reason='schedule or permission changed'
               WHERE op=?""",
            (turn["op"],),
        )
        import authority
        authority.clear_terminal(self.db,turn['op'])
        archive.record(self.db, "continuation_closed", {"op": turn["op"]})

    def status(self, actor, now, *, ceiling=1):
        _time(now)
        with write(self.db):
            row = self._actor(actor)
            t = self._pending(row)
            request = interaction.latest(self.db, t["op"]) if t else None
            cause, _ = self._cause(row, now)
            reminder = agenda.next_time(self.db, actor)
            rest = agenda.sleep_until(self.db, actor)
            wake_times = [x for x in (row["due"], reminder) if x is not None]
            next_wake = rest if rest is not None else min(wake_times, default=None)
            if row["mode"] == "pause":
                next_wake = None
            fresh = reentry.assess(self, row, t, now)
            if fresh is not None:
                cause = fresh.cause
                if t["sent"] is not None:
                    next_wake = fresh.next_at
            if t and not (fresh and cause):
                status = t["phase"]
                if request and status == "unknown" and request["state"] == "continue":
                    budget = self.ledger.summary()
                    status = "continue"
                    if not self._service():
                        status = "service"
                    elif budget["blocked"] or (budget["available"] is not None and budget["available"] < 1):
                        status = "budget"
            elif not cause:
                status = {"wait": "waiting", "pause": "paused", "at": "scheduled"}[row["mode"]]
                if next_wake is not None:
                    status = "scheduled"
            elif not row["granted"]:
                status = "revoked"
            elif not self._service():
                status = "service"
            else:
                budget = self.ledger.summary()
                status = "budget" if budget["blocked"] or (budget["available"] is not None and budget["available"] < ceiling) else "ready"
            return {
                "actor": actor,
                "revision": row["revision"],
                "mode": row["mode"],
                "due": row["due"],
                "status": status,
                "cause": cause,
                **({"agenda_due": reminder, "next_wake": next_wake} if reminder is not None else {}),
                **({"sleep_until": rest, "next_wake": next_wake} if rest is not None else {}),
                **({"next_wake": next_wake, "previous_failure": fresh.reason} if fresh else {}),
                **({"recovery": inbox.STALE} if inbox.recovering(self.db, t or row, now) else {}),
                "op": t["op"] if t and not (fresh and cause) else None,
                **({"reason": t["reason"]} if t and t["reason"] else {}),
                **({"request_id": request["request_id"]} if t and request and not (fresh and cause) else {}),
            }

    def prepare(self, actor: str, now: int, *, ceiling=1, _session=False) -> str | None:
        _time(now)
        if type(ceiling) is not int or ceiling <= 0:
            raise ValueError("invalid simulated upper bound")
        with write(self.db):
            row = self._actor(actor)
            if not _session:
                due = agenda.next_time(self.db, actor)
                if (inbox.recovering(self.db, row, now) or agenda.sleep_until(self.db, actor) is not None
                        or (due is not None and due <= now)):
                    return None
            pending = self._pending(row)
            if pending:
                if pending["phase"] != "reserved":
                    return None
                if pending["ceiling"] <= ceiling and self._valid(pending, row, now):
                    return pending["op"]
                self._cancel(pending["op"], "trigger no longer valid")
            cause, delivery = self._cause(row, now)
            if not cause or not row["granted"] or not self._service():
                return None
            if not _session and (conditions.scan(self.db, actor, now, delivery, first=True)
                                 or predicate_jobs.pending(self.db, actor, delivery)):
                return None
            op = uuid4().hex
            if not self.ledger.reserve(op, actor, ceiling):
                return None
            self.db.execute(
                """INSERT INTO host_turn(op,actor,revision,cause,delivery,
                 ceiling,phase,prepared) VALUES(?,?,?,?,?,?,'reserved',?)""",
                (op, actor, row["revision"], cause, delivery, ceiling, now),
            )
            return op

    def dispatch(self, op, now, *, max_steps=None, limits=None):
        """Return an envelope once. A missing response must never imply automatic replay."""
        if self.db.in_transaction:
            raise Conflict("a dispatch requires its own durable transaction")
        _time(now)
        if max_steps is not None:
            interaction.check_limit(max_steps)
        if limits is not None and (type(limits) is not wire.Limits or max_steps != limits.steps):
            raise ValueError("inconsistent session limits")
        with write(self.db):
            return self._issue_reserved(op, now, max_steps=max_steps, limits=limits)

    def _issue_reserved(self, op, now, *, max_steps, limits, fresh=None):
        # Both admission paths own the write transaction. A new trigger
        # following a settled failure was selected under this very lock.
        if not self.db.in_transaction:
            raise Conflict("issuance outside transaction")
        t = self._turn(op)
        if t["phase"] != "reserved":
            return None
        if limits is not None and hasattr(self,'release_loop'):
            import tempo
            limits=tempo.bounds(self.db,t['actor'],limits)
            max_steps=limits.steps
        prior = inbox.recheck_source(self.db, t)
        clean = prior is not None
        if clean and t["delivery"] != prior["delivery"]:
            self._cancel(op, "wrong recheck trigger")
            return None
        if clean and limits is None:
            return None
        if max_steps is not None and t["ceiling"] != 1:
            raise ValueError("offline requests require a single unit")
        row = self._actor(t["actor"])
        if fresh is None:
            valid = self._valid(t, row, now)
        else:
            valid = (limits is not None and not clean and t["prepared"] == now
                     and t["revision"] == row["revision"] and row["granted"] and self._service()
                     and row["mode"] != "pause"
                     and (t["cause"], t["delivery"]) == (fresh.cause, fresh.delivery))
        if not valid or self.ledger.summary()["blocked"]:
            self._cancel(op, "permission, time, service or budget changed")
            return None
        batch = agenda.batch(self.db, t, now, prior)
        hits = [] if clean else conditions.scan(self.db, t["actor"], now, t["delivery"])
        if limits is None and (batch or hits or t["cause"] == "agenda"
                               or predicate_jobs.pending(self.db, row["actor"], t["delivery"])
                               or agenda.sleep_until(self.db, row["actor"]) is not None):
            return None
        # The branch that actually produces the heartbeat, never the commit-time
        # projection. Even a selection that happens to include every key is partial.
        import capsule
        scoped=None
        if limits is not None and not clean:
            scoped=capsule.selected(self.db,t) if fresh is None else reentry.inherited_scope(self.db,t,fresh)
        import authority
        mask=not authority.space_valid(self.db,row["actor"])
        full_space = not clean and not scoped and not mask and row["projection"] is None
        packet = {
            "op": op,
            "actor": row["actor"],
            "model_label": getattr(self,"active_model",row["model"]),
            "cause": t["cause"],
            "ceiling": t["ceiling"],
            "heartbeat": {"now": _time(now), "my_space": {} if clean or scoped or mask else self._space(row)},
        }
        if t["cause"] == "first":
            packet["orientation"] = {
                "system": "三月",
                "entry": row["entry"],
                "options": ["at", "wait", "pause"],
            }
        if t["delivery"] is not None:
            if limits is not None:
                # march/2 never has to deserialize the message to wake the reader.
                packet["event"] = inbox.notice(self.db, t)
            else:
                packet["event"] = events.Events(self.db, row["actor"]).read(t["delivery"])
        if batch or hits:
            packet["agenda"] = {"due": batch[1] if batch else 0}
            if hits:
                packet["agenda"]["ready"] = len(hits)
        view = {k: packet[k] for k in ("heartbeat", "orientation", "event", "agenda") if k in packet}
        if mask and not scoped:view["space_unavailable"]=True
        if not clean and not scoped:
            view['space_view']='hidden' if mask else ('partial' if not full_space else 'full' if packet['heartbeat']['my_space'] else 'empty')
        if scoped:
            view["scope"]=scoped
            capsule.enter(self.db,t,scoped)
        if clean:
            view["recovery"] = {"reason": inbox.STALE, "fresh_context": True,
                                "read": "inbox", "directory": 32}
        new_letter = (
            fresh is not None and fresh.cause == 'event' and not fresh.reconciled
            # An independently authorized visitor notice never inherits an
            # earlier failure's technical metadata. Keep the old turn on file.
            and not clean and not scoped and t['actor'] == 'A' and t['cause'] == 'event'
            and t['delivery'] == fresh.delivery and view.get('space_view') == 'empty'
            and view.get('event') == {'id': t['delivery'], 'notice': True, 'ack': 'ack_letter'}
            and self.db.execute("""SELECT 1 FROM evt_readable e JOIN desk_in i ON i.delivery=e.id
                AND i.event=e.event_id AND i.actor=e.reader JOIN desk_peer p ON p.id=i.peer
                WHERE e.id=? AND e.owner='' AND e.reader='A' AND e.topic='letter'
                AND e.may_interrupt=1 AND i.allowed=1 AND i.ack IS NULL AND p.live=1""",
                (t['delivery'],)).fetchone()
        )
        if fresh is not None and not scoped and not new_letter:
            view["reentry"] = {"reason": fresh.reason, "new_context": True}
            if fresh.reconciled:
                view["reentry"].update(receipts_settled=True, decision_committed=False)
                if fresh.prior_tool_calls:
                    view["reentry"]["prior_tool_calls"] = fresh.prior_tool_calls
            if fresh.reason == "invalid_choice":
                view["reentry"]["hint"] = "Batch rolled back. Check existing keys, versions and permissions."
            if fresh.earlier_notices:
                view["reentry"]["earlier_notices"] = fresh.earlier_notices
                view["reentry"]["inbox"] = "Earlier notices stay readable, not repeated after success."
        if limits is not None:
            # Admission is planned with worst-case representations. Static
            # explanations are considered only after all live observations.
            if "reentry" in view and len(wire.encode(view)) > limits.input_bytes:
                view["reentry"].pop("hint", None)
                view["reentry"].pop("inbox", None)
            layout = dict(view)
            actor = row["actor"]
            normal = not clean and fresh is None and not scoped
            def allocate(name, maximum):
                if len(wire.encode({**layout, name:maximum})) > limits.input_bytes:
                    return False
                layout[name] = maximum
                return True
            def assign(name, value):
                packet[name] = view[name] = value
            if normal and actor in self._source_preview_for and allocate(
                    "source_preview", {"unsubscribed_topics":False,"shared_materials":False}):
                assign("source_preview", _source_preview(self.db,actor))
            basis_token = None
            if normal and actor in self._basis_changes_for and allocate(
                    "basis_changes", dict.fromkeys(basis.FLAGS,False)):
                offered = basis.offer(self.db, actor)
                if offered is not None:
                    flags,basis_token = offered
                    assign("basis_changes", flags)
            wait = {"unnotified_condition":False,"list":{"lookup":"agenda","scope":"open"}}
            if normal and actor in self._wait_preview_for and allocate("wait_preview",wait):
                present = bool(self.db.execute("""SELECT 1 FROM condition_plan c
                    JOIN agenda_item i USING(actor,key) WHERE c.actor=? AND i.state='open'
                    AND i.notified=0 LIMIT 1""",(actor,)).fetchone())
                assign("wait_preview",dict(wait,unnotified_condition=present))
            if not clean and not scoped and actor in self._timing_for:
                measured = dict(layout)
                session.timing.attach(self,t,now,measured,wire.encode(layout),limits.input_bytes)
                for name in ("timing","pace"):
                    if name in measured:
                        layout[name] = session.timing.worst_pace() if name=="pace" else measured[name]
                        assign(name,measured[name])
            available = normal and "event" not in view
            listing = {"has_entries":False,"list":{"lookup":"inbox","directory":8}}
            if available and actor in self._inbox_preview_for and allocate("inbox_preview",listing):
                has_entries = bool(self.db.execute("SELECT 1 FROM evt_readable WHERE reader=? LIMIT 1",
                                                   (actor,)).fetchone())
                assign("inbox_preview",dict(listing,has_entries=has_entries))
            if available and actor in self._prior_notice_for and allocate(
                    "prior_notice", {"read":{"lookup":"inbox","delivery":"0"*32}}):
                last = self.db.execute("""SELECT p.id FROM host_turn t JOIN evt_readable p
                        ON p.reader=t.actor AND p.id=t.delivery
                        WHERE t.actor=? AND t.phase='applied' AND t.cause='event'
                        ORDER BY t.rowid DESC LIMIT 1""",(actor,)).fetchone()
                assign("prior_notice",{"read":{"lookup":"inbox","delivery":last[0]}
                         if last and inbox.address(last[0]) else None})
            def explain(name,text):
                if allocate(name,text):
                    assign(name,text)
            if normal and actor in self._source_guide_for:
                explain("source_guide",_source_guide())
            if normal and actor in self._space_guide_for:
                explain("space_guide",{
                    "my_space": "省略保留。仅本轮完整心跳可整体替换，{} 清空。选择投影时可先切回完整，再等下轮。",
                    "next_turn": "新上下文，心跳只展示当前空间的投影。不会自动带入上轮对话或被覆盖的旧值。",
                })
            if (not clean and (fresh is None or actor in self._reentry_notice_for)
                    and "event" in view and actor in self._notice_guide_for):
                explain("notice_guide",{
                    "read":{"lookup":"inbox","delivery":"<event.id>"},
                    "resume":"中断时 mode=resume 保留原时钟，wait 清除原时钟。",
                })
            if normal and actor in self._wait_guide_for:
                explain("wait_guide",_wait_guide())
            payload = wire.encode(view)
            if len(payload) > limits.input_bytes:
                self.ledger.release(op)
                self.db.execute(
                    "UPDATE host_turn SET phase='invalid',reason='input_limit' WHERE op=?",
                    (op,),
                )
                return None
        try:
            self.ledger.dispatch(op)
        except Denied:
            self._cancel(op, "budget decreased")
            return None
        self.db.execute(
            """UPDATE host_turn SET phase='unknown',sent=?,packet_hash=?
                           WHERE op=?""",
            (now, digest(packet), op),
        )
        self.db.execute(
            """UPDATE host_actor SET last_turn=(SELECT MAX(last_turn)+1 FROM host_actor)
                           WHERE actor=?""",
            (t["actor"],),
        )
        archive.record(
            self.db, "dispatch", {"op": op, "actor": t["actor"], "cause": t["cause"], "at": now}
        )
        if full_space:
            # Same dispatch transaction for direct, Interaction and march/2.
            # Lazy creation also supports deserialize() of an earlier database.
            self.db.execute("""CREATE TABLE IF NOT EXISTS host_full_space(
                turn TEXT PRIMARY KEY NOT NULL REFERENCES host_turn(op))""")
            self.db.execute("INSERT INTO host_full_space VALUES(?)", (op,))
        if max_steps is None:
            return packet
        if limits is not None:
            if batch:
                self.db.execute("INSERT INTO agenda_wake VALUES(?,?,?)", (op, *batch))
            conditions.bind(self.db, op, hits)
            if basis_token is not None:
                basis.issued(self.db, row["actor"], op, basis_token)
            return session.begin(self, t, limits, view, payload)
        return interaction.issue(self.db, op, row["actor"], 1, max_steps, op, view)

    def finish(self, op, decision, *, actual: int, evidence: str, request_id=None):
        """Settle the identified request once. Only a final choice advances the schedule."""
        if self.db.in_transaction:
            raise Conflict("a receipt requires its own durable transaction")
        fee_op = None
        try:
            with write(self.db):
                turn = self._turn(op)
                if turn["phase"] in ("reserved", "cancelled"):
                    raise Conflict("no dispatch")
                request = None
                if request_id is not None:
                    request = interaction._request(self.db, request_id)
                    if request["turn"] != op:
                        raise Conflict("request belongs to another opportunity")
                elif interaction.latest(self.db, op):
                    raise Conflict("model receipt requires its request ID")
                config = session.settings(self.db, op) if request else None
                if config:
                    if type(decision) is bytes and evidence == "march/2-" + request_id:
                        fee_op = request["fee_op"]
                    return session.accept(self, turn, request, decision, actual, evidence, config)
                fee_op = request["fee_op"] if request else op
                return self._apply_response(turn, request, decision, fee_op, actual, evidence)
        except Conflict:
            # Preserve a conflicting bill independently of a rolled-back response.
            if fee_op and self.ledger._op(fee_op)["state"] == "settled":
                self.ledger.settle(fee_op, actual, evidence)
            raise

    def _apply_response(self, t, request, decision, fee_op, actual, evidence):
        try:
            fingerprint = digest([decision, actual, evidence])
        except (TypeError, ValueError, RecursionError, OverflowError):
            # A malformed choice cannot invalidate independently verified usage.
            decision = None
            fingerprint = digest([None, actual, evidence])
        prior = request if request else t
        if prior["response_hash"] is not None:
            if prior["response_hash"] != fingerprint:
                raise Conflict("contradictory response")
            return request["state"] if request else t["phase"]
        self.ledger.settle(fee_op, actual, evidence)
        cost = (t["cost"] or 0) + actual
        op = t["op"]
        phase, reason = "late", "schedule or permission changed"
        if self._current(t):
            try:
                query = interaction.lookup_intent(decision) if request else None
                if query:
                    if request["step"] < request["step_limit"]:
                        interaction.record_response(
                            self.db, request, "continue", fingerprint, actual, query
                        )
                        self.db.execute("UPDATE host_turn SET cost=? WHERE op=?", (cost, op))
                        return "continue"
                    phase, reason = "invalid", "step_limit"
                else:
                    self._commit_choice(t, decision)
                    phase, reason = "applied", None
            except (
                TypeError,
                ValueError,
                Denied,
                Unavailable,
                Conflict,
                RecursionError,
                OverflowError,
            ):
                phase, reason = "invalid", "invalid choice, personal recovery needed"
        self.db.execute(
            """UPDATE host_turn SET phase=?,reason=?,response_hash=?,cost=?,evidence=?
               WHERE op=?""",
            (phase, reason, fingerprint, cost, evidence, op),
        )
        if request:
            interaction.record_response(self.db, request, phase, fingerprint, actual)
        else:
            archive.record(self.db, "receipt", {"op": op, "phase": phase, "units": actual})
        return phase

    def _enqueue_time(self):
        now = self._queue_clock()
        _time(now)
        return now

    def _commit_choice(self, t, decision):
        if type(decision) is not dict:
            raise ValueError("invalid response")
        plan = decision.copy()
        actions = plan.pop("actions", [])
        # Use the dispatch record, never a model-supplied flag or current process mode.
        def enqueue_time():
            now = self._enqueue_time()
            if now < t["sent"]:
                raise ValueError("queue clock precedes dispatch")
            return now

        native = session.settings(self.db, t["op"]) is not None
        is_notice = t["delivery"] is not None and native
        with write(self.db):
            row = self._actor(t["actor"])
            # _current has checked the dispatched subject and revision. A later
            # project(), another read, or a caller flag cannot create this proof.
            if "my_space" in plan and not (
                self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                "AND name='host_full_space'").fetchone()
                and self.db.execute("SELECT 1 FROM host_full_space WHERE turn=?",
                                    (t["op"],)).fetchone()
            ):
                raise Denied("whole-space replacement needs a full heartbeat")
            # Legacy protocols have no session privacy check of their own.
            if not native and any(a.get("op") in ("publish", "emit")
                                  for a in actions if isinstance(a, dict)):
                from . import provenance
                if provenance.marked(self.db, row["actor"], "space"):
                    raise Denied("private space")
            resting = native and plan.get("mode") == "sleep"
            if resting:
                plan["mode"] = "at"
            if plan.get("mode") == "resume":
                if (not native or t["cause"] not in ("event", "agenda", "rest")
                        or row["mode"] not in ("at", "wait") or "at" in plan):
                    raise Denied("resume requires an interrupted schedule")
                plan["mode"] = row["mode"]
                if row["mode"] == "at":
                    plan["at"] = row["due"]
            chosen = _decision(plan, t["sent"])
            if native:
                personal = [a for a in actions if a["op"] in agenda.FIELDS]
                actions = [a for a in actions if a["op"] not in agenda.FIELDS]
                agenda.apply(self.db, t, personal)
                agenda.set_rest(self.db, row["actor"], chosen[1] if resting else None)
                if resting and row["mode"] == "at" and row["due"] > chosen[1]:
                    chosen = ("at", row["due"], chosen[2])
                # Keep subscribe, unsubscribe and watch in the actor's order.
                # Projection and catalog repair refer to the final personal state.
                maintenance = []
                ordinary = []
                for action in actions:
                    import personal as local_surface
                    if action["op"] in local_surface.OPS:
                        apply_actions(self.db,row["actor"],ordinary,enqueue_time=enqueue_time)
                        ordinary=[]
                        local_surface.apply(self,t,action)
                    elif action["op"] in controls.FIELDS:
                        apply_actions(self.db, row["actor"], ordinary, enqueue_time=enqueue_time)
                        ordinary = []
                        controls.apply(self, t, action)
                    elif action["op"] in work.FIELDS:
                        apply_actions(self.db, row["actor"], ordinary, enqueue_time=enqueue_time)
                        ordinary = []
                        work.apply(self.db, row["actor"], action)
                    elif action["op"] in ("unsubscribe", "stop_receiving"):
                        apply_actions(self.db, row["actor"], ordinary, enqueue_time=enqueue_time)
                        ordinary = []
                        directory.apply(self, row, [action], chosen[2])
                    elif action["op"] in directory.FIELDS:
                        maintenance.append(action)
                    else:
                        ordinary.append(action)
                actions = ordinary
            apply_actions(self.db, row["actor"], actions, enqueue_time=enqueue_time)
            if native:
                directory.apply(self, row, maintenance, chosen[2])
                predicate_jobs.verify_new(self.db, row["actor"], personal)
                reentry.finish_previous_notices(self.db, t)
            if is_notice:
                inbox.finish_notice(self.db, t)
            elif t["delivery"] is not None:
                # Legacy dispatch and Interaction still hand over an entire event.
                events.Events(self.db, row["actor"]).ack(t["delivery"])
            if native and decision.get("mode")=="resume" and chosen[0]=="at":
                # Advancing an interrupted revision must not widen the old clock.
                self.db.execute("""INSERT INTO scoped04(actor,rev,origin,purpose)
                    SELECT p.actor,?, ?,p.purpose FROM scoped04 p JOIN host_change b
                    ON b.actor=p.actor AND b.revision=p.rev AND b.origin=p.origin
                    WHERE p.actor=? AND p.rev=? AND b.mode='at' AND b.due=?""",
                    (row["revision"]+1,t["op"],t["actor"],row["revision"],chosen[1]))
            self._advance(row, t["op"], *chosen)

    def next_packet(self, now, *, ceiling=1, max_steps=None, actors=None, limits=None):
        """Round robin among eligible subjects. No automatic synthetic decisions."""
        if self.db.in_transaction:
            raise Conflict("dispatch must run outside caller transactions")
        if limits is not None and (type(limits) is not wire.Limits or max_steps != limits.steps):
            raise ValueError("inconsistent session limits")
        if max_steps is not None:
            interaction.check_limit(max_steps)
            if ceiling != 1:
                raise ValueError("offline requests require a single unit")
        order = self.db.execute("SELECT actor FROM host_actor ORDER BY last_turn,rowid").fetchall()
        for row in order:
            if actors is not None and row["actor"] not in actors:
                continue
            op = self.prepare(row["actor"], now, ceiling=ceiling, _session=limits is not None)
            if op:
                packet = self.dispatch(op, now, max_steps=max_steps, limits=limits)
            elif limits is not None:
                packet = reentry.start(self, row["actor"], now, limits)
            else:
                packet = None
            if packet:
                return packet
        return None

    def local_step(self, *, now=None):
        """At most one queued evaluation per actor. Only the host supplies time."""
        if now is not None:
            _time(now)
        counts = {}
        for (actor,) in self.db.execute("SELECT actor FROM host_actor ORDER BY rowid").fetchall():
            with write(self.db):
                row = self._actor(actor)
                if row["mode"] == "pause" or not row["granted"]:
                    continue
                if not self._service():
                    continue
                result = predicate_jobs.step(
                    self.db, actor, now=now, enqueue_time=self._enqueue_time if self._explicit_clock else None
                )
                if result is not None:
                    counts[actor] = result["status"]
        return counts

    def unresolved(self):
        return [
            {k: r[k] for k in r.keys() if k != "request_id" or r[k] is not None}
            for r in self.db.execute(_IN_FLIGHT + " ORDER BY t.rowid")
        ]

    def lookup(self, op: str, query: str, *, key=None, version=None):
        """Explicit in-turn reads. The dispatch selects the principal, never the query."""
        with write(self.db):
            turn = self._turn(op)
            actor = turn["actor"]
            stream = events.Events(self.db, actor)
            if not self._current(turn):
                raise Denied("inactive turn")
            if inbox.recovering(self.db, turn) and query not in inbox.CLEAN_READS:
                raise Denied("fresh inbox context")
            if query == "discover":
                return stream.discover()
            if query == "inbox":
                return stream.inbox()
            if query == "process":
                return self.process_view(actor,turn=turn)
            if query == "material":
                return materials.Materials(self.db, actor).read(key, version)
            if query == "repair":
                return self.repair_view(actor)
            if query == "results":
                return watch.Watches(self.db, actor).results()
            if query == "rule":
                return rules.Rules(self.db, actor).inspect(key)
            raise Unavailable("query unavailable")
