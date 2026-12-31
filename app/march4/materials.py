"""Versioned originals and a disposable, per-actor reference catalog.

The host supplies the actor and stable object keys. A title is never a key.
Read grants default to one selected revision. A grant alone does
not add anything to the recipient's chosen catalog or wake the recipient.
"""

from sqlite3 import Connection, IntegrityError

from .store import Conflict, Denied, Unavailable, digest, write


_CATALOG = """
CREATE TABLE IF NOT EXISTS mat_catalog (
    actor TEXT NOT NULL,
    key TEXT NOT NULL REFERENCES mat_items(key),
    PRIMARY KEY (actor, key)
)
"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS mat_items (
    key TEXT PRIMARY KEY NOT NULL,
    owner TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mat_revisions (
    key TEXT NOT NULL REFERENCES mat_items(key),
    version INTEGER NOT NULL CHECK (version > 0),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (key, version)
);
CREATE TABLE IF NOT EXISTS mat_grants (
    actor TEXT NOT NULL,
    key TEXT NOT NULL REFERENCES mat_items(key),
    -- NULL is a revoked grant. Keep the generation even after revocation.
    edit INTEGER CHECK (edit IN (0,1)),
    generation INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (actor, key)
);
CREATE VIEW IF NOT EXISTS mat_access AS
    SELECT key, owner AS actor, 1 AS edit, 0 AS generation FROM mat_items
    UNION ALL
    SELECT key, actor, edit, generation FROM mat_grants WHERE edit IS NOT NULL;
"""
    + _CATALOG
    + ";"
)

_METADATA = """
    r.key, r.version, r.title, r.author, r.digest, r.created_at, i.owner, i.source
"""
_VISIBLE = """
    FROM hr_versions AS a
    JOIN mat_items AS i ON i.key = a.key
    JOIN mat_revisions AS r ON r.rowid = a.revision_id
    WHERE a.actor = ?
"""
_LATEST = "(SELECT MAX(v.version) FROM hr_versions v WHERE v.key=a.key AND v.actor=a.actor)"


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")
    return value


def _version(value: int) -> int:
    if type(value) is not int or not 1 <= value < 2**63:
        raise ValueError("expected a positive revision number")
    return value


class Materials:
    def __init__(self, db: Connection, actor: str):
        self.db = db
        self.actor = _name(actor)

    def _append(self, key: str, version: int, title: str, body: str) -> int:
        if not isinstance(body, str):
            raise ValueError("expected text body")
        try:
            self.db.execute(
                """INSERT INTO mat_revisions(key, version, title, body, author, digest)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (key, version, _name(title), body, self.actor, digest(body)),
            )
        except IntegrityError as exc:
            # A shared agreement can also fence direct participant edits.
            raise Conflict("material revision blocked") from exc
        return version

    def create(self, key: str, title: str, body: str, source: str = "self") -> int:
        with write(self.db):
            new = self.db.execute(
                """INSERT INTO mat_items(key, owner, source) VALUES (?,?,?)
                   ON CONFLICT(key) DO NOTHING""",
                (_name(key), self.actor, _name(source)),
            )
            if not new.rowcount:
                raise Conflict("material key already allocated")
            self.index(key)
            return self._append(key, 1, title, body)

    def read(self, key: str, version: int | None = None) -> dict:
        """Read one fixed or latest revision under the current grant."""
        if version is not None:
            _version(version)
        row = self.db.execute(
            f"SELECT {_METADATA}, r.body {_VISIBLE} "
            f"AND a.key = ? AND r.version = COALESCE(?, {_LATEST})",
            (self.actor, _name(key), version),
        ).fetchone()
        if not row or digest(row["body"]) != row["digest"]:
            raise Unavailable("material unavailable")
        return dict(row)

    def _access(self, key: str):
        return self.db.execute(
            """SELECT owner, edit, generation FROM mat_access JOIN mat_items USING (key)
               WHERE actor = ? AND key = ?""",
            (self.actor, _name(key)),
        ).fetchone()

    def edit_generation(self, key: str) -> int | None:
        """A current edit grant, scoped to this actor and key. Owners use 0."""
        access = self._access(key)
        return access["generation"] if access and access["edit"] else None

    def can_edit(self, key: str) -> bool:
        return self.edit_generation(key) is not None

    def revise(self, key: str, expected: int, body: str, *, title: str | None = None) -> int:
        """Append with an optimistic version check inside the caller's transaction."""
        with write(self.db):
            previous = self.read(key)
            if not self.can_edit(key):
                raise Denied("read-only material")
            if previous["version"] != _version(expected):
                raise Conflict("material changed")
            return self._append(
                key, expected + 1, previous["title"] if title is None else title, body
            )

    def _check_owner(self, key: str, peer: str) -> None:
        access = self._access(key)
        if not access:
            raise Unavailable("material unavailable")
        if access["owner"] != self.actor or _name(peer) == self.actor:
            raise Denied("only the owner may grant another actor access")

    def grant(self, key: str, peer: str, *, edit: bool = False, version=None,
              history: bool = False, follow: bool = False, copy: bool = False, narrow: bool = False) -> None:
        """A new read grant selects one authorized version. Editing is a separate
        trusted whole-object agreement. Existing v7 records are never rewritten
        just because the database was opened."""
        if any(type(x) is not bool for x in (edit,history,follow,copy,narrow)):
            raise ValueError("grant flags must be boolean")
        with write(self.db):
            self._check_owner(key, peer)
            if edit and (version is not None or history or follow or copy or narrow):
                raise Denied("incompatible editing contract")
            original = self.read(key,version)
            if self.db.execute("""SELECT 1 FROM private_origin
                    WHERE actor=? AND kind='note' AND ref=?""",(self.actor,key)).fetchone():
                raise Denied("private origin")
            selected = original["version"]
            begin = 1 if edit or history else selected
            end = None if edit or follow else selected
            retained = self.db.execute("""SELECT g.edit,s.first_version,s.last_version,s.can_copy
                     FROM mat_grants g LEFT JOIN hr_scope s USING(actor,key)
                     WHERE g.actor=? AND g.key=? AND g.edit IS NOT NULL""",(peer,key)).fetchone()
            if narrow:
                if (not retained or begin < retained["first_version"]
                        or (retained["last_version"] is not None and
                            (end is None or end > retained["last_version"]))
                        or (copy and not retained["can_copy"])):
                    raise Denied("would increase scope")
            if retained and tuple(retained)==(int(edit),begin,end,int(copy)):
                return
            self.db.execute("""INSERT INTO mat_grants(actor,key,edit) VALUES(?,?,?)
                    ON CONFLICT(actor,key) DO UPDATE SET edit=excluded.edit,generation=generation+1""",
                    (peer,key,int(edit)))
            self.db.execute("""INSERT INTO hr_scope(actor,key,first_version,last_version,can_copy)
                    VALUES(?,?,?,?,?) ON CONFLICT(actor,key) DO UPDATE SET
                    first_version=excluded.first_version,last_version=excluded.last_version,
                    can_copy=excluded.can_copy""",(peer,key,begin,end,int(copy)))

    def keep(self, key, version, local):
        """Only an explicit, current independent-copy permission permits this operation."""
        with write(self.db):
            source = self.read(key,version)
            row = self.db.execute("""SELECT 1 FROM hr_scope s JOIN mat_grants g USING(actor,key)
                         WHERE s.key=? AND s.actor=? AND g.edit IS NOT NULL AND s.can_copy=1""",
                         (key,self.actor)).fetchone()
            if not row or source["owner"]==self.actor:
                raise Denied("no independent copy grant")
            name = f"{len(self.actor)}:{self.actor}:{_name(local)}"
            if len(name.encode()) > 1024:
                raise ValueError("copy key too long")
            self.create(name,source["title"],source["body"],"private_copy")
            self.db.execute("INSERT OR IGNORE INTO private_origin VALUES(?,?,?)",(self.actor,"note",name))
            self.db.execute("""INSERT INTO hr_receipts(actor,local,source,version,digest,generation)
                        VALUES(?,?,?,?,?,?)""",(self.actor,name,key,version,source["digest"],
                        self._access(key)["generation"]))

    def revoke(self, key: str, peer: str) -> None:
        with write(self.db):
            self._check_owner(key, peer)
            self.db.execute(
                """UPDATE mat_grants SET edit = NULL, generation = generation + 1
                   WHERE actor = ? AND key = ? AND edit IS NOT NULL""",
                (peer, key),
            )

    def _list(self, indexed: bool, after: str | None, limit: int) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        if after is not None:
            _name(after)
        sql = f"SELECT {_METADATA} {_VISIBLE} AND a.key > ? AND r.version = {_LATEST}"
        if indexed:
            sql += """ AND EXISTS (SELECT 1 FROM mat_catalog AS c
                                   WHERE c.actor = a.actor AND c.key = a.key)"""
        rows = self.db.execute(sql + " ORDER BY a.key LIMIT ?", (self.actor, after or "", limit))
        return [dict(row) for row in rows]

    def originals(self, *, after: str | None = None, limit: int = 100) -> list[dict]:
        """Independent recovery path. No personal catalog lookup or body retrieval."""
        return self._list(False, after, limit)

    def catalog(self, *, after: str | None = None, limit: int = 100) -> list[dict]:
        return self._list(True, after, limit)

    def index(self, key: str) -> None:
        with write(self.db):
            if not self._access(key):
                raise Unavailable("material unavailable")
            self.db.execute(
                "INSERT OR IGNORE INTO mat_catalog(actor, key) VALUES (?, ?)",
                (self.actor, key),
            )

    def unindex(self, key: str) -> None:
        with write(self.db):
            self.db.execute(
                "DELETE FROM mat_catalog WHERE actor = ? AND key = ?",
                (self.actor, _name(key)),
            )

    def clear_catalog(self) -> None:
        with write(self.db):
            self.db.execute("DELETE FROM mat_catalog WHERE actor = ?", (self.actor,))

    def rebuild_catalog(self) -> None:
        """Recreate visible references, not previous personal classifications."""
        with write(self.db):
            self.db.execute(_CATALOG)
            self.clear_catalog()
            self.db.execute(
                """INSERT INTO mat_catalog(actor, key)
                   SELECT actor, key FROM mat_access WHERE actor = ?""",
                (self.actor,),
            )
