"""Public read syntax. This module never reads user state, grants or failed values."""
from . import agenda, inbox, segments

HISTORY_DEFAULT = 5
HISTORY_MAX = 20
# Only data selectors and common read-only spelling errors. Fail closed on mixed frames.
READ_FIELDS = frozenset("""
lookup include keys limit after offset cursor directory part progress arrival delivery
scope recent key version name view query after_program after_digest page size fields
""".split())


def _pure(data):
    # No nested objects or command-shaped arguments may enter this path.
    return set(data) <= READ_FIELDS and all(
        type(x) is not dict and (type(x) is not list or all(type(v) is str for v in x))
        for x in data.values()
    )


def syntax(name, context_keys):
    """One public description at a time. Never include program names or private values."""
    if name == "history":
        return {"lookup": name, "limit": [1, HISTORY_MAX], "default": HISTORY_DEFAULT,
                "type": "optional integer", "only": ["lookup", "limit"], "order": "newest first"}
    if name == "context":
        return {"lookup": name, "include": "required nonempty array, distinct values from allowed",
                "allowed": list(context_keys), "only": ["lookup", "include"]}
    if name == "catalog":
        return {"lookup": name, "scope": ["visible", "indexed"], "default_scope": "visible",
                "limit": [1, segments.MAX_ITEMS], "default": 8, "after": "previous next key, omit if absent"}
    if name == "segment":
        return {"lookup": name, "key": "required catalog key", "limit": [1, segments.MAX_CHARS],
                "default": 512, "version": "positive integer or omit for latest authorized version",
                "cursor": "copy non-null next with unchanged key and version choice, no offset"}
    if name == "agenda":
        return {"lookup": name, "one_of": [
            {"key": "required item key", "recent": "optional integer 1..12"},
            {"scope": list(agenda.SCOPES), "default_scope": "open", "limit": [1, 32],
             "default": 16, "after": "copy next if present"}]}
    if name == "inbox":
        return {"lookup": name, "one_of": ["no parameters",
                {"directory": [1, inbox.PAGE_LIMIT], "cursor": "optional, copy last row.next"},
                {"delivery": "required id", "optional_one_of": ["part (integer >=0)", "arrival=true", "progress=true"]}]}
    if name in ("discover", "grants"):
        result = {"lookup": name, "limit": [1, 32], "default": 32, "page": "use returned continuation query unchanged"}
        if name == "grants":
            result.update(scope=["topics","materials"], page="use next_topics or next_materials unchanged")
        return result
    if name == "rule":
        return {"lookup": name, "key": "required rule name", "limit": [1, 64], "default": 64,
                "after": "optional positive version number"}
    if name == "rule_source":
        return {"lookup": name, "name": "required rule name", "version": "required positive integer"}
    if name in ("methods","people","sharing","address","prior_exchange"):
        from .controls import help_for
        return help_for(name)
    if name == "work":
        return {"lookup": name, "name": "optional rule name, omit for general help"}
    if name == "repair":
        return {"lookup": name, "view": "omit or space"}
    if name == "capabilities":
        return {"lookup": name, "optional_one_of": ["after_program from next", "query for one visible lookup's syntax"]}
    return {"lookup": name, "only": ["lookup"]}


def issues(q, context_keys):
    """Called after strict validation has rejected a known lookup. Return only fixed labels."""
    if not _pure(q):
        return None
    name = q["lookup"]
    given = set(q) - {"lookup"}
    expected = {
        "context": {"include"}, "history": {"limit"}, "catalog": {"after","limit","scope"},
        "segment": {"key","cursor","limit","version"}, "repair": {"view"},
        "capabilities": {"query","after_program"}, "rule_source": {"name","version"},
        "work": {"name"}, "agenda": {"key","recent"} if "key" in q else {"limit","after","scope"},
        "inbox": {"delivery","part","progress","arrival"} if "delivery" in q else {"directory","cursor"},
        "discover": {"after","after_digest","limit"}, "grants": {"after","after_digest","limit","scope"},
        "rule": {"key","after","limit"},
    }.get(name,set())
    missing = {"context":{"include"}, "segment":{"key"}, "rule_source":{"name","version"},
               "rule":{"key"}}.get(name,set()) - given
    bad = (given - expected) | missing
    if "limit" in expected and "limit" in q:
        maximum = {"history":HISTORY_MAX, "catalog":segments.MAX_ITEMS, "segment":segments.MAX_CHARS,
                   "rule":64}.get(name,32)
        if type(q["limit"]) is not int or not 1 <= q["limit"] <= maximum:
            bad.add("limit")
    if name == "context" and not valid_include(q.get("include"),context_keys):
        bad.add("include")
    if name=="catalog" and q.get("scope","visible") not in ("visible","indexed"):
        bad.add("scope")
    if name=="agenda" and q.get("scope","open") not in agenda.SCOPES:
        bad.add("scope")
    if name=="agenda" and "recent" in q and (type(q["recent"]) is not int or not 1 <= q["recent"] <= 12):
        bad.add("recent")
    if name=="segment" and "cursor" in q and (type(q["cursor"]) is not str or len(q["cursor"]) != 144):
        bad.add("cursor")
    if name in ("segment","rule_source") and "version" in q and (type(q["version"]) is not int or q["version"] < 1):
        bad.add("version")
    if name=="inbox" and "delivery" in q and not inbox.address(q["delivery"]):
        bad.add("delivery")
    if name=="inbox" and "directory" in q:
        if type(q["directory"]) is not int or not 1 <= q["directory"] <= inbox.PAGE_LIMIT:
            bad.add("directory")
    # For cross-field conflicts flag the combination, never infer values or execute a repair.
    return sorted(bad) if bad else ["combination"]


def valid_include(keys, context_keys):
    return (type(keys) is list and 1 <= len(keys) <= len(context_keys)
            and all(k in context_keys for k in keys) and len(set(keys)) == len(keys))
