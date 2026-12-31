"""Bind a personal finite rule to newly received, explicitly subscribed records."""

import json

from .rules import Rules
from .store import Denied, Unavailable, canonical, digest, write


SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_route (
    reader TEXT NOT NULL, owner TEXT NOT NULL, topic TEXT NOT NULL,
    version INTEGER NOT NULL, program TEXT NOT NULL,
    PRIMARY KEY(reader,owner,topic),
    FOREIGN KEY(owner,topic,reader) REFERENCES evt_edges(owner,topic,reader) ON DELETE CASCADE,
    FOREIGN KEY(reader,program) REFERENCES rule_program(owner,name)
);
CREATE TABLE IF NOT EXISTS watch_task (
    delivery TEXT PRIMARY KEY REFERENCES evt_queue(id) ON DELETE CASCADE,
    reader TEXT NOT NULL, program TEXT NOT NULL, version INTEGER NOT NULL,
    epoch INTEGER NOT NULL, result TEXT
);
CREATE TRIGGER IF NOT EXISTS watch_new AFTER INSERT ON evt_queue BEGIN
    INSERT INTO watch_task(delivery,reader,program,version,epoch)
    SELECT NEW.id,NEW.reader,w.program,r.version,r.epoch
      FROM watch_route w JOIN rule_program r ON w.reader=r.owner AND w.program=r.name
     WHERE w.reader=NEW.reader AND w.owner=NEW.owner AND w.topic=NEW.topic
       AND w.version=NEW.version AND r.active=1;
END;
CREATE TRIGGER IF NOT EXISTS watch_unsubscribe AFTER UPDATE OF merge_mode ON evt_edges
WHEN NEW.merge_mode IS NULL BEGIN
    DELETE FROM watch_route WHERE reader=NEW.reader AND owner=NEW.owner AND topic=NEW.topic;
END;
"""


class _NoTime(Exception):
    """Roll back a provisional assessment before publishing a missing time."""


class Watches:
    """At most one passive rule per subscription. Never sends or requests a model."""

    def __init__(self, db, actor):
        self.db, self.actor = db, actor
        self.rules = Rules(db, actor)

    def bind(self, owner, topic, version, program):
        if not owner:
            raise Denied("private channel is not available to rules")
        with write(self.db):
            if not self.db.execute(
                """SELECT 1 FROM evt_edges WHERE reader=? AND owner=?
                    AND topic=? AND version=? AND merge_mode IS NOT NULL""",
                (self.actor, owner, topic, version),
            ).fetchone():
                raise Unavailable("subscribe to the current publication first")
            contract = self.rules._automatic_origin(program, owner)
            if contract and contract["steps"] != "[]" and (
                contract["source"], contract["topic"], contract["version"]
            ) != (owner, topic, version):
                raise Denied("commission assigned to another edge")
            info = self.rules.inspect(program)
            if not info["active"] or not info["authorized"] or info["family_paused"]:
                raise Denied("program not active")
            # No operation unless provenance, subscription and activation
            # still identify exactly this producer. Never migrate queued rows.
            if not self.db.execute("SELECT 1 FROM host_actor WHERE actor=? AND granted=1",
                                   (self.actor,)).fetchone():
                raise Denied("actor not authorized")
            active = self.rules._program(program)
            if self.db.execute("""SELECT 1 FROM hr_binding b JOIN watch_route w
                     USING(reader,owner,topic) WHERE b.reader=? AND b.owner=? AND b.topic=?
                     AND b.source_version=w.version AND w.version=? AND b.name=w.program
                     AND b.name=? AND b.current=1 AND b.version=? AND b.epoch=?""",
                     (self.actor,owner,topic,version,program,active["version"],active["epoch"])).fetchone():
                return
            # A change can precede a new arrival. The route stamp may
            # still describe the earlier epoch although a later task was
            # already created for the new one. Compare each outstanding
            # delivery, and never create a task by rebinding.
            existing = self.db.execute("""SELECT b.generation FROM hr_binding b
                JOIN watch_route w USING(reader,owner,topic)
                WHERE w.reader=? AND w.owner=? AND w.topic=? AND w.version=?
                  AND w.program=? AND b.name=w.program AND b.source_version=w.version""",
                (self.actor,owner,topic,version,program)).fetchone()
            if existing:
                self.db.execute("""UPDATE watch_task SET result='{"status":"STALE","emitted":[]}'
                    WHERE reader=? AND program=? AND result IS NULL AND delivery IN
                       (SELECT id FROM evt_pending WHERE reader=? AND owner=? AND topic=? AND version=?)
                    AND (version<>? OR epoch<>? OR NOT EXISTS
                       (SELECT 1 FROM hr_queue j WHERE j.delivery=watch_task.delivery AND j.generation=?))""",
                    (self.actor,program,self.actor,owner,topic,version,active["version"],
                     active["epoch"],existing["generation"]))
                self.db.execute("""DELETE FROM hr_hold WHERE delivery IN
                    (SELECT delivery FROM watch_task WHERE reader=? AND program=? AND result IS NOT NULL)""",
                    (self.actor,program))
                self.db.execute("""UPDATE hr_binding SET version=?,epoch=?,current=1
                    WHERE reader=? AND owner=? AND topic=?""",
                    (active["version"],active["epoch"],self.actor,owner,topic))
                return
            self.unbind(owner, topic)
            self.db.execute(
                "INSERT INTO watch_route VALUES (?,?,?,?,?)",
                (self.actor, owner, topic, version, program),
            )

    def unbind(self, owner, topic):
        with write(self.db):
            key = (self.actor, owner, topic)
            self.db.execute(
                """DELETE FROM watch_task WHERE delivery IN
                (SELECT id FROM evt_queue WHERE reader=? AND owner=? AND topic=?)
                AND result IS NULL""",
                key,
            )
            self.db.execute("DELETE FROM watch_route WHERE reader=? AND owner=? AND topic=?", key)

    def _service_time(self, row, job, now, clock):
        """Reserve no units while a time-dependent job lacks a usable tick."""
        if not job or not job["steps"] or job["steps"] == "[]":
            return now, None
        from . import work, agenda
        try:
            actions = work._validated(self.db,self.actor,job)
        except (Unavailable,ValueError,TypeError):
            return now,None  # normal validation at the effect boundary
        if not any(item["op"] in ("plan","emit") for item in actions):
            return now,None
        stamp = now
        if stamp is None and clock is not None:
            try:
                stamp = clock()
            except Exception:
                stamp = None
        if type(stamp) is not int or not 0<=stamp<=agenda.MAX_TIME:
            return None,"time_required"
        arrived = self.db.execute("SELECT received_at FROM inbox_arrival WHERE delivery=?",
                                 (row["delivery"],)).fetchone()
        last = self.db.execute("SELECT last_tick FROM hr_times WHERE actor=?",(self.actor,)).fetchone()
        if (arrived and stamp<arrived[0]) or (last and stamp<last[0]):
            return None,"time_reversed"
        self.db.execute("""INSERT INTO hr_times VALUES(?,?) ON CONFLICT(actor)
                    DO UPDATE SET last_tick=excluded.last_tick""",(self.actor,stamp))
        return stamp,None

    def step(self, *, now=None, enqueue_time=None, delivery=None):
        """Consume one pinned task with its optional preauthorized effects."""
        from . import work
        with write(self.db):
            row = self.db.execute(
                """SELECT t.*,q.payload,r.epoch AS current_epoch,r.active
                FROM watch_task t JOIN evt_pending q ON q.id=t.delivery
                JOIN rule_program r ON r.owner=t.reader AND r.name=t.program
                WHERE t.reader=? AND t.result IS NULL AND (? IS NULL OR t.delivery=?)
                ORDER BY q.seq LIMIT 1""",
                (self.actor,delivery,delivery),
            ).fetchone()
            if row is None:
                return None
            job = self.rules._contract(row["program"])
            import automata
            retired = job and job["steps"] != "[]" and not work._bound(self.db,job)
            if not automata.eligible(self.db,self.actor,row):
                outcome={"status":"STALE","emitted":[]}
            elif retired:
                outcome = {"status":"STALE", "emitted":[]}
            elif not row["active"] or row["epoch"] != row["current_epoch"]:
                outcome = {"status": "STALE", "emitted": []}
            else:
                try:
                    # The result and any quota debit are still provisional.
                    # Non-matches and non-temporal contracts need no clock.
                    with write(self.db):
                        outcome = self.rules.run(
                            row["program"],json.loads(row["payload"]),
                            request_id=digest(["watch",row["delivery"]]))
                        if job and outcome["status"]=="MATCH":
                            now, fault = self._service_time(row,job,now,enqueue_time)
                            if fault:
                                raise _NoTime(fault)
                except _NoTime as exc:
                    self.db.execute("""INSERT INTO hr_hold VALUES(?,?) ON CONFLICT(delivery)
                                      DO UPDATE SET reason=excluded.reason""",(row["delivery"],str(exc)))
                    return {"status":"TIME_REQUIRED","reason":str(exc),"emitted":[]}
                except (ValueError, TypeError, RecursionError):
                    outcome = {"status":"FAILED","emitted":[]}
            self.db.execute(
                "UPDATE watch_task SET result=? WHERE delivery=?",
                (canonical(outcome), row["delivery"]),
            )
            self.db.execute("DELETE FROM hr_hold WHERE delivery=?",(row["delivery"],))
            automata.commit_run(self.db,self.actor,row,outcome)
            if job and not retired:
                work.finish(self.db,self.actor,row,outcome,now,enqueue_time=enqueue_time)
            return outcome

    def results(self):
        """Only expose results for deliveries still visible and pending."""
        rows = self.db.execute(
            """SELECT t.delivery,t.program,t.version,t.result
            FROM watch_task t JOIN evt_pending q ON q.id=t.delivery
            WHERE t.reader=? AND t.result IS NOT NULL ORDER BY q.seq""",
            (self.actor,),
        )
        return [
            {"delivery": r[0], "program": r[1], "version": r[2], "result": json.loads(r[3])}
            for r in rows
        ]
