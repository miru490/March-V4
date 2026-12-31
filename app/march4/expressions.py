"""Bounded data expressions over one flat record. No callbacks or dynamic code."""
from .store import canonical

COMPARISONS = ("eq", "ne", "gt", "ge", "lt", "le")


def describe():
    return {
        "spec": {"expr": "node", "emit": "short nonempty label"},
        "node": "one of {all:[nodes]}, {any:[nodes]}, {not:node}, {field,op,value} or {field,op,other}",
        "operands": "value is a literal, other is another field from this same record",
        "op": "eq/ne compare same types (text, bool, integer); gt/ge/lt/le compare integers only",
        "unknown": "missing, null, empty or incompatible is not true, even under not",
        "bounds": "31 nodes, depth 6, groups 1..8, 32 fields, spec 4096 UTF-8 bytes",
        "trial": "tool trial with spec and payload, then action rule with name and spec installs new active version",
        "source": "lookup rule_source with name and version returns private spec",
        "bind": "agenda when atom {kind:predicate,source,topic,version,program,rule_version}; subscribe first or in same decision",
    }


def inspect(spec):
    """Validate before serialization. Reject cycles by depth, breadth or size."""
    from .rules import _label, _scalar
    if type(spec) is not dict or set(spec) != {"expr", "emit"}:
        raise ValueError("expected expr and emit")
    _label(spec["emit"])
    fields = set()
    count = 0

    def visit(node, depth):
        nonlocal count
        count += 1
        if count > 31 or depth > 6 or type(node) is not dict:
            raise ValueError("invalid expression size or shape")
        keys = set(node)
        if keys == {"not"}:
            visit(node["not"], depth + 1)
        elif keys in ({"all"}, {"any"}):
            group = next(iter(node.values()))
            if type(group) is not list or not 1 <= len(group) <= 8:
                raise ValueError("invalid group")
            for item in group:
                visit(item, depth + 1)
        elif keys in ({"field","op","value"}, {"field","op","other"}):
            fields.add(_label(node["field"]))
            if node["op"] not in COMPARISONS:
                raise ValueError("unknown comparison")
            if "other" in node:
                fields.add(_label(node["other"]))
            else:
                v = node["value"]
                if not _scalar(v) or v == "":
                    raise ValueError("invalid literal")
                if node["op"] not in ("eq", "ne") and type(v) is not int:
                    raise ValueError("ordering requires integers")
        else:
            raise ValueError("invalid expression node")

    visit(spec["expr"], 1)
    if len(fields) > 32 or len(canonical(spec).encode()) > 4096:
        raise ValueError("expression too large")
    return sorted(fields)


def _compare(node, data):
    names = [node["field"]]
    if "other" in node:
        names.append(node["other"])
    missing = set(names).difference(data)
    if missing:
        return None, missing
    a = data[node["field"]]
    b = data[node["other"]] if "other" in node else node["value"]
    if a in (None, "") or b in (None, "") or type(a) is not type(b):
        return None, set()
    op = node["op"]
    if op == "eq":
        return a == b, set()
    if op == "ne":
        return a != b, set()
    if type(a) is not int:
        return None, set()
    return {"gt": a > b, "ge": a >= b, "lt": a < b, "le": a <= b}[op], set()


def _visit(node, data):
    if "field" in node:
        return _compare(node, data)
    if "not" in node:
        truth, missing = _visit(node["not"], data)
        return (None if truth is None else not truth), missing
    # A decisive child resolves the group even when earlier siblings were unknown.
    mode = next(iter(node))
    decisive = mode == "any"
    unknown, missing = False, set()
    for child in node[mode]:
        truth, absent = _visit(child, data)
        if truth is decisive:
            return decisive, set()
        if truth is None:
            unknown = True
            missing.update(absent)
    return (None if unknown else not decisive), missing


def evaluate(spec, data):
    from .rules import _result
    truth, missing = _visit(spec["expr"], data)
    if truth is None:
        return _result("INPUT_MISSING", missing=sorted(missing)) if missing else _result("INCONCLUSIVE")
    return _result("MATCH", emitted=[spec["emit"]]) if truth else _result("NO_MATCH")
