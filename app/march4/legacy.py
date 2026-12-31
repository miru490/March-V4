"""Offline transfer drill. The receiver can read inert excerpts, never run them.

Trusted adapters bind identities and classify fictional drafts before approval.
This is a separate simulated channel, with one registry shared by both hosts.
"""

from sqlite3 import Connection
from uuid import uuid4

from .materials import Materials
from .store import Conflict, Denied, Unavailable, digest, write

SCHEMA = """
CREATE TABLE IF NOT EXISTS legacy_site (id INTEGER PRIMARY KEY CHECK(id=1), site TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_consent (
    owner TEXT, key TEXT, version INTEGER, fingerprint TEXT, destination TEXT, recipient TEXT,
    PRIMARY KEY(owner,key,version,destination,recipient)
);
CREATE TABLE IF NOT EXISTS legacy_sample (
    recipient TEXT, origin TEXT, owner TEXT, key TEXT, version INTEGER,
    fingerprint TEXT, body TEXT, PRIMARY KEY(recipient,origin,key,version)
);
CREATE TABLE IF NOT EXISTS legacy_unknown (
    recipient TEXT, origin TEXT, op TEXT, PRIMARY KEY(recipient,origin,op)
);
"""


class Legacy:
    def __init__(self, db: Connection, actor: str):
        if db.in_transaction:
            raise Conflict("initialize outside a transaction")
        if not db.execute("SELECT 1 FROM host_actor WHERE actor=?", (actor,)).fetchone():
            raise Unavailable("unknown actor")
        self.db, self.actor = db, actor
        db.executescript(SCHEMA)
        db.execute("INSERT OR IGNORE INTO legacy_site VALUES(1,?)", (uuid4().hex,))
        self.site = db.execute("SELECT site FROM legacy_site").fetchone()[0]

    def _draft(self, key, version, fingerprint):
        if type(version) is not int or version <= 0:
            raise ValueError("pin a single revision")
        row = Materials(self.db, self.actor).read(key, version)
        if row["source"] != "draft" or row["owner"] != self.actor or row["author"] != self.actor:
            raise Denied("only an owner's own draft is eligible")
        if row["digest"] != fingerprint:
            raise Conflict("different draft content")
        return row["body"]

    def approve(self, key, version, fingerprint, *, to: "Legacy"):
        if to.site == self.site:
            raise Conflict("expected a different environment")
        with write(self.db):
            self._draft(key, version, fingerprint)
            self.db.execute(
                "INSERT OR REPLACE INTO legacy_consent VALUES(?,?,?,?,?,?)",
                (self.actor, key, version, fingerprint, to.site, to.actor),
            )

    def withdraw(self, key, version):
        """Stops later transfers. Already delivered samples are independent copies."""
        with write(self.db):
            self.db.execute(
                "DELETE FROM legacy_consent WHERE owner=? AND key=? AND version=?",
                (self.actor, key, version),
            )

    def transfer_to(self, target: "Legacy", key, version, fingerprint):
        # Hold the source grant stable until the destination commit. Source is read-only.
        if self.db.in_transaction or target.db.in_transaction:
            raise Conflict("transfer needs independently committed consent")
        with write(self.db):
            if not self.db.execute(
                """SELECT 1 FROM legacy_consent WHERE owner=? AND key=? AND version=?
                   AND fingerprint=? AND destination=? AND recipient=?""",
                (self.actor, key, version, fingerprint, target.site, target.actor),
            ).fetchone():
                raise Denied("no pinned consent")
            body = self._draft(key, version, fingerprint)
            with write(target.db):
                target.db.execute(
                    "INSERT OR IGNORE INTO legacy_sample VALUES(?,?,?,?,?,?,?)",
                    (target.actor, self.site, self.actor, key, version, fingerprint, body),
                )
                prior = target.read(self.site, key, version)
                if prior["fingerprint"] != fingerprint or prior["owner"] != self.actor:
                    raise Conflict("sample already bound")

    def read(self, origin, key, version):
        row = self.db.execute(
            """SELECT origin,owner,key,version,fingerprint,body FROM legacy_sample
               WHERE recipient=? AND origin=? AND key=? AND version=?""",
            (self.actor, origin, key, version),
        ).fetchone()
        if not row or digest(row["body"]) != row["fingerprint"]:
            raise Unavailable("sample unavailable")
        return dict(row)

    def carry_unknown(self, target: "Legacy"):
        if self.actor != target.actor or self.site == target.site:
            raise Denied("expected the same alias in a different environment")
        if self.db.in_transaction or target.db.in_transaction:
            raise Conflict("only committed facts may transfer")
        with write(self.db), write(target.db):
            ids = self.db.execute(
                """SELECT op FROM work_items JOIN work_slots USING(slot)
                   WHERE sender=? AND state='UNKNOWN'""",
                (self.actor,),
            )
            target.db.executemany(
                "INSERT OR IGNORE INTO legacy_unknown VALUES(?,?,?)",
                ((self.actor, self.site, op) for (op,) in ids),
            )

    def unknown(self):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT origin,op FROM legacy_unknown WHERE recipient=? ORDER BY origin,op",
                (self.actor,),
            )
        ]


class SimulatedChannel:
    """A grant and a simulated send both serialize in the independent registry."""

    def __init__(self, registry: Connection):
        if registry.in_transaction or registry.execute("PRAGMA application_id").fetchone()[0]:
            raise Conflict("use an independent simulation registry")
        self.db = registry
        registry.executescript("""
            CREATE TABLE IF NOT EXISTS channel_grant (
                id INTEGER PRIMARY KEY CHECK(id=1), generation INTEGER NOT NULL, site TEXT, actor TEXT
            );
            INSERT OR IGNORE INTO channel_grant VALUES(1,0,NULL,NULL);
            CREATE TABLE IF NOT EXISTS channel_receipt (op TEXT PRIMARY KEY, generation INTEGER);
        """)

    def grant(self, principal: Legacy) -> int:
        with write(self.db):
            if not self.db.execute(
                "UPDATE channel_grant SET generation=generation+1,site=?,actor=? WHERE site IS NULL",
                (principal.site, principal.actor),
            ).rowcount:
                raise Conflict("previous grant still active")
            return self.db.execute("SELECT generation FROM channel_grant").fetchone()[0]

    def revoke(self, principal: Legacy, generation: int):
        if type(generation) is not int:
            raise Denied("invalid generation")
        with write(self.db):
            if not self.db.execute(
                "UPDATE channel_grant SET site=NULL,actor=NULL WHERE site=? AND actor=? AND generation=?",
                (principal.site, principal.actor, generation),
            ).rowcount:
                raise Denied("not the current grant")

    def dispatch(self, principal: Legacy, generation: int, op: str):
        if principal.db.in_transaction or self.db.in_transaction:
            raise Conflict("dispatch requires committed state")
        if type(generation) is not int:
            raise Denied("invalid generation")
        if type(op) is not str or not op.strip():
            raise ValueError("missing simulated operation ID")
        with write(principal.db), write(self.db):
            if not self.db.execute(
                "SELECT 1 FROM channel_grant WHERE site=? AND actor=? AND generation=?",
                (principal.site, principal.actor, generation),
            ).fetchone():
                raise Denied("no active generation")
            if principal.db.execute(
                """SELECT 1 FROM legacy_unknown WHERE op=?
                   UNION ALL SELECT 1 FROM work_items WHERE op=?""",
                (op, op),
            ).fetchone():
                raise Conflict("historical operation")
            if not self.db.execute(
                "INSERT OR IGNORE INTO channel_receipt VALUES(?,?)", (op, generation)
            ).rowcount:
                raise Conflict("operation already recorded")
