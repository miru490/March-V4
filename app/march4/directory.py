"""Actor-scoped repair and bounded keyset pages for march/2.

Positions are public sorting keys, never access tokens. Every page is selected
from the live authorized rows, under the dispatch transaction. No page cache.
"""

import json

from . import rules, segments
from .events import Events
from .materials import Materials
from .store import Denied, digest, Unavailable, canonical

FIELDS = {
    "project": {"keys"},
    "rebuild_catalog": set(),
    "unsubscribe": {"source", "topic", "version"},
    "stop_receiving": {"source", "topic", "version"},
}
LOOKUPS = ("repair", "discover", "grants", "rule")


def describe():
    return {
        "space": {"lookup": "repair", "view": "space"},
        "project": "keys=null: full heartbeat; []: none; list: own fields in resulting my_space",
        "rebuild_catalog": "replace own index with currently visible references; no bodies",
        "originals": {"lookup": "catalog", "limit": 16},
        "segment": {"lookup": "segment", "key": "<catalog key>"},
        "segment_fields": f"Optional version (latest authorized), limit 1..{segments.MAX_CHARS} (default 512). For another segment use non-null next as cursor with same key and version selection. offset is output only.",
        "versions": {"lookup": "rule", "key": "<name>", "limit": 64},
        "topics": {"lookup": "discover", "limit": 24},
        "grants": "scope topics or materials, limit 1..32. Follow next_topics or next_materials.",
        "next": "Submit next as a query. For catalog use next as after. Live order; restart to see earlier additions.",
        "subscribe": "discover shows your state. Subscribe also updates interrupt for future deliveries. false still receives. No replay.",
        "stop_receiving": "stop new delivery and interrupts, detach watch, retain old copies for reading until ack or sender withdrawal/version change. subscribe to resume.",
        "unsubscribe": "end active subscription, discard all its copies including retained and detach watch",
        "emit": "post to current subscribers. Host timestamps queue entry. Payload timestamps are sender claims.",
    }


def validate_query(q):
    kind = q["lookup"]
    keys = set(q)
    if kind == "repair":
        if keys - {"lookup", "view"} or q.get("view", "space") != "space":
            raise ValueError("bad repair view")
        return
    fields = {"lookup", "limit", "after"}
    limit = q.get("limit", 1)
    if type(limit) is not int or not 1 <= limit <= (64 if kind == "rule" else 32):
        raise ValueError("invalid page size")
    after = q.get("after")
    if "after_digest" in q:
        token = q["after_digest"]
        if (
            "after" in q
            or not (
                kind == "discover" or (kind == "grants" and q.get("scope") == "topics")
            )
            or type(token) is not str
            or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
        ):
            raise ValueError("bad long position")
        fields.add("after_digest")
    if kind == "rule":
        fields.add("key")
        rules._label(q.get("key"))
        if "after" in q and (type(after) is not int or not 1 <= after < 2**63):
            raise ValueError("bad version position")
    else:
        if kind == "grants":
            fields.add("scope")
            if ("scope" in q or "after" in q) and q.get("scope") not in (
                "topics",
                "materials",
            ):
                raise ValueError("choose one grant list to continue")
        if "after" in q:
            if q.get("scope") == "materials":
                if type(after) is not str or not after.strip():
                    raise ValueError("bad material position")
            elif (
                type(after) is not list
                or len(after) != 2
                or not all(type(s) is str for s in after)
                or not after[1].strip()
                or (
                    not after[0].strip()
                    and (kind != "grants" or after != ["", "letter"])
                )
            ):
                raise ValueError("bad topic position")
    if keys - fields:
        raise ValueError("unexpected field")


def validate_action(a):
    op = a["op"]
    if set(a) != FIELDS[op] | {"op"}:
        raise ValueError("bad maintenance fields")
    if op == "project":
        keys = a["keys"]
        if keys is not None and (
            type(keys) is not list
            or len(keys) > 128
            or not all(type(k) is str for k in keys)
            or len(set(keys)) != len(keys)
        ):
            raise ValueError("expected unique personal field names")
    if op in ("unsubscribe", "stop_receiving"):
        if (
            not all(type(a[k]) is str and a[k].strip() for k in ("source", "topic"))
            or type(a["version"]) is not int
            or not 1 <= a["version"] < 2**63
        ):
            raise ValueError("invalid subscription")


def apply(host, row, actions, new_space):
    """The choice savepoint owns all effects, including the final projection."""
    db, actor = host.db, row["actor"]
    single = set()
    for a in actions:
        op = a["op"]
        validate_action(a)
        if op in ("unsubscribe", "stop_receiving"):
            key = (actor, a["source"], a["topic"], a["version"])
            if not db.execute(
                """SELECT 1 FROM evt_edges WHERE reader=? AND owner=?
                AND topic=? AND version=? AND merge_mode IS NOT NULL""",
                key,
            ).fetchone():
                raise Denied("no matching subscription")
            channel=Events(db, actor)
            if op=="stop_receiving":
                channel.stop_receiving(a["source"], a["topic"], a["version"])
            else:
                channel.unsubscribe(a["source"], a["topic"])
            continue
        if op in single:
            raise ValueError("ambiguous maintenance batch")
        single.add(op)
        if op == "project":
            space = json.loads(row["my_space"] if new_space is None else new_space)
            if a["keys"] is not None and any(k not in space for k in a["keys"]):
                raise Denied("invalid personal selection")
            host.project(actor, a["keys"])
        elif op == "rebuild_catalog":
            Materials(db, actor).rebuild_catalog()


def fits(name, result, cap):
    from .wire import encode

    return len(encode({"observation": {"lookup": name, "result": result}})) <= cap


def repair(host, row, q, cap):
    db, actor = host.db, row["actor"]
    visible = db.execute(
        "SELECT count(*) FROM mat_access WHERE actor=?", (actor,)
    ).fetchone()[0]
    programs = db.execute(
        "SELECT count(*) FROM rule_program WHERE owner=?", (actor,)
    ).fetchone()[0]
    present = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mat_catalog'"
    ).fetchone()
    indexed = (
        db.execute(
            """SELECT count(*) FROM mat_catalog JOIN mat_access USING(actor,key)
             WHERE actor=?""",
            (actor,),
        ).fetchone()[0]
        if present
        else 0
    )
    if "view" not in q and present and visible <= 64 and programs <= 64:
        result = host.repair_view(actor)
        if fits("repair", result, cap):
            return result
    info = {
        "mode": row["mode"],
        "revision": row["revision"],
        "my_space": json.loads(row["my_space"]),
        "projection_fault": bool(row["projection_fault"]),
        "visible_count": visible,
        "indexed_count": indexed,
        "program_count": programs,
        "catalog_present": bool(present),
        "originals_page": {"lookup": "catalog", "limit": 16},
        "indexed_page": {"lookup": "catalog", "scope": "indexed", "limit": 16},
        "programs_page": {"lookup": "capabilities"},
        "full_heartbeat": {"op": "project", "keys": None},
        "restore_index": {"op": "rebuild_catalog"},
    }
    try:
        info["projection"] = (
            json.loads(row["projection"]) if row["projection"] is not None else None
        )
    except (ValueError, TypeError, RecursionError):
        info["projection_fault"] = True
        info["projection"] = []
    if not fits("repair", info, cap):
        info.pop("projection")
        info["projection_omitted"] = True
    return info


def rule_page(db, actor, q, cap):
    name, limit = q["key"], q.get("limit", 64)
    result = rules.Rules(db, actor).inspect(
        name, after=q.get("after", 0), limit=limit + 1
    )
    result.pop("last_failure", None)
    rows = result["versions"]
    if len(q) == 2 and len(rows) <= limit and fits("rule", result, cap):
        return result
    for n in range(min(len(rows), limit), 0, -1):
        result["versions"] = rows[:n]
        result["next"] = (
            dict(q, limit=limit, after=rows[n - 1]["version"])
            if n < len(rows)
            else None
        )
        if fits("rule", result, cap):
            return result
    if not rows:
        result["next"] = None
    return result


def _edges(db, actor, after, limit, offers):
    extra = ", t.description, t.latest, x.emitted" if offers else ""
    join = ("JOIN evt_topics t USING(owner,topic,version) "
            "LEFT JOIN evt_emission x USING(owner,topic,version)") if offers else ""
    where = "AND t.description IS NOT NULL" if offers else ""
    rows = db.execute(
        f"""SELECT owner,topic,version,merge_mode IS NOT NULL AS subscribed,
                 permit IS NOT NULL AS interrupt, program AS watch {extra}
          FROM evt_edges e {join} LEFT JOIN watch_route USING(reader,owner,topic,version)
          WHERE reader=? AND (owner,topic)>(?,?) {where}
          ORDER BY owner,topic LIMIT ?""",
        (actor, *after, limit + 1),
    )
    if offers:
        items = []
        for r in rows:
            item = dict(r, latest=bool(r["latest"]), subscribed=bool(r["subscribed"]),
                        interrupt_on_new_delivery=bool(r["interrupt"]))
            signal = item.pop("emitted")
            if signal is not None:
                item["emitted_in_version"] = bool(signal)
            items.append(item)
        return items
    return [dict(r) for r in rows]


def _position(item):
    return [item["owner"], item["topic"]]


def _anchor(actor, kind, item):
    return digest([actor, kind, item["owner"], item["topic"], item["version"]])


def _after(db, actor, q):
    # Rare long labels would be repeated in both the item and next command.
    # Resolve a digest only against this reader's CURRENT edges. A withdrawn
    # anchor must be rediscovered, and cannot reveal its old name or description.
    if "after_digest" not in q:
        return q.get("after", ("", ""))
    for item in db.execute(
        """SELECT owner,topic,version FROM evt_edges
                         WHERE reader=? AND owner!=''""",
        (actor,),
    ):
        if _anchor(actor, q["lookup"], item) == q["after_digest"]:
            return _position(item)
    raise Unavailable("expired page anchor")


def _next(actor, query, item):
    page = {k: v for k, v in query.items() if k not in ("after", "after_digest")}
    pos = _position(item)
    if len(canonical(pos).encode("utf-8")) > 1024:
        page["after_digest"] = _anchor(actor, query["lookup"], item)
    else:
        page["after"] = pos
    return page


def discover(db, actor, q, cap):
    limit = q.get("limit", 32)
    rows = _edges(db, actor, _after(db, actor, q), limit, True)
    if len(q) == 1 and len(rows) <= limit:
        original = [
            {k: r[k] for k in ("owner", "topic", "version", "description", "latest", "subscribed",
                                 "interrupt_on_new_delivery", "emitted_in_version") if k in r}
            for r in rows
        ]
        if fits("discover", original, cap):
            return original
    result = {"items": [], "next": None}
    for n in range(min(limit, len(rows)), 0, -1):
        result = {
            "items": rows[:n],
            "next": _next(actor, dict(q, limit=limit), rows[n - 1])
            if n < len(rows)
            else None,
        }
        if fits("discover", result, cap):
            break
    return result


def grants(db, row, q, cap):
    actor, scope, limit = row["actor"], q.get("scope"), q.get("limit", 32)
    topics = (
        []
        if scope == "materials"
        else _edges(db, actor, _after(db, actor, q), limit, False)
    )
    materials = (
        []
        if scope == "topics"
        else [
            {"key": r["key"], "edit": bool(r["edit"])}
            for r in db.execute(
                "SELECT key,edit FROM mat_access WHERE actor=? AND key>? ORDER BY key LIMIT ?",
                (actor, q.get("after", ""), limit + 1),
            )
        ]
    )
    data = {
        "model": bool(row["granted"]),
        "process_visible": False,  # No ambient disclosure authority.
        "directed_process_grants": {"lookup":"people","field":"open_to"},
        "private_channel": row["entry"] == "inbox",
        "external_send": False,
        "admin": False,
    }
    for kind, items in (("topics", topics), ("materials", materials)):
        data[kind] = []
        data["more_" + kind] = bool(items)
        if items:
            data["next_" + kind] = {"lookup": "grants", "scope": kind, "limit": limit}
    # Each dimension can continue on its own, even when both first pages
    # together are too large. An empty side links to its scoped first page.
    for kind, items in (("topics", topics), ("materials", materials)):
        if not items:
            continue
        for n in range(min(limit, len(items)), 0, -1):
            candidate = dict(data)
            candidate[kind] = items[:n]
            more = candidate["more_" + kind] = n < len(items)
            nxt = "next_" + kind
            if more:
                candidate[nxt] = (
                    _next(actor, data[nxt], items[n - 1])
                    if kind == "topics"
                    else dict(data[nxt], after=items[n - 1]["key"])
                )
            else:
                candidate.pop(nxt)
            if fits("grants", candidate, cap):
                data = candidate
                break
        else:
            if scope:
                # No complete entry fits this frame. Let the caller report
                # input_limit, never return a non-advancing continuation.
                return candidate
    return data


def catalog(db, actor, q, cap):
    result = segments.read(db, actor, q)
    while len(result["items"]) > 1 and not fits("catalog", result, cap):
        result["items"].pop()
        result["next"] = result["items"][-1]["key"]
    return result


def trim_programs(result, cap):
    entries = result["programs"]
    while entries and not fits("capabilities", result, cap):
        if len(entries) == 1:
            first = entries[0]
            first.pop("inputs", None)
            first.pop("required", None)
            first["fields_omitted"] = True
            break
        entries.pop()
        result["next"] = {
            "lookup": "capabilities",
            "after_program": entries[-1]["name"],
        }
    return result
