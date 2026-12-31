"""Independent dispatch after a failed march/2 choice.

By default an error is not an alarm. There is no retry worker. Use the already durable
dispatch time, condition identities and delivery IDs to distinguish a fresh
opportunity from the failed one. Old requests remain terminal and replayable
as receipts, never as action lists. No new database schema is needed.
"""

from dataclasses import dataclass
from uuid import uuid4

from . import agenda, conditions, inbox
from .store import write

ORIGIN = "next-opportunity:"
# These decisions have already had their chance. A refusal never grants
# another one on the same trigger, even when settlement recovery is enabled.
# Only a separate trigger selected by assess() can proceed.
INDEPENDENT_ONLY = frozenset({
    "not_connected",
    "duplicate_budget_policy",
    "legacy_funding",
    "clean_context_required",
    "scope_mismatch",
    "conflicting_edits",
    "adapt_denied",
    "one_network_change",
    "private_input",
    "incompatible_component",
    "unseen_version",
    "no_prediction",
    "already_learned",
    "learning_disabled",
    "different_version_or_grant",
    "feedback_expired",
    "ambiguous_recipient",
    "unread_or_unrelated",
    "no_forward",
    "late_after_held",
    "reply_context_blocked",
    "provider_no_decision",
    "local_unsent",
})
REASONS = frozenset(
    (
        inbox.STALE,
        "invalid_output",
        "invalid_choice",
        "restricted_or_stale_basis",
        "material_advanced",
        "key_limit",
        "step_limit",
        "unit_limit",
        "input_limit",
        "turn_limit",
        "source_withheld",
        "provider_rejected",
        "transport_expired",
        "late_after_timeout",
        "late_after_truncated",
        "late_after_oversize",
        "late_after_crash",
        "late_after_terminated",
        "late_after_framing",
        "late_after_deadline",
    )
) | INDEPENDENT_ONLY


def _base(db, row):
    # A personal choice/replan ends a run of failures. Changing a grant does not.
    found = db.execute(
        """SELECT revision,origin FROM host_change
           WHERE actor=? AND revision<=? AND origin!='grant changed'
             AND origin NOT LIKE ? ORDER BY revision DESC LIMIT 1""",
        (row["actor"], row["revision"], inbox.RECOVERY + "%"),
    ).fetchone()
    if found["origin"].startswith(ORIGIN):
        return int(found["origin"][len(ORIGIN) :])
    return found["revision"]


def previous(db, row):
    """Keep an existing failure fenced across grant toggles or an obsolete
    new opportunity. Do not change historical legacy or inbox recovery rules.
    """
    change = db.execute(
        "SELECT origin FROM host_change WHERE actor=? AND revision=?",
        (row["actor"], row["revision"]),
    ).fetchone()
    origin = change["origin"]
    if origin != "grant changed" and not origin.startswith(ORIGIN):
        return None
    if origin == "grant changed" and inbox._recheck_plan(db, row) is not None:
        # The inbox path has its own guard for a failed or late clean retry.
        return None
    return db.execute(
        """SELECT t.* FROM host_turn t
           WHERE actor=? AND revision>=? AND revision<? AND phase='invalid'
           AND (EXISTS (SELECT 1 FROM session_turn s WHERE s.turn=t.op)
                OR (sent IS NULL AND reason='input_limit'))
           ORDER BY revision DESC LIMIT 1""",
        (row["actor"], _base(db, row), row["revision"]),
    ).fetchone()


@dataclass(frozen=True)
class Plan:
    base: int
    cause: str | None
    delivery: str | None
    next_at: int | None
    reason: str
    earlier_notices: int = 0
    reconciled: bool = False
    prior_tool_calls: int = 0


def inherited_scope(db, turn, fresh):
    """Carry the scope of the surviving clock through a failed interruption.

    The reentry revision is a bookkeeping change. It cannot be used to
    enlarge the issuer's original permission. An unrelated wake (an event
    or an independent agenda item) does not consume this clock scope.
    """
    if not fresh or fresh.cause != "clock" or turn["cause"] != "clock":
        return None
    prior = db.execute(
        """SELECT p.purpose
           FROM host_change old
           JOIN scoped04 p ON p.actor=old.actor AND p.rev=old.revision AND p.origin=old.origin
           JOIN host_change current ON current.actor=old.actor AND current.revision=?
           WHERE old.actor=? AND old.revision=? AND old.mode='at'
             AND current.mode='at' AND current.due=old.due""",
        (turn["revision"], turn["actor"], fresh.base),
    ).fetchone()
    return prior[0] if prior else None


def _settled(db, old):
    # A paid continuation can stop before issuing its next frame. Require
    # every issued request to be accounted for, including that final query.
    return db.execute(
        """SELECT count(*) AS n, sum(CASE WHEN r.state='unknown' OR
                  r.response_hash IS NULL OR f.state!='settled' OR f.actor<>?
                  OR f.op IS NULL THEN 1 ELSE 0 END) AS bad
           FROM model_request r JOIN session_turn s ON s.turn=r.turn
           LEFT JOIN fee_ops f ON f.op=r.fee_op WHERE r.turn=?""",
        (old["actor"], old["op"]),
    ).fetchone()


def _after_settlement(host, row, old, now):
    """Optional one-time fresh decision, never a replay of an uncertain request.

    Only an unchanged, still eligible opportunity can sponsor this. A grant
    toggle, recheck, later failure on this chain or different trigger cannot.
    assess() has already established terminal receipts for the whole turn.
    """
    if old["reason"] in INDEPENDENT_ONLY:
        return False
    revisit = old["reason"] == "material_advanced"
    if revisit:
        if row["actor"] not in host._revisit_for:
            return False
    elif (row["actor"] not in host._settled_resume_for or
          not old["reason"].startswith("late_after_")):
        return False
    if row["revision"] != old["revision"] or not conditions.current(host.db, old):
        return False
    # Grants may have changed *before* the first dispatch. Exclude only a
    # protected recheck or a previous reentry on this schedule.
    origin = host.db.execute(
        "SELECT origin FROM host_change WHERE actor=? AND revision<=? "
        "AND origin!='grant changed' ORDER BY revision DESC LIMIT 1",
        (row["actor"], old["revision"]),
    ).fetchone()[0]
    if origin.startswith((ORIGIN, inbox.RECOVERY)):
        return False
    if host._cause(row, now) != (old["cause"], old["delivery"]):
        return False
    if revisit:
        # Do not infer a change from an old generic denial. Recheck the
        # complete evidence set at dispatch, inside the admission transaction.
        from .session import material_advanced
        return material_advanced(host, old)
    return True


def assess(host, row, old, now):
    db, actor = host.db, row["actor"]
    if (
        not old
        or old["phase"] != "invalid"
        or row["mode"] == "pause"
        or old["reason"] not in REASONS
        or old["actor"] != actor
        or (old["reason"] == inbox.STALE and not inbox.recovering(db, old))
    ):
        return None
    base = _base(db, row)
    sent = old["sent"]
    if sent is None:
        # This first frame was rejected locally. There is no earlier send.
        if (
            old["reason"] != "input_limit"
            or now < old["prepared"]
            or host.ledger._op(old["op"])["state"] != "released"
            or db.execute("SELECT 1 FROM model_request WHERE turn=?", (old["op"],)).fetchone()
        ):
            return None
        cause, delivery = host._cause(row, now)
        return Plan(base, cause, delivery, None, "input_limit")
    check = _settled(db, old)
    if not check["n"] or check["bad"]:
        return None
    due = row["due"]
    rest = agenda.sleep_until(db, actor)
    # A previous, unacknowledged item may still be at the head of the agenda.
    # Seek past that dispatch, not just the first entry in the agenda.
    future = db.execute(
        f"SELECT min(at) FROM agenda_item WHERE actor=? AND {agenda.DUE} AND at>?",
        (actor, sent),
    ).fetchone()[0]
    times = [t for t in (due, rest, future) if t is not None and t > sent]
    next_at = min(times, default=None)
    if rest is not None and rest > sent:
        next_at = rest
    blocked = Plan(base, None, None, next_at, old["reason"])
    if now < sent or not row["granted"] or (rest is not None and now < rest):
        return blocked
    trigger = delivery = None
    if due is not None and sent < due <= now:
        trigger = "clock"
    elif rest is not None and sent < rest <= now:
        trigger = "rest"
    elif future is not None and future <= now:
        trigger = "agenda"
    else:
        # One-shot conditions are addressed by item and version. An already
        # presented match alone must not spin, even if another match vanished.
        hits = conditions.scan(db, actor, now)
        if hits:
            seen = set(
                tuple(r)
                for r in db.execute(
                    """SELECT h.key,h.version FROM condition_hit h JOIN host_turn t USING(op)
                   WHERE t.actor=? AND t.revision>=? AND t.phase='invalid'""",
                    (actor, base),
                )
            )
            if any((key, version) not in seen for key, version, _ in hits):
                trigger = "agenda"
    older = """SELECT delivery FROM host_turn WHERE actor=? AND revision>=?
               AND phase='invalid' AND sent IS NOT NULL AND delivery IS NOT NULL"""
    if not trigger:
        item = db.execute(
            f"""SELECT id FROM evt_pending WHERE reader=? AND may_interrupt
                AND id NOT IN ({older}) ORDER BY seq LIMIT 1""",
            (actor, actor, base),
        ).fetchone()
        if not item:
            if _after_settlement(host, row, old, now):
                tools = db.execute("SELECT tools FROM session_turn WHERE turn=?",
                                   (old["op"],)).fetchone()[0]
                return Plan(base, old["cause"], old["delivery"], next_at,
                            old["reason"], reconciled=True, prior_tool_calls=tools)
            return blocked
        trigger, delivery = "event", item["id"]
    count = db.execute(
        f"SELECT count(*) FROM evt_pending WHERE reader=? AND may_interrupt AND id IN ({older})",
        (actor, actor, base),
    ).fetchone()[0]
    return Plan(base, trigger, delivery, next_at, old["reason"], count)


def finish_previous_notices(db, turn):
    """Only in the savepoint of a successful later choice. End duplicate
    wakeups, retaining messages and all independent subscription permissions.
    """
    row = db.execute(
        """SELECT origin FROM host_change WHERE actor=? AND revision<=?
                      AND origin!='grant changed' ORDER BY revision DESC LIMIT 1""",
        (turn["actor"], turn["revision"]),
    ).fetchone()
    if row["origin"].startswith(inbox.RECOVERY):
        # A clean inbox opportunity may complete an intervening reentry.
        # Retire notices from the original chain, never newer deliveries.
        row = db.execute(
            """SELECT c.origin FROM host_turn t JOIN host_change c
                          ON c.actor=t.actor AND c.revision=t.revision
                          WHERE t.actor=? AND t.op=?""",
            (turn["actor"], row["origin"][len(inbox.RECOVERY) :]),
        ).fetchone()
    if row and row["origin"].startswith(ORIGIN):
        base = int(row["origin"][len(ORIGIN) :])
        db.execute(
            """UPDATE evt_queue SET permit=NULL WHERE reader=? AND id IN
               (SELECT delivery FROM host_turn WHERE actor=? AND revision>=?
                 AND revision<? AND phase='invalid' AND sent IS NOT NULL AND delivery IS NOT NULL)""",
            (turn["actor"], turn["actor"], base, turn["revision"]),
        )


class _NotIssued(Exception):
    pass


def start(host, actor, now, limits):
    """Change revision, reserve, bind live evidence and issue exactly once.
    A packet that cannot fit rolls the entire admission back, including the
    new revision. No active or uncertain call can enter this path.
    """
    db = host.db
    try:
        with write(db):
            row = host._actor(actor)
            if not row["granted"] or not host._service():
                return None
            old = host._pending(row)
            plan = assess(host, row, old, now)
            if not plan or not plan.cause:
                return None
            op = uuid4().hex
            if not host.ledger.reserve(op, actor, 1):
                return None
            mode, due = row["mode"], row["due"]
            if old["sent"] is not None:
                # Resume can preserve a future clock, not an exhausted one.
                if mode == "first" or (mode == "at" and due <= old["sent"]):
                    mode, due = "wait", None
                until = agenda.sleep_until(db, actor)
                if until is not None and until <= old["sent"]:
                    agenda.set_rest(db, actor)
            origin = ORIGIN + str(plan.base)
            # An unsent clean recheck must retain the exact restricted channel.
            clean = old["sent"] is None and inbox.recheck_source(db, old)
            if clean:
                origin = inbox.RECOVERY + clean["op"]
            rev = host._advance(row, origin, mode, due)
            if mode=='at' and due is not None and not clean:
                db.execute("""insert or ignore into scoped04(actor,rev,origin,purpose)
                    select p.actor,?,?,p.purpose from scoped04 p join host_change c
                    on p.actor=c.actor and p.rev=c.revision and p.origin=c.origin
                    where p.actor=? and p.rev=? and c.mode='at' and c.due=?""",
                    (rev,origin,actor,plan.base,due))
            db.execute(
                """INSERT INTO host_turn(op,actor,revision,cause,delivery,ceiling,phase,prepared)
                          VALUES(?,?,?,?,?,1,'reserved',?)""",
                (op, actor, rev, plan.cause, plan.delivery, now),
            )
            packet = host._issue_reserved(
                op, now, max_steps=limits.steps, limits=limits, fresh=None if clean else plan
            )
            if not packet:
                raise _NotIssued()
            return packet
    except _NotIssued:
        return None
