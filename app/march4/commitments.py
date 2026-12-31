"""Two-party work with a single simulated reply and separate evidence of saving.

Only the trusted host gets LocalChannel. Actor requests cannot supply a delivery
receipt or a save receipt. The receiver stores a digest in another transaction
in the same SQLite file, so tests can interrupt delivery without any network.
"""

from dataclasses import dataclass
from sqlite3 import Connection

from .materials import Materials
from .store import Conflict, Denied, Unavailable, digest, write


SCHEMA = """
CREATE TABLE IF NOT EXISTS work_slots (
    slot TEXT PRIMARY KEY NOT NULL, sender TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS work_items (
    id TEXT PRIMARY KEY NOT NULL, slot TEXT NOT NULL UNIQUE REFERENCES work_slots(slot),
    op TEXT NOT NULL UNIQUE, reply_hash TEXT NOT NULL,
    material TEXT NOT NULL REFERENCES mat_items(key),
    peer TEXT NOT NULL, transferable INTEGER NOT NULL, owner TEXT NOT NULL,
    edit_generation INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'DRAFT', version INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0, terms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS work_receiver (
    op TEXT PRIMARY KEY NOT NULL, slot TEXT NOT NULL UNIQUE, reply_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_handover (
    item TEXT NOT NULL REFERENCES work_items(id), version INTEGER NOT NULL,
    accepted INTEGER NOT NULL, PRIMARY KEY(item, version)
);
CREATE TABLE IF NOT EXISTS work_votes (
    proposal INTEGER PRIMARY KEY, item TEXT NOT NULL REFERENCES work_items(id),
    proposer TEXT NOT NULL, base INTEGER NOT NULL, paused INTEGER NOT NULL,
    accepted INTEGER
);
CREATE TABLE IF NOT EXISTS work_saves (
    item TEXT PRIMARY KEY NOT NULL REFERENCES work_items(id),
    author TEXT NOT NULL, material TEXT NOT NULL, version INTEGER NOT NULL,
    body_hash TEXT NOT NULL,
    FOREIGN KEY(material, version) REFERENCES mat_revisions(key, version)
);
CREATE INDEX IF NOT EXISTS work_material ON work_items(material);
CREATE TRIGGER IF NOT EXISTS work_guard BEFORE INSERT ON mat_revisions
WHEN EXISTS (
    SELECT 1 FROM work_items i JOIN work_slots s USING(slot)
    WHERE i.material=NEW.key AND i.paused=1 AND NEW.author IN (s.sender,i.peer)
)
BEGIN
    SELECT RAISE(ABORT, 'shared pause');
END;
"""


def _validate(*names):
    if not all(isinstance(x, str) and x.strip() for x in names):
        raise ValueError("expected nonempty text")


def _flag(value):
    if type(value) is not bool:
        raise ValueError("expected boolean")
    return value


class LocalChannel:
    """Host-only simulated channel. Assignments come from trusted ingress."""

    def __init__(self, db: Connection):
        self.db = db

    def assign(self, slot: str, sender: str):
        _validate(slot, sender)
        with write(self.db):
            self.db.execute(
                "INSERT OR IGNORE INTO work_slots(slot,sender) VALUES(?,?)",
                (slot, sender),
            )
            row = self.db.execute("SELECT sender FROM work_slots WHERE slot=?", (slot,)).fetchone()
            if row["sender"] != sender:
                raise Conflict("reply slot already assigned")

    def revoke(self, slot: str):
        with write(self.db):
            self.db.execute("UPDATE work_slots SET enabled=0 WHERE slot=?", (slot,))

    def claim(self, work: str):
        """An interrupted claim is already uncertain, even before receipt."""
        if self.db.in_transaction:
            raise Conflict("dispatch requires its own commit")
        with write(self.db):
            row = self.db.execute(
                "SELECT * FROM work_items JOIN work_slots USING(slot) WHERE id=?",
                (work,),
            ).fetchone()
            if not row or row["state"] != "DRAFT":
                raise Conflict("no unused reply")
            current = Materials(self.db, row["sender"]).edit_generation(row["material"])
            if not row["enabled"] or current is None:
                raise Denied("dispatch permission withdrawn")
            if current != row["edit_generation"]:
                raise Conflict("reply requires review under the new grant")
            self.db.execute(
                "UPDATE work_items SET state='UNKNOWN', version=version+1 WHERE id=?",
                (work,),
            )
            return row["sender"], row["op"], row["slot"], row["reply_hash"]

    def deliver(self, work: str, *, lose_ack: bool = False):
        _flag(lose_ack)
        sender, op, slot, fingerprint = self.claim(work)
        with write(self.db):
            self.db.execute("INSERT INTO work_receiver VALUES(?,?,?)", (op, slot, fingerprint))
        if not lose_ack:
            Commitments(self.db, sender).verify_reply(work)


@dataclass(frozen=True)
class Plan:
    work: str
    actor: str
    version: int
    material_version: int
    terms: int
    edit_generation: int


class Commitments:
    """The host binds actor identity. A peer sees no reply text or ungranted draft."""

    def __init__(self, db: Connection, actor: str):
        self.db = db
        self.actor = actor
        self.materials = Materials(db, actor)

    def _get(self, work):
        row = self.db.execute(
            """SELECT i.*,s.sender FROM work_items i JOIN work_slots s USING(slot)
               WHERE id=? AND ? IN (s.sender,i.peer)""",
            (work, self.actor),
        ).fetchone()
        if not row:
            raise Unavailable("work unavailable")
        return row

    def inspect(self, work: str) -> dict:
        row = self._get(work)
        return {k: row[k] for k in ("id", "state", "version", "owner", "paused", "terms")}

    def prepare(
        self,
        work: str,
        slot: str,
        op: str,
        material: str,
        peer: str,
        reply: str,
        *,
        allow_transfer: bool = False,
    ):
        _validate(work, slot, op, material, peer, reply)
        _flag(allow_transfer)
        with write(self.db):
            grant = self.db.execute(
                "SELECT 1 FROM work_slots WHERE slot=? AND sender=? AND enabled=1",
                (slot, self.actor),
            ).fetchone()
            generation = self.materials.edit_generation(material)
            if not grant or self.actor == peer or generation is None:
                raise Denied("reply or material not authorized")
            values = (work, slot, op, digest(reply), material, peer, allow_transfer)
            self.db.execute(
                """INSERT OR IGNORE INTO work_items
                   (id,slot,op,reply_hash,material,peer,transferable,owner,edit_generation)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (*values, self.actor, generation),
            )
            row = self.db.execute(
                "SELECT id,slot,op,reply_hash,material,peer,transferable FROM work_items WHERE id=?",
                (work,),
            ).fetchone()
            if not row or tuple(row) != values:
                raise Conflict("operation, work or reply position already used")

    def review_reply(self, work: str, expected: int, reply: str, generation: int):
        """Only the original sender can bind an unsent draft to a reviewed grant."""
        with write(self.db):
            row = self._get(work)
            current = self.materials.edit_generation(row["material"])
            if self.actor != row["sender"] or current is None:
                raise Denied("sender and edit grant required")
            if (
                row["state"] != "DRAFT"
                or row["version"] != expected
                or digest(reply) != row["reply_hash"]
                or generation != current
            ):
                raise Conflict("reply or grant changed")
            self.db.execute(
                "UPDATE work_items SET edit_generation=?,version=version+1 WHERE id=?",
                (generation, work),
            )

    def verify_reply(self, work: str) -> bool:
        with write(self.db):
            row = self._get(work)
            received = self.db.execute(
                "SELECT 1 FROM work_receiver WHERE op=? AND slot=? AND reply_hash=?",
                (row["op"], row["slot"], row["reply_hash"]),
            ).fetchone()
            if received and row["state"] == "UNKNOWN":
                self.db.execute(
                    "UPDATE work_items SET state='ACTIVE',version=version+1 WHERE id=?",
                    (work,),
                )
            return bool(received)

    def handover(self, work: str, expected: int, *, accept: bool):
        _flag(accept)
        with write(self.db):
            row = self._get(work)
            if self.actor != row["peer"] or not row["transferable"]:
                raise Denied("handover unavailable")
            if row["version"] != expected or row["state"] != "ACTIVE" or row["owner"] == self.actor:
                raise Conflict("handover needs review")
            if accept and not self.materials.can_edit(row["material"]):
                raise Denied("missing independent edit grant")
            self.db.execute("INSERT INTO work_handover VALUES(?,?,?)", (work, expected, accept))
            self.db.execute(
                "UPDATE work_items SET owner=?,version=version+1 WHERE id=?",
                (self.actor if accept else row["owner"], work),
            )

    def propose(self, work: str, paused: bool) -> int:
        _flag(paused)
        with write(self.db):
            row = self._get(work)
            if row["state"] != "ACTIVE" or row["paused"] == paused:
                raise Conflict("no applicable change")
            return self.db.execute(
                "INSERT INTO work_votes(item,proposer,base,paused) VALUES(?,?,?,?)",
                (work, self.actor, row["terms"], paused),
            ).lastrowid

    def respond(self, work: str, proposal: int, *, accept: bool):
        _flag(accept)
        with write(self.db):
            row = self._get(work)
            vote = self.db.execute(
                "SELECT * FROM work_votes WHERE item=? AND proposal=?", (work, proposal)
            ).fetchone()
            if not vote or self.actor == vote["proposer"]:
                raise Denied("requires another party")
            if (
                row["state"] != "ACTIVE"
                or vote["accepted"] is not None
                or vote["base"] != row["terms"]
            ):
                raise Conflict("proposal expired")
            self.db.execute("UPDATE work_votes SET accepted=? WHERE proposal=?", (accept, proposal))
            if accept:
                self.db.execute(
                    "UPDATE work_items SET paused=?,terms=terms+1,version=version+1 WHERE id=?",
                    (vote["paused"], work),
                )

    def plan(self, work: str) -> Plan:
        with write(self.db):
            row = self._get(work)
            key = row["material"]
            generation = self.materials.edit_generation(key)
            if self.actor != row["owner"] or generation is None:
                raise Denied("work and material permissions both required")
            terms = self.db.execute(
                """SELECT SUM(i.terms) AS revision,MAX(i.paused) AS paused
                   FROM work_items i JOIN work_slots s USING(slot)
                   WHERE material=? AND ? IN (s.sender,i.peer)""",
                (key, self.actor),
            ).fetchone()
            if terms["paused"] or row["state"] != "ACTIVE":
                raise Conflict("work not writable")
            return Plan(
                work,
                self.actor,
                row["version"],
                self.materials.read(key)["version"],
                terms["revision"],
                generation,
            )

    def save(self, plan: Plan, body: str) -> int:
        """Append and bind the receipt in the same commit. Settlement may come later."""
        with write(self.db):
            if self.plan(plan.work) != plan:
                raise Conflict("stale work plan")
            key = self._get(plan.work)["material"]
            version = self.materials.revise(key, plan.material_version, body)
            self.db.execute(
                "INSERT INTO work_saves VALUES(?,?,?,?,?)",
                (plan.work, self.actor, key, version, digest(body)),
            )
            self.db.execute(
                "UPDATE work_items SET state='SAVED',version=version+1 WHERE id=?",
                (plan.work,),
            )
            return version

    def settle_save(self, work: str) -> bool:
        """Return True on the one transition to DONE; retries are harmless."""
        with write(self.db):
            row = self._get(work)
            if row["state"] != "SAVED":
                return False
            proof = self.db.execute(
                """SELECT 1 FROM work_saves s JOIN mat_revisions r
                   ON r.key=s.material AND r.version=s.version
                   AND r.digest=s.body_hash AND r.author=s.author
                   WHERE s.item=? AND s.material=? AND s.author=?""",
                (work, row["material"], row["owner"]),
            ).fetchone()
            if not proof:
                raise Conflict("save receipt unverifiable")
            self.db.execute(
                "UPDATE work_items SET state='DONE',version=version+1 WHERE id=?",
                (work,),
            )
            return True
