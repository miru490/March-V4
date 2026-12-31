"""HR01. Durable auxiliary policy rows. No caller-provided identity or history inference."""
from .store import Conflict

def install(db, prior=0):
    older = prior not in (0,8)
    if prior==8:
        needed = {"hr_meta","hr_scope","hr_versions","hr_ordinary","hr_binding","hr_process","hr_links","hr_pause","hr_receipts","hr_times","hr_hold","hr_queue"}
        if (not needed <= {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
                or not db.execute("SELECT 1 FROM hr_meta WHERE format=8").fetchone()):
            raise Conflict("incomplete HR01 state")
    if older:
        _program_layout(db)
    # New, ordinary roots have a NULL ceiling and a real measurement.
    db.execute("""CREATE TABLE IF NOT EXISTS hr_ordinary(
        owner TEXT NOT NULL, root TEXT NOT NULL, PRIMARY KEY(owner,root),
        FOREIGN KEY(owner,root) REFERENCES rule_program(owner,name))""")
    db.execute("""CREATE INDEX IF NOT EXISTS hr_eval_count ON rule_job(owner,name,status)""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_pause(
        actor TEXT NOT NULL, root TEXT NOT NULL, PRIMARY KEY(actor,root),
        FOREIGN KEY(actor,root) REFERENCES rule_program(owner,name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_binding(
        reader TEXT NOT NULL, owner TEXT NOT NULL, topic TEXT NOT NULL,
        source_version INTEGER NOT NULL, name TEXT NOT NULL,
        version INTEGER NOT NULL, epoch INTEGER NOT NULL, current INTEGER NOT NULL, generation INTEGER NOT NULL,
        PRIMARY KEY(reader,owner,topic),
        FOREIGN KEY(reader,owner,topic) REFERENCES watch_route(reader,owner,topic) ON DELETE CASCADE)""")
    # Record the exact identity when binding or prospectively handing over.
    for suffix, verb in (("create","INSERT"),("producer","UPDATE OF program,version")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS hr_on_{suffix} AFTER {verb} ON watch_route
            BEGIN
            INSERT INTO hr_binding SELECT NEW.reader,NEW.owner,NEW.topic,NEW.version,
                NEW.program,p.version,p.epoch,1,1 FROM rule_program p
                WHERE p.owner=NEW.reader AND p.name=NEW.program
                ON CONFLICT(reader,owner,topic) DO UPDATE SET
                  source_version=excluded.source_version,name=excluded.name,
                  version=excluded.version,epoch=excluded.epoch,current=1,
                  generation=hr_binding.generation+1;
            END""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_queue(
        delivery TEXT PRIMARY KEY REFERENCES watch_task(delivery) ON DELETE CASCADE,
        generation INTEGER NOT NULL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS hr_tag_task AFTER INSERT ON watch_task
        BEGIN
          INSERT INTO hr_queue SELECT NEW.delivery,g.generation
          FROM evt_queue q JOIN hr_binding g ON q.owner=g.owner AND q.reader=g.reader
                 AND q.topic=g.topic AND q.version=g.source_version
          WHERE q.id=NEW.delivery AND NEW.program=g.name;
        END""")
    # An interrupt-only permit is independent of observation rights.
    # Stop, cancel and publication revision already remove the old route.
    db.execute("""CREATE TRIGGER IF NOT EXISTS hr_subscription AFTER UPDATE OF merge_mode,permit ON evt_edges
        WHEN OLD.merge_mode IS NOT NEW.merge_mode OR OLD.permit IS NOT NEW.permit
        BEGIN
          UPDATE hr_binding SET current=0,generation=generation+(OLD.merge_mode IS NOT NEW.merge_mode)
             WHERE reader=NEW.reader AND owner=NEW.owner AND topic=NEW.topic;
        END""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_hold(
        delivery TEXT PRIMARY KEY REFERENCES watch_task(delivery) ON DELETE CASCADE,
        reason TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_times(
        actor TEXT PRIMARY KEY REFERENCES host_actor(actor), last_tick INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_scope(
        actor TEXT NOT NULL, key TEXT NOT NULL, first_version INTEGER NOT NULL,
        last_version INTEGER, can_copy INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(actor,key), CHECK (first_version>=1 AND (last_version IS NULL OR first_version<=last_version)),
        CHECK(can_copy IN (0,1)), FOREIGN KEY(actor,key) REFERENCES mat_grants(actor,key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_receipts(
        actor TEXT NOT NULL, local TEXT PRIMARY KEY REFERENCES mat_items(key),
        source TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL,
        generation INTEGER NOT NULL)""")
    if older:
        # v7 defined an active grant as the whole object. Preserve that range.
        db.execute("""INSERT INTO hr_scope(actor,key,first_version,last_version,can_copy)
                      SELECT actor,key,1,NULL,0 FROM mat_grants WHERE edit IS NOT NULL""")
    db.execute("""CREATE VIEW IF NOT EXISTS hr_versions AS
        SELECT a.actor,a.edit,a.generation,m.owner,m.source,r.rowid AS revision_id,
               r.key,r.version,r.author,r.title,r.digest,r.created_at
        FROM mat_access a JOIN mat_items m USING(key)
        JOIN mat_revisions r USING(key)
        LEFT JOIN hr_scope s ON s.actor=a.actor AND s.key=a.key
        WHERE a.actor=m.owner OR
             (s.actor IS NOT NULL AND r.version>=s.first_version
              AND (s.last_version IS NULL OR r.version<=s.last_version))""")
    if db.execute("""SELECT 1 FROM mat_grants g LEFT JOIN hr_scope s USING(actor,key)
                     WHERE g.edit IS NOT NULL AND s.actor IS NULL LIMIT 1""").fetchone():
        raise Conflict("missing version grant")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_meta(
        format INTEGER PRIMARY KEY CHECK(format=8), from_version INTEGER NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO hr_meta VALUES(8,?)", (prior,))
    db.execute("""CREATE TABLE IF NOT EXISTS hr_links(
        reader TEXT NOT NULL REFERENCES host_actor(actor), source TEXT NOT NULL REFERENCES host_actor(actor),
        PRIMARY KEY(reader,source), CHECK(reader<>source))""")
    db.execute("""CREATE TABLE IF NOT EXISTS hr_process(
        reader TEXT NOT NULL, source TEXT NOT NULL, start INTEGER NOT NULL, until INTEGER NOT NULL,
        PRIMARY KEY(reader,source), CHECK(start<until),
        FOREIGN KEY(reader,source) REFERENCES hr_links(reader,source) ON DELETE CASCADE)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS hr_access_changed
        AFTER UPDATE OF granted ON host_actor WHEN OLD.granted<>NEW.granted
        BEGIN
          UPDATE hr_binding SET current=0,generation=generation+1 WHERE reader=NEW.actor;
          UPDATE watch_task SET result='{"status":"DENIED","emitted":[],"missing":[]}'
              WHERE reader=NEW.actor AND result IS NULL;
          UPDATE predicate_job SET status='DENIED' WHERE reader=NEW.actor AND status IS NULL;
          DELETE FROM hr_hold WHERE delivery IN (SELECT delivery FROM watch_task WHERE reader=NEW.actor);
          DELETE FROM hr_process WHERE reader=NEW.actor OR source=NEW.actor;
        END""")
    if older:
        # v7 process_visible is retained as historical data, not disclosure authority.
        # Restored stores have no new link or policy until explicitly authorized.
        db.execute("""INSERT INTO hr_binding SELECT w.reader,w.owner,w.topic,w.version,
            w.program,p.version,p.epoch,CASE WHEN p.active AND a.granted THEN 1 ELSE 0 END,1
            FROM watch_route w JOIN rule_program p ON p.owner=w.reader AND p.name=w.program
            JOIN host_actor a ON a.actor=w.reader""")
        db.execute("""INSERT INTO hr_queue SELECT w.delivery,b.generation FROM watch_task w
           JOIN evt_queue q ON q.id=w.delivery JOIN hr_binding b
           ON b.reader=q.reader AND b.owner=q.owner AND b.topic=q.topic AND b.source_version=q.version
           WHERE b.name=w.program AND b.version=w.version AND b.epoch=w.epoch AND b.current=1""")
    if db.execute("""SELECT 1 FROM rule_program p LEFT JOIN hr_ordinary s ON
            p.owner=s.owner AND p.name=s.root WHERE (p.quota IS NULL)<>(s.root IS NOT NULL)
            LIMIT 1""").fetchone():
        raise Conflict("unverified rule policy")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise Conflict("inconsistent input graph")


def prior_ok(db):
    for table in ("hr_scope","hr_links","hr_process","hr_ordinary","hr_binding","hr_pause"):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            raise Conflict("ambiguous upgrade marker")
    # Retain outstanding facts. Resolution belongs to their issuing host.
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, where in (
        ("fee_ops", "state IN ('held','sent')"),
        ("fee_disputes", "1=1"),
        ("model_request", "state='unknown'"),
        ("rule_job", "status IS NULL"),
    ):
        if table in names and db.execute("SELECT 1 FROM "+table+" WHERE "+where+" LIMIT 1").fetchone():
            raise Conflict("unsettled "+table)


def _program_layout(db):
    """Keep rowids and exact issued integers in the explicit upgrade transaction.
    Foreign keys remain enabled and are checked on the completed copy."""
    from .rules import SCHEMA
    current = db.execute("PRAGMA table_info(rule_program)").fetchall()
    columns = [r[1] for r in current]
    if columns != ["owner","name","parent","root","delegates","quota","used","version","active","epoch"]:
        raise Conflict("unsupported old program table")
    if db.execute("""SELECT 1 FROM sqlite_master WHERE tbl_name='rule_program'
            AND type IN ('index','trigger') AND sql IS NOT NULL""").fetchone():
        raise Conflict("custom rule schema requires separate review")
    if db.execute("SELECT 1 FROM rule_program WHERE quota IS NULL OR used IS NULL").fetchone():
        raise Conflict("ambiguous program")
    # Stage and restore exactly this table, inside the new disposable copy only.
    if not db.in_transaction or not db.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise Conflict("upgrade requires a checked transaction")
    db.execute("PRAGMA defer_foreign_keys=ON")
    db.execute("CREATE TEMP TABLE hr_old_program AS SELECT rowid AS rid,* FROM rule_program")
    db.execute("DROP TABLE rule_program")
    db.execute(SCHEMA.split(";",1)[0])
    db.execute("INSERT INTO rule_program(rowid,"+",".join(columns)+") SELECT * FROM hr_old_program ORDER BY rid")
    for left,right in (("SELECT rowid,* FROM rule_program","SELECT * FROM hr_old_program"),
                       ("SELECT * FROM hr_old_program","SELECT rowid,* FROM rule_program")):
        if db.execute(left+" EXCEPT "+right+" LIMIT 1").fetchone():
            raise Conflict("old debit mismatch")
    db.execute("DROP TABLE hr_old_program")
