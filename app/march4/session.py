"""Durable march/2 dispatch and receipt boundaries for the offline host.

The host owns opportunity identity and revisions. A model only sees wire bytes.
No model code runs during a write. Finite rule evaluation and its next request
share a commit, so recovery can never repeat a charged tool run.
"""

from __future__ import annotations

from dataclasses import asdict
import hashlib
from . import controls
import json
import time
from uuid import uuid4

from . import activity, agenda, archive, context, inbox, instruments, interaction, observations, provenance, segments, wire, work
from .store import Conflict, Denied, Unavailable, canonical, digest, write
from .transport import InProcess, TransportError, exchange
from .wire import Limits
from . import query_help, basis, timing


def install(db):
    basis.install(db)
    timing.install(db)
    provenance.install(db)
    work.install(db)
    observations.install(db)
    inbox.install(db)
    agenda.install(db)
    db.execute("""CREATE TABLE IF NOT EXISTS session_turn (
        turn TEXT PRIMARY KEY NOT NULL REFERENCES host_turn(op),
        limits TEXT NOT NULL, started INTEGER NOT NULL, deadline INTEGER NOT NULL,
        tools INTEGER NOT NULL DEFAULT 0, actions TEXT, restricted INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS session_call (
        request_id TEXT PRIMARY KEY NOT NULL REFERENCES model_request(request_id),
        expires INTEGER NOT NULL, input_bytes INTEGER NOT NULL, output_bytes INTEGER,
        fault TEXT, pin TEXT, observed TEXT
    )""")


def _ms():
    return time.time_ns() // 1_000_000


def settings(db, turn):
    return db.execute("SELECT * FROM session_turn WHERE turn=?", (turn,)).fetchone()


def _limits(config):
    return Limits(**json.loads(config["limits"]))


def _call(db, key):
    call = db.execute("SELECT * FROM session_call WHERE request_id=?", (key,)).fetchone()
    if not call:
        raise Unavailable("not a march/2 request")
    return call


def _issue(host, turn, step, config, fee, view, payload):
    limits = _limits(config)
    packet = interaction.issue(
        host.db,
        turn["op"],
        turn["actor"],
        step,
        limits.steps,
        fee,
        {"protocol": wire.PROTOCOL, "view": view},
    )
    expires = min(config["deadline"], _ms() + limits.request_ms)
    host.db.execute(
        "INSERT INTO session_call(request_id,expires,input_bytes) VALUES(?,?,?)",
        (packet["request_id"], expires, len(payload)),
    )
    import capsule
    capsule.issued(host.db,turn,packet["request_id"],view)
    import authority
    authority.capture(host,turn,packet["request_id"],step,payload)
    import r1
    r1.admit(host,packet["request_id"])
    timing.issued(host.db, packet["request_id"], view)
    packet.pop("view")
    packet["payload"] = payload
    return packet


def begin(host, turn, limits, view, payload):
    now = _ms()
    # Even a negative result reveals availability. Keep the original privacy
    # and provenance policy for every turn that includes a live preview.
    private = any(k in view for k in ("event","agenda","reentry","source_preview","basis_changes","wait_preview","pace","inbox_preview","prior_notice")) or (
        "recovery" not in view and provenance.marked(host.db, turn["actor"], "projection")
    ) or (
        # Hiding a previously private space does not authorize public output.
        ("recovery" in view or provenance.marked(host.db, turn["actor"], "space"))
    )
    if view.get('space_view','empty')!='empty':private=True
    host.db.execute(
        "INSERT INTO session_turn(turn,limits,started,deadline,restricted) VALUES(?,?,?,?,?)",
        (turn["op"], canonical(asdict(limits)), now, now + limits.turn_ms, private),
    )
    activity.begin(host.db, turn)
    return _issue(host, turn, 1, settings(host.db, turn["op"]), turn["op"], view, payload)


def _pin(db, actor, query):
    if "tool" in query:
        if query["tool"]=="predict":
            import tinygraph
            return tinygraph.pin(db,actor,query)
        if query["tool"]=="consult_deepseek":return None
        return instruments.pin(db, actor, query)
    if query["lookup"] == "rule_source":
        return instruments.definition_pin(db, actor, query)
    if query["lookup"] == "segment":
        return segments.pin(db, actor, query)
    return None


def _advanced_head(db, actor, query, ref):
    """Only a verified moving head advancing under the same uninterrupted grant."""
    if ("version" in query or not isinstance(ref, dict) or ref.get("latest") is not True
            or ref.get("key") != query["key"]
            or not segments.valid(db, actor, dict(ref, latest=False))):
        return False
    head = segments.pin(db, actor, {"lookup": "segment", "key": query["key"]})
    return bool(head and head["version"] > ref["version"]
                and head["generation"] == ref["generation"]
                and head["grant_epoch"] == ref["grant_epoch"]
                and segments.valid(db, actor, head))


def material_advanced(host, turn):
    """Eligibility evidence only. Never authorizes any part of an old decision."""
    config = settings(host.db, turn["op"])
    if not config or config["tools"] or inbox.recovering(host.db, turn):
        return False
    advanced = set()
    return _still_valid(host, turn, advanced=advanced) and bool(advanced)


def _still_valid(host, turn, *, reads_only=False, advanced=None):
    """Recheck the latest accepted read of each source, even across intervening lookups."""
    db, actor = host.db, turn["actor"]
    seen = set()
    for row in db.execute(
        """
        SELECT r.query,c.pin,c.observed FROM model_request r
        JOIN session_call c USING(request_id)
        WHERE r.turn=? AND c.observed IS NOT NULL ORDER BY r.step DESC
    """,
        (turn["op"],),
    ):
        query = json.loads(row["query"])
        if row["observed"] == "read" and query.get("lookup") == "rule_source":
            saved = json.loads(row["pin"]) if row["pin"] else None
            if not saved or instruments.definition_pin(db, actor, query) != saved:
                return False
            continue
        if row["observed"] == "read" and row["pin"]:
            refs = json.loads(row["pin"])
            if refs and not observations.valid(db, actor, refs):
                return False
            if refs and not observations.emissions_valid(db, actor, refs.get("emissions", ()), seen):
                return False
        if row["observed"] not in ("OK", "MATCH", "NO_MATCH", "INPUT_MISSING", "INCONCLUSIVE"):
            continue
        ref = json.loads(row["pin"]) if row["pin"] else None
        if query.get("lookup") == "segment":
            # Historical versions and the moving head are separate selectors.
            # Re-reading one cannot clear stale evidence from another.
            tag = ("material", query["key"], query.get("version"))
            if tag not in seen and not segments.valid(db, actor, ref):
                # Only the eligibility pass may classify an advance. Continue
                # checking every other basis so mixed failures stay blocked.
                if advanced is None or not _advanced_head(db, actor, query, ref):
                    return False
                advanced.add(tag)
            seen.add(tag)
        elif query.get("tool") == "compare":
            # Comparisons have multiple ordered methods and inputs. A later
            # comparison never supersedes a prior observation of other rows.
            if query["tool"]=="consult_deepseek":continue
            if not instruments.valid(db, actor, query, ref):
                return False
        elif not reads_only and query.get("tool") == "run":
            tag = ("program", query["name"])
            if tag not in seen and not instruments.valid(db, actor, query, ref):
                return False
            seen.add(tag)
    return True


def _choose(host, turn, request, config, output, cost):
    limits = _limits(config)
    actor = turn["actor"]
    import capsule,personal
    if "actions" in output:
        refused=personal.restrict_legacy(host.db,turn,config,output)
        if refused:return 'invalid',refused
    if not capsule.permits(host.db,turn,output):return "invalid","scope_mismatch"
    if "lookup" in output or "tool" in output:
        if request["step"] >= limits.steps:
            return "invalid", "step_limit"
        if cost >= limits.units:
            return "invalid", "unit_limit"
        pin = None if "_lookup_error" in output or inbox.recovering(host.db, turn) else _pin(host.db, actor, output)
        host.db.execute(
            "UPDATE session_call SET pin=? WHERE request_id=?",
            (canonical(pin), request["request_id"]),
        )
        return "continue", None
    actions = output.get("actions", [])
    for item in actions:
        if item["op"]=="local_reply" and not capsule.compatible(host.db,turn,item["delivery"]):
            return "invalid","reply_context_blocked"
    # Withdrawing an offer or disabling a capability does not use the old result.
    narrowing = all(
        a["op"] in ("pause_rule", "withdraw", "unwatch", "unsubscribe", "stop_receiving", "revoke")
        or a["op"] in controls.CLOSE
        or (a["op"] == "letter_interrupt" and not a["enabled"])
        for a in actions
    )
    if not narrowing or "my_space" in output or output["mode"] in ("sleep", "at"):
        public = any(action["op"] in ("publish", "emit") or work.public(action) or action["op"] in controls.PUBLIC for action in actions)
        import correspond
        if public and config["restricted"] and not correspond.grant_only(host.db,turn,actions):
            return "invalid", "restricted_or_stale_basis"
        # A bare timer may follow an independent trial even if an earlier run
        # was superseded. It still requires authority for each observed source.
        timer_only = narrowing and "my_space" not in output and output["mode"] == "at"
        if not _still_valid(host, turn, reads_only=timer_only):
            if inbox.lost_delivery(host.db, turn):
                return "invalid", inbox.STALE
            if actor in host._revisit_for and material_advanced(host, turn):
                return "invalid", "material_advanced"
            return "invalid", "restricted_or_stale_basis"
        for action in actions:
            if (
                action["op"] == "note"
                and len(f"{len(actor)}:{actor}:{action['key']}".encode()) > 1024
            ):
                return "invalid", "key_limit"
    try:
        with write(host.db):
            inbox.commit(host, turn, output)
            activity.complete(host.db, turn, output)
            if actor in host._basis_changes_for:
                basis.commit(host.db, turn, actions)
    except (ValueError, TypeError, Denied, Unavailable, Conflict, OverflowError, RecursionError):
        return "invalid", "invalid_choice"
    summary = [
        {"op": a["op"], "key": f"{len(actor)}:{actor}:{a['key']}"}
        if a["op"] == "note"
        else {"op": "rule", "name": a["name"]}
        if a["op"] == "rule"
        else {"op": a["op"]}
        for a in actions
    ]
    provenance.remember(host.db, actor, output, summary, config["restricted"])
    import authority
    authority.inherit(host.db,turn,output,summary)
    host.db.execute(
        "UPDATE session_turn SET actions=? WHERE turn=?", (canonical(summary), turn["op"])
    )
    return "applied", None


_FRAME = {"lookup": "_frame"}  # Internal only, never accepted by wire.decode.


def _correction(host, turn, request, config, payload, cost):
    limits = _limits(config)
    if (turn["actor"] not in host._frame_correction_for or
            request["step"] >= limits.steps or cost >= limits.units or
            inbox.recovering(host.db, turn) or
            not wire.syntax_error(payload, limits.output_bytes)):
        return False
    # A durable marker rather than a process-local retry counter.
    return not host.db.execute(
        "SELECT 1 FROM model_request WHERE turn=? AND query=?",
        (turn["op"], canonical(_FRAME)),
    ).fetchone()


def accept(host, turn, request, payload, actual, evidence, config):
    """Inside Host.finish. Complete frames settle once, even invalid model responses."""
    key = request["request_id"]
    if type(payload) is not bytes or actual != 1 or evidence != "march/2-" + key:
        raise Conflict("expected an identified offline byte receipt")
    import authority
    queue=host.db.execute("select * from calls05 where req=? and provider='GPT'",(key,)).fetchone()
    if not queue or queue['stage'] not in ('answered','settled') or (queue['answer'] is not None and queue['answer'].encode()!=payload):
        raise Conflict("unbound return")
    if queue['stage']=='answered' and (not authority.legal(host,key) or host.db.execute('select stopped or paused from life').fetchone()[0]):
        host.db.execute("update session_call set fault='held' where request_id=?",(key,))
    call = _call(host.db, key)
    # An older decoder may have rejected syntax which is now legal. An exact
    # replay of that settled receipt must never reinterpret it as a new command.
    if request["response_hash"] and request["response_hash"].startswith("invalid-"):
        if request["response_hash"] != "invalid-" + hashlib.sha256(payload).hexdigest():
            raise Conflict("contradictory model response")
        return request["state"]
    try:
        output = wire.decode(payload, _limits(config).output_bytes)
        fingerprint = digest(output)
    except wire.InvalidQuery as exc:
        # Keep only host-generated labels. No raw arguments are stored or silently fixed.
        # Preserve the original invalid fingerprint for idempotent receipt reconciliation.
        fingerprint = "invalid-" + hashlib.sha256(payload).hexdigest()
        output = {"lookup": exc.name, "_lookup_error": exc.fields}
        if inbox.recovering(host.db, turn) and exc.name not in inbox.CLEAN_READS:
            output = None
    except ValueError:
        output = None
        fingerprint = "invalid-" + hashlib.sha256(payload).hexdigest()
    if request["response_hash"] is not None:
        if request["response_hash"] != fingerprint:
            raise Conflict("contradictory model response")
        return request["state"]

    import correspond
    correspond.delivered(host.db,turn,key)
    import papers
    papers.delivered(host.db,turn,key)
    host.ledger.settle(request["fee_op"], actual, evidence)
    timing.received(host, turn, key)
    cost = (turn["cost"] or 0) + actual
    if not host._current(turn):
        phase, reason = "late", "schedule or permission changed"
    elif call["fault"] or not config["started"] <= _ms() < call["expires"]:
        # Resolving an uncertain charge never resurrects the expired choice.
        phase, reason = "invalid", "late_after_" + (call["fault"] or "deadline")
    elif output is None:
        if _correction(host, turn, request, config, payload, cost):
            # Charge the rejected frame exactly once. No user-supplied value survives.
            output, phase, reason = _FRAME, "continue", None
        else:
            phase, reason = "invalid", "invalid_output"
    else:
        # Rechecking long originals and staging actions can outlast the request.
        # Roll the choice back in that case, keeping only the identified charge.
        try:
            with write(host.db):
                phase, reason = _choose(host, turn, request, config, output, cost)
                if not config["started"] <= _ms() < call["expires"]:
                    raise _Stop("late_after_deadline")
        except _Stop as exc:
            phase, reason = "invalid", str(exc)

    continuing = phase == "continue"
    host.db.execute(
        "UPDATE session_call SET output_bytes=? WHERE request_id=?", (len(payload), key)
    )
    interaction.record_response(
        host.db, request, phase, fingerprint, actual, output if continuing else None
    )
    host.db.execute(
        """UPDATE host_turn SET cost=?,phase=?,reason=?,response_hash=?,evidence=?
                       WHERE op=?""",
        (
            cost,
            "unknown" if continuing else phase,
            reason,
            None if continuing else fingerprint,
            None if continuing else evidence,
            turn["op"],
        ),
    )
    if phase == "invalid" and reason == inbox.STALE:
        inbox.offer_recheck(host, turn)
    host.db.execute("insert into applied05 values(?,?,?,?)",(key,phase,reason,__import__('time').time()))
    host.db.execute("update calls05 set stage='settled' where id=?",(queue['id'],))
    authority.audit(host.db,'commit',turn['actor'],queue['id'],dict(provider=queue['provider'],decision=phase,key=key))
    if phase=='applied':
        host.db.execute("update boot05 set decided=coalesce(decided,?) where actor=?",(queue['id'],turn['actor']))
    if phase!='continue':authority.clear_terminal(host.db,turn['op'])
    return phase


def _observe(host, turn, previous, config):
    db, actor = host.db, turn["actor"]
    key = previous["request_id"]
    query = json.loads(previous["query"])
    if query == _FRAME:
        return {"lookup": "_frame", "error": "invalid_json", "executed": False,
                "syntax": "Return one JSON object only, with no surrounding text."}, "invalid_json"
    pin = json.loads(_call(db, key)["pin"])
    limits = _limits(config)
    if inbox.recovering(db, turn) and query.get("lookup") not in inbox.CLEAN_READS:
        if "tool" in query:
            item = {k: query[k] for k in ("tool", "name", "version") if k in query}
            item["result"] = {"status": "DENIED", "missing": [], "emitted": []}
            return item, "DENIED"
        return {"lookup": query["lookup"], "error": "unavailable"}, "unavailable"
    if "_lookup_error" in query:
        name = query["lookup"]
        return {"lookup": name, "error": "invalid_query", "fields": query["_lookup_error"],
                "syntax": query_help.syntax(name, wire.CONTEXT)}, "invalid_query"
    if "tool" in query:
        if query["tool"]=="consult_deepseek":
            import capsule
            result=capsule.observation(host,turn,key)
            if config["tools"]<limits.tools:db.execute("UPDATE session_turn SET tools=tools+1 WHERE turn=?",(turn["op"],))
        elif config["tools"] >= limits.tools:
            result = {"status": "LIMITED", "missing": [], "emitted": []}
        elif query["tool"]=="predict":
            import tinygraph
            result=tinygraph.predict(host,turn,key,query,pin)
            db.execute("UPDATE session_turn SET tools=tools+1 WHERE turn=?",(turn["op"],))
        elif query["tool"] in ("run", "compare") and not _still_valid(host, turn, reads_only=True):
            result = {"status": "STALE", "missing": [], "emitted": []}
        else:
            result = instruments.execute(db, actor, query, pin, key)
            db.execute("UPDATE session_turn SET tools=tools+1 WHERE turn=?", (turn["op"],))
        observation = {k: query[k] for k in ("tool", "name", "version") if k in query}
        observation["result"] = result
        status = result["status"]
    else:
        name = query["lookup"]
        observation = {"lookup": name}
        try:
            if name == "rule_source":
                if not pin or instruments.definition_pin(db, actor, query) != pin:
                    raise Unavailable("stale rule definition")
                result = context.select(host, turn, query, limits, previous["step"] + 1)
            elif name == "segment":
                current = segments.pin(db, actor, query)
                if current and not pin:
                    raise Unavailable("no permission at request")
                if current and current != pin:
                    result = {"status": "STALE"}
                else:
                    result = context.select(host, turn, query, limits, previous["step"] + 1)
            else:
                result = context.select(host, turn, query, limits, previous["step"] + 1)
            observation["result"] = result
            status = result["status"] if name == "segment" else "read"
        except (Unavailable, Denied):
            observation["error"] = "unavailable"
            status = "unavailable"
    return observation, status


class _Stop(Exception):
    pass


def _next(host, turn, previous, config):
    """Rollback local work and the new hold together if a dispatch cannot fit."""
    limits = _limits(config)
    import capsule
    fee = capsule.return_fee(host.db,previous["request_id"]) or uuid4().hex
    if not host._service() or not host.ledger.reserve(fee, turn["actor"], 1):
        return None
    observation, status = _observe(host, turn, previous, config)
    view = {"observation": observation}
    payload = wire.encode(view)
    if status == "invalid_json" and len(payload) > limits.input_bytes:
        observation.pop("syntax")
        payload = wire.encode(view)
    if len(payload) > limits.input_bytes:
        if "tool" in observation or status == "invalid_json":
            raise _Stop("input_limit")
        status = "input_limit"
        view = {"observation": {"lookup": observation["lookup"], "error": status}}
        payload = wire.encode(view)
        if len(payload) > limits.input_bytes:
            raise _Stop("input_limit")
    # Only the observation actually issued to the model can refresh its basis.
    if status == "read" and observation["lookup"] in ("inbox", "results", "context", "discover"):
        refs = observations.references(observation)
        if observation["lookup"] in ("context", "discover"):
            emissions = observations.emission_refs(observation)
            if emissions:
                refs["emissions"] = emissions
        if any(refs.values()):
            host.db.execute(
                "UPDATE session_call SET pin=? WHERE request_id=?",
                (canonical(refs), previous["request_id"]),
            )
    host.db.execute(
        "UPDATE session_call SET observed=? WHERE request_id=?", (status, previous["request_id"])
    )
    provenance.observe(host.db, turn, view["observation"])
    if turn["actor"] in host._timing_for and not inbox.recovering(host.db, turn):
        payload = timing.attach(host, turn, timing.sample(host), view, payload, limits.input_bytes)
        if "pace" in view:
            host.db.execute("UPDATE session_turn SET restricted=1 WHERE turn=?", (turn["op"],))
    if not config["started"] <= _ms() < config["deadline"]:
        raise _Stop("turn_limit")
    host.ledger.dispatch(fee)
    return _issue(host, turn, previous["step"] + 1, config, fee, view, payload)


class Session:
    """Trusted driver. Only exchange() sees the approved byte payload, outside SQLite."""

    def __init__(self, host, limits=Limits()):
        if type(limits) is not Limits:
            raise ValueError("expected Limits")
        self.host, self.limits = host, limits

    def start(self, now, *, actors=None):
        return self.host.next_packet(
            now, actors=actors, max_steps=self.limits.steps, limits=self.limits
        )

    def receive(self, request_id, payload):
        _call(self.host.db, request_id)
        request = interaction._request(self.host.db, request_id)
        return self.host.finish(
            request["turn"],
            payload,
            request_id=request_id,
            actual=1,
            evidence="march/2-" + request_id,
        )

    def advance(self, request_id):
        host = self.host
        if host.db.in_transaction:
            raise Conflict("dispatch requires its own transaction")
        with write(host.db):
            _call(host.db, request_id)
            previous = interaction._request(host.db, request_id)
            turn = host._turn(previous["turn"])
            if (
                turn["phase"] != "unknown"
                or previous["state"] != "continue"
                or interaction.latest(host.db, turn["op"])["request_id"] != request_id
            ):
                return None
            if not host._current(turn):
                host._close_continuation(turn)
                return None
            config = settings(host.db, turn["op"])
            if (previous["query"] == canonical(_FRAME) and
                    turn["actor"] not in host._frame_correction_for):
                host.db.execute("UPDATE host_turn SET phase='invalid',reason='invalid_output' WHERE op=?",
                                (turn["op"],))
                import authority
                authority.clear_terminal(host.db,turn['op'])
                return None
            try:
                with write(host.db):
                    if not config["started"] <= _ms() < config["deadline"]:
                        raise _Stop("turn_limit")
                    return _next(host, turn, previous, config)
            except _Stop as exc:
                host.db.execute(
                    "UPDATE host_turn SET phase='invalid', reason=? WHERE op=?",
                    (str(exc), turn["op"]),
                )
                import authority
                authority.clear_terminal(host.db,turn['op'])
                archive.record(host.db, "bounded_stop", {"op": turn["op"], "reason": str(exc)})
                return None

    def _fault(self, packet, code):
        if code not in ("timeout", "truncated", "oversize", "crash", "terminated", "framing"):
            code = "crash"
        with write(self.host.db):
            request = interaction._request(self.host.db, packet["request_id"])
            if request["state"] == "unknown":
                self.host.db.execute(
                    "UPDATE session_call SET fault=? WHERE request_id=?",
                    (code, packet["request_id"]),
                )
                self.host.db.execute(
                    "UPDATE host_turn SET reason=? WHERE op=?", (code, packet["turn"])
                )

    def run(self, now, models):
        models = dict(models)
        if not all(callable(getattr(model, "exchange", None)) for model in models.values()):
            raise ValueError("expected a model transport")
        for actor, model in models.items():
            if isinstance(model, InProcess):
                model.bind(actor)
        packet = self.start(now, actors=models.keys())
        if not packet:
            return None
        actor, op = packet["actor"], packet["turn"]
        while packet:
            key = packet["request_id"]
            timeout = (_call(self.host.db, key)["expires"] - _ms()) / 1000
            try:
                if timeout <= 0:
                    raise TransportError("timeout")
                response = exchange(
                    models[actor],
                    packet["payload"],
                    timeout=timeout,
                    max_bytes=self.limits.output_bytes,
                )
                if type(response) is not bytes:
                    raise TransportError("framing")
                if len(response) > self.limits.output_bytes:
                    raise TransportError("oversize")
            except TransportError as exc:
                self._fault(packet, exc.code)
                break
            except Exception:
                self._fault(packet, "crash")
                break
            if self.receive(key, response) != "continue":
                break
            packet = self.advance(key)
        turn = self.host._turn(op)
        phase, reason = turn["phase"], turn["reason"]
        if phase == "unknown" and interaction.latest(self.host.db, op)["state"] == "continue":
            phase, reason = "continue", self.host.status(actor, now)["status"]
        return {"turn": op, "actor": actor, "phase": phase, "reason": reason}
