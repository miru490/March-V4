"""Trusted queue-entry times. No time inferred from sender content or from dispatch."""
from .store import Unavailable

MAX_TIME=253402300799
HELP = ("delivery id + arrival:true returns received_at (queue entry, Unix seconds) "
        "and age_s (seconds from arrival to this turn's dispatch). Null if unavailable "
        "or later than dispatch. Time only, not proof of a body read.")
SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox_arrival (
    delivery TEXT PRIMARY KEY NOT NULL REFERENCES evt_queue(id) ON DELETE CASCADE,
    received_at INTEGER NOT NULL CHECK(typeof(received_at)='integer'
        AND received_at BETWEEN 0 AND 253402300799)
);
"""

def validate(value):
    if value is not None and (type(value) is not int or not 0<=value<=MAX_TIME):
        raise ValueError("invalid delivery time")

def record(db,delivery,at):
    if at is not None:
        validate(at)
        if not db.in_transaction:
            raise RuntimeError("enqueue transaction required")
        db.execute("INSERT INTO inbox_arrival(delivery,received_at) VALUES(?,?)",(delivery,at))

def read(db,actor,delivery,sent):
    row=db.execute("""SELECT a.received_at FROM evt_readable p
                   LEFT JOIN inbox_arrival a ON a.delivery=p.id
                   WHERE p.reader=? AND p.id=?""",(actor,delivery)).fetchone()
    if row is None:
        raise Unavailable("delivery unavailable")
    at=row[0]
    if type(sent) is not int or at is None or at>sent:
        return [{"id":delivery,"received_at":None,"age_s":None}]
    return [{"id":delivery,"received_at":at,"age_s":sent-at}]
