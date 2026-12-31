"""Private, versioned predicates. Inputs and access decisions come from the host.

The only possible output is a local literal hint. The caller must independently
authorize publication. Work units cover child creation and evaluations, not money.
"""

from __future__ import annotations

import json
from uuid import uuid4

from . import expressions
from .store import Conflict, Denied, Unavailable, canonical, digest, write

SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_program(
    owner TEXT NOT NULL, name TEXT NOT NULL, parent TEXT, root TEXT NOT NULL,
    delegates INTEGER NOT NULL, quota INTEGER, used INTEGER NOT NULL DEFAULT 0,
    version INTEGER, active INTEGER NOT NULL DEFAULT 0, epoch INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(owner,name), CHECK(used>=0 AND ((quota IS NULL AND parent IS NULL
        AND name=root AND delegates=0) OR (quota IS NOT NULL AND used<=quota))),
    FOREIGN KEY(owner,parent) REFERENCES rule_program(owner,name)
);
CREATE TABLE IF NOT EXISTS rule_artifact(
    owner TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
    spec TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(owner,name,version),
    FOREIGN KEY(owner,name) REFERENCES rule_program(owner,name)
);
CREATE TABLE IF NOT EXISTS rule_job(
    owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
    epoch INTEGER NOT NULL, fingerprint TEXT NOT NULL, payload TEXT, result TEXT, status TEXT,
    PRIMARY KEY(owner,id), FOREIGN KEY(owner,name,version)
        REFERENCES rule_artifact(owner,name,version)
);
"""


def _label(s):
    if type(s) is not str or not s.strip() or len(s) > 128:
        raise ValueError("expected a short nonempty label")
    return s


def _scalar(x):
    return (
        type(x) is bool
        or (type(x) is int and abs(x) < 2**63)
        or (type(x) is str and len(x) <= 4096)
    )


def _spec(spec):
    if type(spec) is dict and "expr" in spec:
        expressions.inspect(spec)
        return spec
    keys = {"field", "equals", "emit"}
    if type(spec) is not dict or not keys <= spec.keys() <= keys | {"required"}:
        raise ValueError("invalid rule fields")
    field = _label(spec["field"])
    fields = spec.get("required", [])
    if type(fields) is not list or len(fields) > 32:
        raise ValueError("invalid required fields")
    required = list(dict.fromkeys([_label(k) for k in fields] + [field]))
    if len(required) > 32:
        raise ValueError("too many required fields")
    if not _scalar(spec["equals"]) or spec["equals"] == "":
        raise ValueError("expected a nonempty scalar")
    return {
        "field": field,
        "equals": spec["equals"],
        "emit": _label(spec["emit"]),
        "required": required,
    }


def _payload(data):
    if type(data) is not dict or len(data) > 32:
        raise ValueError("expected a small record")
    for key, value in data.items():
        _label(key)
        if value is not None and not _scalar(value):
            raise ValueError("expected a small scalar")
    return data.copy()


def _result(status, *, missing=None, emitted=None):
    return {"status": status, "missing": missing or [], "emitted": emitted or []}


def _evaluate(spec, data):
    if "expr" in spec:
        return expressions.evaluate(spec, data)
    missing = [k for k in spec["required"] if k not in data]
    if missing:
        return _result("INPUT_MISSING", missing=missing)
    if any(data[k] in (None, "") for k in spec["required"]):
        return _result("INCONCLUSIVE")
    value, target = data[spec["field"]], spec["equals"]
    if type(value) is not type(target):
        return _result("INCONCLUSIVE")
    if value != target:
        return _result("NO_MATCH")
    return _result("MATCH", emitted=[spec["emit"]])


class Rules:
    def __init__(self, db, actor):
        self.db, self.actor = db, _label(actor)

    def trial(self, spec, payload, *, allowed=True):
        if allowed is not True:
            return _result("DENIED")
        return _evaluate(_spec(spec), _payload(payload))

    def _program(self, name):
        row = self.db.execute(
            "SELECT * FROM rule_program WHERE owner=? AND name=?", (self.actor, _label(name))
        ).fetchone()
        if row is None:
            raise Unavailable()
        return row

    def _contract(self, name):
        # Standalone legacy rule stores do not carry the host extension.
        if not self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_contract'"
        ).fetchone():
            return None
        return self.db.execute("SELECT * FROM work_contract WHERE actor=? AND name=?",
                               (self.actor,name)).fetchone()

    def _automatic_origin(self, name, source):
        """An automatic foreign arrival must not charge an own-source family.

        The remaining quota is shared. A passive sibling or an agenda predicate
        could otherwise signal another reader's activity to a public producer.
        """
        contract = self._contract(name)
        if contract and contract["source"] == self.actor and source != self.actor:
            raise Denied("foreign input to own-source family")
        return contract

    def _authorized(self, row, *, ignore_pause=False):
        if not ignore_pause and self.held(row['root']):
            return False
        root = self._contract(row["root"])
        if root and root["revoked"]:
            return False
        # A paused parent need not run for an existing child to keep working.
        seen = set()
        while row["parent"] is not None:
            if row["name"] in seen:
                return False
            seen.add(row["name"])
            row = self._program(row["parent"])
            if not row["delegates"]:
                return False
        return True

    def held(self, root):
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_pause'").fetchone()
        return bool(exists and self.db.execute("SELECT 1 FROM hr_pause WHERE actor=? AND root=?",
                                              (self.actor,root)).fetchone())

    def ordinary(self, root):
        table = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_ordinary'").fetchone()
        return bool(table and self.db.execute("""SELECT 1 FROM hr_ordinary u
            JOIN rule_program r ON u.owner=r.owner AND u.root=r.name
            WHERE u.owner=? AND u.root=? AND r.parent IS NULL AND r.root=r.name
              AND r.delegates=0 AND r.quota IS NULL""", (self.actor,root)).fetchone())

    def policy(self, root):
        family = self._program(root)
        if self.ordinary(root):
            return dict(limit="ordinary", quota=None, remaining=None, used=family["used"])
        return dict(limit="agreement" if self._contract(root) else "bounded",
                    quota=family["quota"], remaining=family["quota"]-family["used"], used=family["used"])

    def _spend(self, root):
        if self.ordinary(root):
            return self.db.execute("""UPDATE rule_program SET used=used+1
                   WHERE owner=? AND name=? AND quota IS NULL""",(self.actor,root)).rowcount==1
        return (
            self.db.execute(
                "UPDATE rule_program SET used=used+1 WHERE owner=? AND name=? AND used<quota",
                (self.actor, root),
            ).rowcount
            == 1
        )

    def register(self, name, spec, *, quota=None, parent=None, can_delegate=None, ordinary=False):
        """Append an immutable version. Existing grant, ancestry and quota never reset."""
        spec = _spec(spec)
        if ordinary and (parent is not None or quota is not None or can_delegate is not None):
            raise Conflict("ordinary choices cannot issue a delegation")
        if can_delegate is not None and type(can_delegate) is not bool:
            raise ValueError("invalid delegation flag")
        with write(self.db):
            key = (self.actor, _label(name))
            current = self.db.execute(
                "SELECT MAX(version) FROM rule_artifact WHERE owner=? AND name=?", key
            ).fetchone()[0]
            if current:
                if self._contract(name):
                    raise Denied("commissioned definitions are immutable")
                if parent is not None or quota is not None or can_delegate is not None:
                    raise Conflict("revision cannot redefine the grant")
            else:
                root = name
                if parent is not None:
                    p = self._program(parent)
                    if (
                        not p["active"]
                        or not p["delegates"]
                        or not self._authorized(p)
                        or quota is not None
                        or not self._spend(p["root"])
                    ):
                        raise Denied("delegation unavailable")
                    root, quota = p["root"], 0
                elif quota is None and not ordinary:
                    # The standalone, unextended low-level library has no native registration.
                    if can_delegate is None and self.db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_ordinary'").fetchone():
                        ordinary = True
                    else:
                        quota = 10
                if not ordinary and (type(quota) is not int or not 0 <= quota < 2**63):
                    raise ValueError("invalid quota")
                self.db.execute(
                    "INSERT INTO rule_program(owner,name,parent,root,delegates,quota) "
                    "VALUES(?,?,?,?,?,?)",
                    (*key, parent, root, bool(can_delegate), quota),
                )
                if ordinary:
                    self.db.execute("INSERT INTO hr_ordinary VALUES(?,?)", key)
            version = (current or 0) + 1
            self.db.execute(
                "INSERT INTO rule_artifact VALUES(?,?,?,?,?)",
                (*key, version, canonical(spec), digest(spec)),
            )
            return version

    def source(self, name, version):
        """Read a verified private copy even while a program is paused."""
        if type(version) is not int or not 0 < version < 2**63:
            raise ValueError("invalid version")
        row = self.db.execute(
            "SELECT spec,checksum FROM rule_artifact WHERE owner=? AND name=? AND version=?",
            (self.actor, name, version),
        ).fetchone()
        if row is None:
            raise Unavailable()
        spec = _spec(json.loads(row["spec"]))
        if digest(spec) != row["checksum"]:
            raise ValueError("artifact checksum mismatch")
        return spec

    def activate(self, name, version):
        with write(self.db):
            if not self._authorized(self._program(name)):
                raise Denied()
            self.source(name, version)
            self.db.execute(
                "UPDATE rule_program SET version=?,active=1,epoch=epoch+1 "
                "WHERE owner=? AND name=? AND (version IS NOT ? OR active=0)",
                (version, self.actor, name, version),
            )

    def rollback(self, name, version):
        with write(self.db):
            current = self._program(name)["version"]
            if current is None or type(version) is not int or version >= current:
                raise Conflict("expected an older version")
            self.activate(name, version)

    def pause(self, name):
        with write(self.db):
            self._program(name)
            self.db.execute(
                "UPDATE rule_program SET active=0,epoch=epoch+1 "
                "WHERE owner=? AND name=? AND active=1",
                (self.actor, name),
            )

    def revoke(self, name):
        """Permanently withdraw this program's delegation to all descendants."""
        with write(self.db):
            self._program(name)
            self.db.execute(
                "UPDATE rule_program SET delegates=0 WHERE owner=? AND name=?", (self.actor, name)
            )

    def programs(self):
        return [
            r[0]
            for r in self.db.execute(
                "SELECT name FROM rule_program WHERE owner=? ORDER BY name", (self.actor,)
            )
        ]

    def inspect(self, name, *, after=0, limit=-1):
        with write(self.db):
            row = self._program(name)
            family = self._program(row["root"])
            versions = self.db.execute(
                "SELECT version,checksum FROM rule_artifact WHERE owner=? AND name=? "
                "AND version>? ORDER BY version LIMIT ?",
                (self.actor, name, after, limit),
            )
            failed = self.db.execute(
                "SELECT id,version FROM rule_job WHERE owner=? AND name=? "
                "AND status='FAILED' ORDER BY rowid DESC LIMIT 1",
                (self.actor, name),
            ).fetchone()
            return {
                "name": name,
                "version": row["version"],
                "parent": row["parent"],
                "active": bool(row["active"]),
                "authorized": self._authorized(row, ignore_pause=True),
                "can_delegate": bool(row["delegates"]),
                **self.policy(row["root"]),
                "family_paused": self.held(row["root"]),
                "versions": [dict(v) for v in versions],
                "last_failure": dict(failed) if failed else None,
            }

    def queue(self, name, payload, *, request_id=None, allowed=True):
        if allowed is not True:
            raise Denied()
        job = uuid4().hex if request_id is None else _label(request_id)
        data = _payload(payload)
        fingerprint = digest([_label(name), data])
        with write(self.db):
            row = self._program(name)
            old = self.db.execute(
                "SELECT fingerprint FROM rule_job WHERE owner=? AND id=?", (self.actor, job)
            ).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise Conflict("request already bound")
                return job
            if not self._authorized(row) or not row["active"]:
                raise Denied()
            self.db.execute(
                "INSERT INTO rule_job VALUES(?,?,?,?,?,?,?,NULL,NULL)",
                (self.actor, job, name, row["version"], row["epoch"], fingerprint, canonical(data)),
            )
        return job

    def dispatch(self, job, *, allowed=True):
        """Recheck eligibility at the local effect boundary. Consume denied jobs."""
        with write(self.db):
            key = (self.actor, _label(job))
            task = self.db.execute("SELECT * FROM rule_job WHERE owner=? AND id=?", key).fetchone()
            if task is None:
                if allowed is not True:
                    return _result("DENIED")
                raise Unavailable()
            row = self._program(task["name"])
            if allowed is not True or not self._authorized(row):
                result = _result("DENIED")
            elif task["result"] is not None:
                return json.loads(task["result"])
            elif (
                row["epoch"] != task["epoch"]
                or row["version"] != task["version"]
                or not row["active"]
            ):
                result = _result("STALE")
            elif not self._spend(row["root"]):
                result = _result("LIMITED")
            else:
                try:
                    spec = self.source(row["name"], task["version"])
                    data = _payload(json.loads(task["payload"]))
                    if digest([row["name"], data]) != task["fingerprint"]:
                        raise ValueError("queued input changed")
                    result = _evaluate(spec, data)
                except (ValueError, TypeError, RecursionError, Unavailable):
                    self.pause(row["name"])
                    result = _result("FAILED")
            if result["status"] != "DENIED":
                result.update(run_id=job, version=task["version"])
            self.db.execute(
                "UPDATE rule_job SET payload=NULL,result=?,status=? "
                "WHERE owner=? AND id=? AND result IS NULL",
                (canonical(result), result["status"], *key),
            )
            return result

    def run(self, name, payload, *, allowed=True, request_id=None):
        if allowed is not True:
            if request_id is not None:
                return self.dispatch(request_id, allowed=False)
            return _result("DENIED")
        try:
            job = self.queue(name, payload, request_id=request_id)
        except Denied:
            return _result("DENIED")
        return self.dispatch(job, allowed=allowed)
