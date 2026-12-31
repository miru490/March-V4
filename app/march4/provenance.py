"""Conservative, local use of observed private data within the march/2 protocol.

An origin label covers all derived outputs of the opportunity. It is not a
content classifier or a sandbox for a Python program with ambient authority.
"""


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS private_origin (
        actor TEXT NOT NULL REFERENCES host_actor(actor), kind TEXT NOT NULL,
        ref TEXT NOT NULL, PRIMARY KEY(actor,kind,ref)
    )""")


def marked(db, actor, kind, ref=""):
    return bool(
        db.execute(
            "SELECT 1 FROM private_origin WHERE actor=? AND kind=? AND ref=?", (actor, kind, ref)
        ).fetchone()
    )


def _material(db, actor, item):
    # Even a fresh, independent local notebook is not a public broadcast source.
    return True


def _restricted(db, actor, name, result):
    import personal
    if name in personal.NAMES and name!='desk_help':return True
    if name in ("people","methods","sharing","address"):
        return True
    if name == "work":
        return "name" in result
    if name in ("agenda", "rule_source"):
        return True
    if name == "context":
        return any(_restricted(db, actor, k, v) for k, v in result.items())
    if name == "segment" and result["status"] == "OK":
        return _material(db, actor, result)
    if name == "repair" and "visible_count" in result:
        # Raw personal fields and a selection can disclose more than a heartbeat.
        return True
    if name in ("repair", "catalog"):
        items = result["originals"] if name == "repair" else result["items"]
        if any(_material(db, actor, item) for item in items):
            return True
        if name == "repair":
            return marked(db, actor, "space") or any(
                marked(db, actor, "rule", p) for p in result["programs"]
            )
    if name == "grants":
        return bool(result["topics"]) or any(
            marked(db, actor, "note", r["key"])
            or not db.execute(
                "SELECT 1 FROM mat_items WHERE key=? AND owner=?", (r["key"], actor)
            ).fetchone()
            for r in result["materials"]
        )
    if name=="prior_exchange":return True
    if name == "history":
        return any(
            marked(db, actor, a["op"], a.get("key", a.get("name")))
            for item in result
            for a in item["actions"]
            if a["op"] in ("note", "rule")
        )
    if name == "capabilities":
        return any(marked(db, actor, "rule", p["name"]) for p in result["programs"])
    if name == "rule":
        return marked(db, actor, "rule", result["name"])
    return name in ("inbox", "process", "results", "discover") and bool(result)


def observe(db, turn, observation):
    if "result" not in observation:
        return
    actor = turn["actor"]
    if "lookup" in observation:
        private = _restricted(db, actor, observation["lookup"], observation["result"])
    else:
        private = observation["tool"] in ("compare","consult_deepseek","predict") or (
            observation["tool"] == "run" and marked(db, actor, "rule", observation["name"])
        )
    if private:
        db.execute("UPDATE session_turn SET restricted=1 WHERE turn=?", (turn["op"],))


def remember(db, actor, output, summary, private):
    """Only after an accepted batch. Derived references remain private across restarts."""
    refs = [
        (a["op"], a["key"] if a["op"] == "note" else a["name"])
        for a in summary
        if a["op"] in ("note", "rule")
    ]
    for action in output.get("actions", []):
        if action["op"] == "commission":
            refs.append(("rule", action["name"]))
        if action["op"] == "project":
            db.execute("DELETE FROM private_origin WHERE actor=? AND kind='projection'", (actor,))
            if action["keys"] is not None:
                refs.append(("projection", ""))
    if "my_space" in output:
        db.execute("DELETE FROM private_origin WHERE actor=? AND kind='space'", (actor,))
        if output["my_space"]:
            refs.append(("space", ""))
    if private:
        db.executemany(
            "INSERT OR IGNORE INTO private_origin VALUES(?,?,?)",
            ((actor, kind, ref) for kind, ref in refs),
        )
