"""Working references for pending deliveries. Never restore a previously revoked grant."""

from .rules import Rules
from .store import Unavailable


def install(db):
    # Preserve the job as a historical fact, even if the same route is later re-created.
    db.execute("""CREATE TABLE IF NOT EXISTS retired_result(
        delivery TEXT PRIMARY KEY REFERENCES watch_task(delivery) ON DELETE CASCADE
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS retire_results AFTER DELETE ON watch_route
        BEGIN
            INSERT OR IGNORE INTO retired_result(delivery)
            SELECT t.delivery FROM watch_task t JOIN evt_queue q ON q.id=t.delivery
            WHERE q.reader=OLD.reader AND q.owner=OLD.owner AND q.topic=OLD.topic
              AND q.version=OLD.version AND t.result IS NOT NULL;
        END""")


def current(db, actor, delivery):
    row = db.execute(
        """SELECT w.program, w.version, w.epoch FROM watch_task w
           JOIN evt_pending p ON p.id=w.delivery AND p.reader=w.reader
           JOIN watch_route r ON r.reader=p.reader AND r.owner=p.owner AND r.topic=p.topic
             AND r.version=p.version AND r.program=w.program
           WHERE w.reader=? AND w.delivery=? AND w.result IS NOT NULL
             AND NOT EXISTS(SELECT 1 FROM retired_result WHERE delivery=w.delivery)""",
        (actor, delivery),
    ).fetchone()
    if not row:
        return False
    rules = Rules(db, actor)
    try:
        program = rules._program(row["program"])
        if not (
            program["active"]
            and rules._authorized(program)
            and program["version"] == row["version"]
            and program["epoch"] == row["epoch"]
        ):
            return False
        rules.source(row["program"], row["version"])
        return True
    except (TypeError, ValueError, Unavailable, RecursionError):
        return False


def references(observation):
    """Retain only opaque delivery IDs, not message bodies or result content."""
    name = observation["lookup"]
    data = observation["result"]
    parts = data if name == "context" else {name: data}
    return {
        "messages": [r["id"] for r in parts.get("inbox", [])],
        "results": [
            r["delivery"]
            for r in parts.get("results", [])
            if r["result"]["status"] in ("MATCH", "NO_MATCH", "INPUT_MISSING", "INCONCLUSIVE")
        ],
    }


def emission_refs(observation):
    name, result = observation["lookup"], observation["result"]
    data = result.get("discover", []) if name == "context" else result
    items = data.get("items", []) if type(data) is dict else data
    return [[r["owner"], r["topic"], r["version"], r["emitted_in_version"]]
            for r in items if "emitted_in_version" in r]


def emissions_valid(db, actor, refs, seen):
    for owner, topic, version, sent in refs:
        tag = ("publication", owner, topic)
        if tag in seen:
            continue
        seen.add(tag)
        if not db.execute(
            """SELECT 1 FROM evt_emission x JOIN evt_edges e USING(owner,topic,version)
                 JOIN evt_topics t USING(owner,topic,version)
                 WHERE e.reader=? AND owner=? AND topic=? AND version=? AND emitted=?
                 AND t.description IS NOT NULL""", (actor, owner, topic, version, sent)
        ).fetchone():
            return False
    return True


def valid(db, actor, refs):
    return all(
        db.execute("SELECT 1 FROM evt_readable WHERE reader=? AND id=?", (actor, key)).fetchone()
        for key in refs["messages"]
    ) and all(current(db, actor, key) for key in refs["results"])
