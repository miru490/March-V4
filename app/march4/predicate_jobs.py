"""Bounded per-delivery work for versioned predicates, separate from legacy watches.

One private job per (delivery, program), even if several agenda entries refer
to it. No job creation or tool execution during condition scans.
"""
import json

from .rules import Rules
from .store import Conflict, Denied, Unavailable, digest
from .watch import Watches


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS predicate_route(
        reader TEXT NOT NULL, key TEXT NOT NULL, owner TEXT NOT NULL, topic TEXT NOT NULL,
        topic_version INTEGER NOT NULL, program TEXT NOT NULL, rule_version INTEGER NOT NULL,
        PRIMARY KEY(reader,key,owner,topic,topic_version,program,rule_version),
        FOREIGN KEY(reader,key) REFERENCES condition_plan(actor,key) ON DELETE CASCADE)""")
    db.execute("""CREATE INDEX IF NOT EXISTS predicate_routes_by_edge
                  ON predicate_route(reader,owner,topic,topic_version,program,rule_version)""")
    db.execute("""CREATE TABLE IF NOT EXISTS predicate_job(
        delivery TEXT NOT NULL REFERENCES evt_queue(id) ON DELETE CASCADE,
        reader TEXT NOT NULL, program TEXT NOT NULL, version INTEGER NOT NULL,
        epoch INTEGER NOT NULL, checksum TEXT NOT NULL, status TEXT,
        PRIMARY KEY(delivery,program))""")
    db.execute("""CREATE INDEX IF NOT EXISTS predicate_waiting
                  ON predicate_job(reader,delivery) WHERE status IS NULL""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS predicate_arrival AFTER INSERT ON evt_queue
        WHEN NEW.owner!='' BEGIN
        INSERT INTO predicate_job(delivery,reader,program,version,epoch,checksum)
        SELECT DISTINCT NEW.id,NEW.reader,b.program,p.version,p.epoch,a.checksum
        FROM predicate_route b
        JOIN agenda_item i ON i.actor=b.reader AND i.key=b.key
        JOIN rule_program p ON p.owner=b.reader AND p.name=b.program
        JOIN rule_artifact a ON a.owner=p.owner AND a.name=p.name AND a.version=p.version
        WHERE b.reader=NEW.reader AND b.owner=NEW.owner AND b.topic=NEW.topic
          AND b.topic_version=NEW.version AND p.active=1 AND p.version=b.rule_version
          AND i.state='open' AND i.notified=0;
        END""")


def attach(db, actor, key, atoms):
    db.executemany("INSERT INTO predicate_route VALUES(?,?,?,?,?,?,?)", (
        (actor, key, a["source"], a["topic"], a["version"], a["program"], a["rule_version"])
        for a in atoms if a["kind"] == "predicate"))


def verify_new(db, actor, actions):
    """After other actions: a rule and subscription may be created in this batch."""
    for action in actions:
        if not action.get("when"):
            continue
        for atom in next(iter(action["when"].values())):
            if atom["kind"] in ("predicate", "batch"):
                if not db.execute("""SELECT 1 FROM evt_edges WHERE reader=? AND owner=?
                        AND topic=? AND version=? AND merge_mode IS NOT NULL""",
                        (actor, atom["source"], atom["topic"], atom["version"])).fetchone():
                    raise Denied("condition requires an active subscription")
                if atom["kind"] == "batch":
                    continue
                name, version = atom["program"], atom["rule_version"]
            elif atom["kind"] == "remaining":
                name, version = atom["name"], atom["version"]
            else:
                continue
            tools = Rules(db, actor)
            if atom["kind"] == "predicate":
                tools._automatic_origin(name, atom["source"])
            program = tools._program(name)
            if not (program["active"] and tools._authorized(program)
                    and program["version"] == version):
                raise Conflict("activate the requested version before arming")
            tools.source(name, version)
            if atom["kind"] == "remaining":
                # An already satisfied balance must not start a rearm/wake loop.
                family = tools._program(program["root"])
                left = tools.policy(program["root"])["remaining"]
                if left is None or atom["at_most"] >= left:
                    raise Conflict("threshold must be below current remaining units")


def _current(db, job):
    """Check authority, activation and the exact recorded definition, not remaining quota."""
    rules = Rules(db, job["reader"])
    try:
        row = rules._program(job["program"])
        return (row["active"] and rules._authorized(row) and row["epoch"] == job["epoch"]
                and row["version"] == job["version"]
                and digest(rules.source(job["program"], job["version"])) == job["checksum"])
    except (Unavailable, ValueError, TypeError, RecursionError):
        return False


def _needed(db, job):
    # Same delivery may also belong to another, still-open plan. Rearming a
    # condition cannot pick up outstanding deliveries from before registration.
    return db.execute("""SELECT 1 FROM evt_pending e JOIN inbox_order x
            ON x.delivery=e.id AND x.reader=e.reader
        JOIN predicate_route r ON r.reader=e.reader AND r.owner=e.owner AND r.topic=e.topic
            AND r.topic_version=e.version
        JOIN condition_plan c ON c.actor=r.reader AND c.key=r.key
        JOIN agenda_item a ON a.actor=r.reader AND a.key=r.key
        WHERE e.reader=? AND e.id=? AND r.program=? AND r.rule_version=?
            AND x.pos>c.floor AND a.state='open' AND a.notified=0 LIMIT 1""",
        (job["reader"], job["delivery"], job["program"], job["version"])).fetchone() is not None


def pending(db, actor, key):
    if not key:
        return False
    jobs = db.execute("""SELECT * FROM predicate_job
        WHERE reader=? AND delivery=? AND status IS NULL""", (actor, key))
    return any(_needed(db, row) and _current(db, row) for row in jobs)


def matched(db, actor, delivery, atom):
    row = db.execute("""SELECT * FROM predicate_job WHERE reader=? AND delivery=?
                     AND program=? AND version=? AND status='MATCH'""",
                     (actor, delivery, atom["program"], atom["rule_version"])).fetchone()
    if row and _current(db, row):
        return dict(delivery=delivery, epoch=row["epoch"], rule_version=row["version"],
                    checksum=row["checksum"])
    return None


def step(db, actor, *, now=None, enqueue_time=None):
    """One job, oldest delivery first. A matching old watch can supply the same result."""
    if not db.in_transaction:
        raise Denied()
    watch = db.execute("""SELECT w.*,e.seq FROM watch_task w JOIN evt_pending e
        ON e.reader=w.reader AND e.id=w.delivery WHERE w.reader=? AND w.result IS NULL
        AND (? IS NOT NULL OR NOT EXISTS (SELECT 1 FROM hr_hold WHERE delivery=w.delivery))
        ORDER BY e.seq LIMIT 1""", (actor,now)).fetchone()
    job = db.execute("""SELECT j.*,e.seq FROM predicate_job j JOIN evt_pending e
        ON e.reader=j.reader AND e.id=j.delivery
        WHERE j.reader=? AND j.status IS NULL AND NOT EXISTS (SELECT 1 FROM hr_hold h
            JOIN watch_task w ON w.delivery=h.delivery WHERE h.delivery=j.delivery AND w.program=j.program)
        ORDER BY e.seq,j.program LIMIT 1""",
        (actor,)).fetchone()
    if watch and (not job or watch["seq"] <= job["seq"]):
        outcome = Watches(db, actor).step(now=now, enqueue_time=enqueue_time, delivery=watch["delivery"])
        if outcome and outcome["status"]!="TIME_REQUIRED":
            db.execute("""UPDATE predicate_job SET status=? WHERE delivery=? AND reader=?
                AND program=? AND version=? AND epoch=? AND status IS NULL""",
                (outcome["status"], watch["delivery"], actor, watch["program"],
                 watch["version"], watch["epoch"]))
        return outcome
    if not job:
        return None
    status = "STALE"
    if _needed(db, job) and _current(db, job):
        legacy = db.execute("""SELECT result FROM watch_task WHERE delivery=? AND reader=?
                            AND program=? AND version=? AND epoch=? AND result IS NOT NULL""",
                            (job["delivery"], actor, job["program"], job["version"], job["epoch"])).fetchone()
        try:
            if legacy:
                status = json.loads(legacy["result"])["status"]
            else:
                raw = db.execute("SELECT payload FROM evt_pending WHERE id=? AND reader=?",
                                 (job["delivery"], actor)).fetchone()
                token = digest(["predicate", actor, job["delivery"], job["program"], job["epoch"]])
                status = Rules(db, actor).run(job["program"], json.loads(raw[0]), request_id=token)["status"]
        except (TypeError, ValueError, RecursionError):
            status = "FAILED"
    db.execute("UPDATE predicate_job SET status=? WHERE delivery=? AND program=?",
               (status, job["delivery"], job["program"]))
    return {"status": status}
