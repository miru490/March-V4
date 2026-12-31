"""A two-party agreement to switch private rule versions in a single local commit."""

import json
from uuid import uuid4

from .rules import Rules
from .store import Conflict, Denied, Unavailable, canonical, digest, write


SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_switch(
    ticket TEXT PRIMARY KEY, sender TEXT NOT NULL, peer TEXT NOT NULL, meaning TEXT NOT NULL,
    nonce TEXT NOT NULL, first_pin TEXT NOT NULL, second_pin TEXT, fingerprint TEXT,
    first_yes INTEGER NOT NULL DEFAULT 0, second_yes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN', CHECK(sender <> peer)
);
"""


class Switches:
    """Only the shared meaning is public to both parties. Pins remain private."""

    def __init__(self, db, actor):
        self.db, self.actor = db, actor

    def _row(self, ticket):
        row = self.db.execute(
            "SELECT * FROM rule_switch WHERE ticket=? AND ? IN (sender,peer)", (ticket, self.actor)
        ).fetchone()
        if row is None:
            raise Unavailable()
        return row

    def _pin(self, actor, name, version):
        rules = Rules(self.db, actor)
        row = rules._program(name)
        if not row["active"] or not rules._authorized(row):
            raise Denied()
        if row["version"] == version:
            raise Conflict("select a different version")
        return canonical(
            {
                "name": name,
                "epoch": row["epoch"],
                "from": row["version"],
                "to": version,
                "source": digest(rules.source(name, row["version"])),
                "target": digest(rules.source(name, version)),
            }
        )

    def offer(self, peer, name, version, *, meaning=""):
        if type(meaning) is not str or len(meaning) > 512:
            raise ValueError("expected a short public description")
        if peer == self.actor or type(peer) is not str or not peer.strip() or len(peer) > 128:
            raise ValueError("invalid peer")
        ticket = uuid4().hex
        with write(self.db):
            pin = self._pin(self.actor, name, version)
            self.db.execute(
                "INSERT INTO rule_switch(ticket,sender,peer,meaning,nonce,first_pin) "
                "VALUES(?,?,?,?,?,?)",
                (ticket, self.actor, peer, meaning, uuid4().hex, pin),
            )
        return ticket

    @staticmethod
    def _fingerprint(row, second):
        # The private nonce prevents guessing a peer's short program name by enumeration.
        return digest(
            [
                row["nonce"],
                row["ticket"],
                row["sender"],
                row["peer"],
                row["meaning"],
                row["first_pin"],
                second,
            ]
        )

    def join(self, ticket, name, version):
        with write(self.db):
            row = self._row(ticket)
            if row["peer"] != self.actor:
                raise Denied()
            if row["status"] != "OPEN":
                raise Conflict("offer already closed")
            pin = self._pin(self.actor, name, version)
            fingerprint = self._fingerprint(row, pin)
            self.db.execute(
                "UPDATE rule_switch SET second_pin=?,fingerprint=?,status='PENDING' WHERE ticket=?",
                (pin, fingerprint, ticket),
            )
            return fingerprint

    def view(self, ticket):
        row = self._row(ticket)
        first = row["sender"] == self.actor
        pin = row["first_pin" if first else "second_pin"]
        return {
            "ticket": ticket,
            "peer": row["peer" if first else "sender"],
            "meaning": row["meaning"],
            "own": json.loads(pin) if pin else None,
            "fingerprint": row["fingerprint"],
            "status": row["status"],
            "approved": bool(row["first_yes" if first else "second_yes"]),
        }

    def _current(self, row):
        if self._fingerprint(row, row["second_pin"]) != row["fingerprint"]:
            return False
        try:
            for actor, raw in [(row["sender"], row["first_pin"]), (row["peer"], row["second_pin"])]:
                pin = json.loads(raw)
                if self._pin(actor, pin["name"], pin["to"]) != raw:
                    return False
        except (Conflict, Denied, Unavailable, ValueError, RecursionError):
            return False
        return True

    def decide(self, ticket, fingerprint, accept):
        """Consent covers both sealed pins. A failed second activation undoes the first."""
        with write(self.db):
            row = self._row(ticket)
            if type(accept) is not bool or row["fingerprint"] != fingerprint:
                raise Conflict("wrong proposal")
            if row["status"] not in ("OPEN", "PENDING"):
                return row["status"]
            if not accept:
                status = "REFUSED"
            elif row["status"] == "OPEN":
                raise Conflict("both versions required")
            elif not self._current(row):
                status = "STALE"
            else:
                first = row["sender"] == self.actor
                self.db.execute(
                    "UPDATE rule_switch SET first_yes=?,second_yes=? WHERE ticket=?",
                    (first or row["first_yes"], not first or row["second_yes"], ticket),
                )
                if not row["second_yes" if first else "first_yes"]:
                    return "PENDING"
                for owner, raw in [
                    (row["sender"], row["first_pin"]),
                    (row["peer"], row["second_pin"]),
                ]:
                    pin = json.loads(raw)
                    Rules(self.db, owner).activate(pin["name"], pin["to"])
                status = "COMMITTED"
            self.db.execute("UPDATE rule_switch SET status=? WHERE ticket=?", (status, ticket))
            return status
