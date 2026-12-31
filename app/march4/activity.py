"""Private per-reminder observations. Only completed, applied turns become readable.

No titles, prior instructions, delivery IDs, content, program outputs or foreign
activity are retained. An inbox count describes a snapshot, not an entitlement.
"""
import json

HELP = ("agenda + key + recent (integer 1..12): latest applied wakes of this item, newest first. "
        "sent is Unix seconds. gap_s and new_pending measure time and newly pending deliveries "
        "in your whole inbox since the preceding successful dispatch of this item (null if unknown). "
        "cost is whole-turn local units. Count once per turn_revision across items; next_at is the item's timer after the choice.")

def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS activity_wake(
        turn TEXT NOT NULL REFERENCES host_turn(op),
        actor TEXT NOT NULL, key TEXT NOT NULL,
        trigger TEXT NOT NULL CHECK(trigger IN ('timer','condition')),
        floor INTEGER NOT NULL CHECK(floor>=0), new_pending INTEGER CHECK(new_pending>=0),
        gap_s INTEGER CHECK(gap_s>=0), mode TEXT, next_at INTEGER, state TEXT,
        PRIMARY KEY(turn,key), FOREIGN KEY(actor,key) REFERENCES agenda_item(actor,key))""")
    db.execute("CREATE INDEX IF NOT EXISTS activity_by_key ON activity_wake(actor,key)")

def begin(db,turn):
    """Called in the dispatch transaction after timer and condition binding."""
    op,actor=turn['op'],turn['actor']
    hits=dict(db.execute("""SELECT i.key,'timer' FROM agenda_item i JOIN agenda_wake a ON a.op=?
                  WHERE i.actor=? AND i.state='open' AND i.notified=0 AND i.at IS NOT NULL AND i.at<=a.cutoff""",
                  (op,actor)))
    for row in db.execute("SELECT key FROM condition_hit WHERE op=?",(op,)):
        hits.setdefault(row[0],"condition")
    if not hits:return
    sent=db.execute("SELECT sent FROM host_turn WHERE op=? AND actor=?",(op,actor)).fetchone()[0]
    top=db.execute("SELECT coalesce(max(pos),0) FROM inbox_order WHERE reader=?",(actor,)).fetchone()[0]
    counts={}
    for key,trigger in hits.items():
        old=db.execute("""SELECT a.floor,t.sent FROM activity_wake a JOIN host_turn t
                ON t.op=a.turn AND t.actor=a.actor WHERE a.actor=? AND a.key=?
                AND t.phase='applied' AND a.state IS NOT NULL ORDER BY a.rowid DESC LIMIT 1""",(actor,key)).fetchone()
        gap=new=None
        floor=top
        if old:
            prev,prior=old
            floor=max(top,prev)
            gap=sent-prior if sent>=prior else None
            if prev not in counts:
                counts[prev]=db.execute("""SELECT count(*) FROM inbox_order i JOIN evt_pending p
                      ON p.id=i.delivery AND p.reader=i.reader
                      WHERE i.reader=? AND i.pos>? AND i.pos<=?""",(actor,prev,top)).fetchone()[0]
            new=counts[prev]
        db.execute("""INSERT INTO activity_wake(turn,actor,key,trigger,floor,new_pending,gap_s)
                      VALUES(?,?,?,?,?,?,?)""",(op,actor,key,trigger,floor,new,gap))

def complete(db,turn,output):
    """Runs inside the choice savepoint. Receipt failure rolls this back as well."""
    db.execute("""UPDATE activity_wake AS a SET mode=?, (state,next_at)=(
                SELECT i.state,CASE WHEN i.state='open' AND i.notified=0 THEN i.at END
                FROM agenda_item AS i WHERE i.actor=a.actor AND i.key=a.key)
                WHERE a.turn=? AND a.actor=?""",(output["mode"],turn["op"],turn['actor']))

def read(db,turn,key,limit):
    if type(limit) is not int or not 1<=limit<=12:
        raise ValueError("invalid activity window")
    rows=db.execute("""SELECT t.revision AS turn_revision,t.sent,a.trigger,a.gap_s,a.new_pending,t.cost,a.mode,a.next_at,a.state,s.actions
        FROM activity_wake a JOIN host_turn t ON t.op=a.turn AND t.actor=a.actor
        JOIN session_turn s ON s.turn=t.op
        WHERE a.actor=? AND a.key=? AND t.phase='applied' AND a.state IS NOT NULL AND a.turn<>?
        ORDER BY a.rowid DESC LIMIT ?""",(turn['actor'],key,turn['op'],limit))
    return [dict(r,actions=[v['op'] for v in json.loads(r['actions'] or '[]')]) for r in rows]
