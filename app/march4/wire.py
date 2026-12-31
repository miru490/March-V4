"""Versioned byte boundary for the second-stage offline experiment."""

from dataclasses import dataclass
import json
import math

from . import agenda, directory, inbox, instruments, rules, segments, work
from .choices import action_fields
from . import query_help, controls
from .store import canonical
from .transport import MAX_FRAME

import personal
PROTOCOL = "march/2"
CONTEXT = (
    "self",
    "capabilities",
    "grants",
    "budget",
    "status",
    "history",
    "process",
    "discover",
    "inbox",
    "results",
)
QUERIES = (*CONTEXT, "context", "agenda", "catalog", "segment", "repair", "rule", "rule_source", "work", *controls.QUERIES, *personal.NAMES)


@dataclass(frozen=True)
class Limits:
    steps: int = 8
    units: int = 8
    tools: int = 3
    input_bytes: int = 16384
    output_bytes: int = 8192
    request_ms: int = 5000
    turn_ms: int = 30000

    def __post_init__(self):
        for value, lower, upper in (
            (self.steps, 1, 256),
            (self.units, 1, 256),
            (self.tools, 0, 256),
            (self.input_bytes, 1, MAX_FRAME),
            (self.output_bytes, 1, MAX_FRAME),
            (self.request_ms, 1, 86400000),
            (self.turn_ms, 1, 86400000),
        ):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError("invalid interaction limit")


def encode(view):
    return canonical({"protocol": PROTOCOL, "view": view}).encode("utf-8")


def _pairs(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key")
    return obj


def _check(value, depth=0):
    if depth > 16:
        raise ValueError("too deep")
    if type(value) in (list, dict):
        for item in value.values() if type(value) is dict else value:
            _check(item, depth + 1)
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("non-finite")
    elif type(value) is int and not -(2**63) <= value < 2**63:
        raise ValueError("number out of range")


class InvalidQuery(ValueError):
    """Only the host may turn this strict rejection into a diagnostic."""
    def __init__(self, name, fields):
        super().__init__("invalid output")
        self.name, self.fields = name, fields


def _query(query):
    name = query["lookup"]
    if name not in QUERIES:
        raise ValueError("unknown lookup")
    if name in personal.NAMES:return personal.validate(query)
    if name in controls.QUERIES:
        return controls.query(query)
    if name == "work":
        if set(query) == {"lookup"}:
            return
        if set(query) != {"lookup","name"}:
            raise ValueError("invalid work query")
        rules._label(query["name"])
        return
    if name in directory.LOOKUPS:
        return directory.validate_query(query)
    if name == "agenda":
        return agenda.validate_query(query)
    if name == "inbox":
        return inbox.selector(query)
    if name in ("segment", "catalog"):
        return segments.validate(query)
    if name == "context":
        if set(query) != {"lookup","include"} or not query_help.valid_include(query.get("include"), CONTEXT):
            raise ValueError("invalid context selection")
    elif name == "history":
        limit = query.get("limit", query_help.HISTORY_DEFAULT)
        if set(query) - {"lookup", "limit"} or type(limit) is not int or not 1 <= limit <= query_help.HISTORY_MAX:
            raise ValueError("invalid history range")
    elif name == "capabilities" and "query" in query:
        if set(query) != {"lookup","query"} or query["query"] not in QUERIES:
            raise ValueError("invalid syntax request")
    elif name == "capabilities" and "after_program" in query:
        if set(query) != {"lookup", "after_program"}:
            raise ValueError("invalid program cursor")
        rules._label(query["after_program"])
    elif name == "rule_source":
        if (set(query) != {"lookup", "name", "version"} or type(query["version"]) is not int
                or not 1 <= query["version"] < 2**63):
            raise ValueError("invalid rule source")
        rules._label(query["name"])
    elif set(query) != {"lookup"}:
        raise ValueError("invalid lookup parameters")


def _action(action):
    if type(action) is not dict or type(action.get("op")) is not str:
        raise ValueError("invalid action")
    if action["op"] in personal.OPS:return personal.action(action)
    if action["op"] in controls.FIELDS:
        return controls.validate(action)
    if action["op"] in work.FIELDS:
        return work.validate(action)
    if action["op"] in directory.FIELDS:
        return directory.validate_action(action)
    if action["op"] in agenda.FIELDS:
        return agenda.validate_action(action)
    fields = action_fields(action)
    if fields is None:
        fields = inbox.FIELDS.get(action["op"])
    if fields is None or set(action) != fields | {"op"}:
        raise ValueError("invalid action fields")
    for key in fields:
        value = action[key]
        if key == "delivery":
            valid = inbox.address(value)
        elif key == "version":
            valid = type(value) is int and value > 0
        elif key in ("enabled", "interrupt", "share_emission"):
            valid = type(value) is bool
        elif key == "audience":
            valid = type(value) is list and all(type(v) is str and v.strip() for v in value)
        elif key == "spec":
            rules._spec(value)
            continue
        elif key == "payload":
            valid = type(value) is dict
        elif key == "name":
            rules._label(value)
            continue
        else:
            valid = type(value) is str and (key == "body" or value.strip())
        if not valid:
            raise ValueError("invalid action parameter")


def syntax_error(payload, max_bytes):
    """Classify a complete but malformed object. Never recover a prefix as a command."""
    if type(payload) is not bytes or not 0 < len(payload) <= max_bytes:
        return False
    try:
        raw = payload.decode("utf-8")
        if not raw.lstrip(" \t\r\n").startswith("{"):
            return False
        json.loads(raw, object_pairs_hook=_pairs)
    except json.JSONDecodeError as err:
        # Avoid treating concatenated commands as a single candidate for correction.
        return err.msg != "Extra data" or not any(x in raw[err.pos:] for x in "{[")
    except (ValueError, RecursionError, OverflowError):
        pass
    return False


def decode(payload, max_bytes):
    """Reject non-JSON, ambiguous or mixed requests before any capability is used."""
    if type(payload) is not bytes or len(payload) > max_bytes:
        raise ValueError("invalid frame")
    try:
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=_pairs)
        if type(data) is not dict:
            raise ValueError("not an object")
        _check(data)
        canonical(data).encode("utf-8")  # reject escaped unpaired surrogates, including in keys
        if "lookup" in data:
            try:
                _query(data)
            except ValueError:
                if data["lookup"] in personal.NAMES:raise
                if data["lookup"] in QUERIES:
                    fields = query_help.issues(data, CONTEXT)
                    if fields:
                        raise InvalidQuery(data["lookup"], fields) from None
                raise
        elif "tool" in data:
            instruments.validate(data)
        else:
            plan = data.copy()
            actions = plan.pop("actions", [])
            if set(plan) - {"mode", "at", "my_space"} or plan.get("mode") not in (
                "wait",
                "pause",
                "resume",
                "sleep",
                "at",
            ):
                raise ValueError("unsupported decision")
            if ("at" in plan) != (plan["mode"] in ("at", "sleep")) or (
                "at" in plan
                and (type(plan["at"]) is not int or not 0 <= plan["at"] <= 253402300799)
            ):
                raise ValueError("invalid schedule")
            if (
                type(plan.get("my_space", {})) is not dict
                or len(canonical(plan.get("my_space", {})).encode()) > 8192
            ):
                raise ValueError("invalid personal space")
            if (
                type(actions) is not list
                or len(actions) > 8
                or len(canonical(actions).encode()) > 16384
            ):
                raise ValueError("invalid batch")
            for action in actions:
                _action(action)
        return data
    except InvalidQuery:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError, KeyError):
        raise ValueError("invalid output") from None
