"""Integer simulation budget. Only the host can reserve, dispatch and reconcile.

One ledger per host. Settlements belong to the period of reservation, but all
unresolved holds reduce the currently available budget. A restart never releases
a hold just because its worker disappeared.
"""

from sqlite3 import Connection

from .store import Conflict, Denied, Unavailable, write


SCHEMA = """
CREATE TABLE IF NOT EXISTS fee_periods (
    sequence INTEGER PRIMARY KEY,
    period TEXT UNIQUE NOT NULL,
    initial INTEGER NOT NULL CHECK(initial >= 0)
);
CREATE TABLE IF NOT EXISTS fee_credits (
    request_id TEXT PRIMARY KEY NOT NULL,
    period TEXT NOT NULL REFERENCES fee_periods(period),
    units INTEGER NOT NULL CHECK(units > 0)
);
CREATE TABLE IF NOT EXISTS fee_ops (
    op TEXT PRIMARY KEY NOT NULL,
    actor TEXT NOT NULL,
    period TEXT NOT NULL REFERENCES fee_periods(period),
    ceiling INTEGER NOT NULL CHECK(ceiling >= 0),
    state TEXT NOT NULL CHECK(state IN ('held','sent','released','settled')),
    actual INTEGER CHECK(actual >= 0),
    evidence TEXT,
    CHECK((state='settled') = (actual IS NOT NULL)),
    CHECK((state='settled') = (evidence IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS fee_by_period ON fee_ops(period, state);
CREATE INDEX IF NOT EXISTS fee_by_state ON fee_ops(state);
CREATE TABLE IF NOT EXISTS fee_disputes (
    op TEXT NOT NULL REFERENCES fee_ops(op),
    actual INTEGER NOT NULL,
    evidence TEXT NOT NULL,
    PRIMARY KEY(op,actual,evidence)
);
"""


def _units(value: int):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("expected nonnegative integer simulation units")


def _id(value: str):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty identifier")
    return value


class Ledger:
    def __init__(self, db: Connection):
        self.db = db

    def start(self, period: str, limit: int):
        _id(period)
        _units(limit)
        with write(self.db):
            prior = self.db.execute(
                "SELECT * FROM fee_periods ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            if prior and prior["period"] == period and prior["initial"] == limit:
                return
            if self.db.execute("SELECT 1 FROM fee_periods WHERE period=?", (period,)).fetchone():
                raise Conflict("period closed or initial limit changed")
            self.db.execute("INSERT INTO fee_periods(period,initial) VALUES(?,?)", (period, limit))

    def summary(self) -> dict:
        # Read at one SQLite snapshot. Sum in Python so even abnormal bills
        # above a reservation ceiling cannot overflow the SQL accumulator.
        rows = self.db.execute("""
            WITH active AS (SELECT * FROM fee_periods ORDER BY sequence DESC LIMIT 1)
            SELECT 'base', initial, period FROM active
            UNION ALL SELECT 'credit', units, NULL FROM fee_credits JOIN active USING(period)
            UNION ALL SELECT 'held', ceiling, NULL FROM fee_ops WHERE state IN ('held','sent')
            UNION ALL SELECT 'spent', actual, NULL FROM fee_ops JOIN active USING(period)
                      WHERE state='settled'
            UNION ALL SELECT 'blocked', 1, NULL WHERE EXISTS (SELECT 1 FROM fee_disputes)
                      OR EXISTS (SELECT 1 FROM fee_ops WHERE actual>ceiling)
        """)
        totals = dict(base=0, credit=0, held=0, spent=0, blocked=0)
        period = None
        for kind, units, name in rows:
            if kind == "base":
                period = name
            totals[kind] += units
        if period is None:
            raise Unavailable("ledger has no active period")
        limit = totals["base"] + totals["credit"]
        blocked = bool(totals["blocked"])
        if period=='meter-only':
            limit=available=None
        else:
            available = max(0, limit - totals["spent"] - totals["held"])
        return dict(
            period=period,
            limit=limit,
            spent=totals["spent"],
            held=totals["held"],
            available=0 if blocked else available,
            blocked=blocked,
        )

    def top_up(self, units: int, request_id: str):
        _id(request_id)
        _units(units)
        if self.summary()["period"]=="meter-only":raise Denied("本档只计帧，无须补充")
        if not units:
            raise ValueError("empty top-up")
        with write(self.db):
            prior = self.db.execute(
                "SELECT units FROM fee_credits WHERE request_id=?", (request_id,)
            ).fetchone()
            if prior:
                if prior["units"] != units:
                    raise Conflict("top-up already recorded with a different amount")
                return
            self.db.execute(
                "INSERT INTO fee_credits VALUES (?,?,?)",
                (request_id, self.summary()["period"], units),
            )

    def _op(self, op: str):
        return self.db.execute("SELECT * FROM fee_ops WHERE op=?", (_id(op),)).fetchone()

    def reserve(self, op: str, actor: str, ceiling: int) -> bool:
        _id(actor)
        _units(ceiling)
        with write(self.db):
            prior = self._op(op)
            if prior:
                if prior["actor"] != actor or prior["ceiling"] != ceiling:
                    raise Conflict("operation already bound to another reservation")
                # An idempotent receipt is not permission for another dispatch.
                return prior["state"] != "released"
            account = self.summary()
            if account["blocked"] or (account["available"] is not None and account["available"] < ceiling):
                return False
            self.db.execute(
                "INSERT INTO fee_ops(op,actor,period,ceiling,state) VALUES(?,?,?,?,'held')",
                (op, actor, account["period"], ceiling),
            )
            return True

    def release(self, op: str):
        with write(self.db):
            row = self._op(op)
            if not row or row["state"] not in ("held", "released"):
                raise Conflict("only undispatched holds can be released")
            self.db.execute("UPDATE fee_ops SET state='released' WHERE op=?", (op,))

    def dispatch(self, op: str):
        with write(self.db):
            row = self._op(op)
            if not row or row["state"] != "held":
                raise Conflict("dispatch requires a fresh hold")
            account = self.summary()
            if account["blocked"] or (account["limit"] is not None and account["held"] + account["spent"] > account["limit"]):
                raise Denied("budget unavailable at dispatch")
            self.db.execute("UPDATE fee_ops SET state='sent' WHERE op=?", (op,))

    def settle(self, op: str, actual: int, evidence: str):
        """Evidence is an opaque host receipt scoped to this operation."""
        _id(evidence)
        _units(actual)
        with write(self.db):
            row = self._op(op)
            if not row or row["state"] not in ("sent", "settled"):
                raise Conflict("settlement requires a dispatched operation")
            if row["state"] == "sent":
                self.db.execute(
                    "UPDATE fee_ops SET state='settled',actual=?,evidence=? WHERE op=?",
                    (actual, evidence, op),
                )
                return
            if row["actual"] == actual and row["evidence"] == evidence:
                return
            self.db.execute(
                "INSERT OR IGNORE INTO fee_disputes VALUES(?,?,?)", (op, actual, evidence)
            )
        # If nested, the host must catch this conflict inside its transaction
        # to retain the dispute. The outer transaction owns the final commit.
        raise Conflict("inconsistent receipt for settled operation")
