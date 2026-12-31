"""Shared local storage primitives. Each thread or process owns a connection."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


class Conflict(Exception):
    """Request conflicts with a prior result or the current revision."""


class Denied(Exception):
    """The operation is outside the caller's grant."""


class Unavailable(Exception):
    """No visible object at this address."""


def canonical(obj) -> str:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def open_db(path: str | Path, *, create=True, readonly=False) -> sqlite3.Connection:
    if not create or readonly:
        uri = Path(path).resolve().as_uri() + ('?mode=ro' if readonly else '?mode=rw')
        db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)
    else:
        db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=FULL")
    return db


def open_existing(path: str | Path, *, readonly=False) -> sqlite3.Connection:
    return open_db(path, create=False, readonly=readonly)


@contextmanager
def write(db: sqlite3.Connection):
    """Serialize read/modify/write, allowing nested library operations to roll back."""
    nested = db.in_transaction
    point = "s" + uuid4().hex if nested else ""
    db.execute("SAVEPOINT " + point if nested else "BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("RELEASE " + point if nested else "COMMIT")
    except BaseException:
        if db.in_transaction:
            if nested:
                db.execute("ROLLBACK TO " + point)
                db.execute("RELEASE " + point)
            else:
                db.rollback()
        raise
