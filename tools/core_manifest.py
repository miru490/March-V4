"""Check the pinned core inventory. Run --update explicitly after reviewing edits."""
import argparse
import hashlib
import json
from pathlib import Path
import re

APP = Path(__file__).resolve().parents[1] / "app"
MANIFEST = APP / "CANDIDATE.json"
BRIDGE = APP / "bridge.py"
PATTERN = re.compile(rb"check\(fp\(D/'CANDIDATE\.json'\)=='([a-f0-9]{64})'\)")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def inventory():
    items = {}
    for p in sorted((APP / "march4").rglob("*.py")):
        if p.is_symlink() or not p.resolve().is_relative_to((APP / "march4").resolve()):
            raise ValueError(f"unexpected path: {p.name}")
        raw = p.read_bytes()
        compile(raw, str(p), "exec")
        items[p.relative_to(APP).as_posix()] = digest(raw)
    if not {"march4/host.py", "march4/session.py", "march4/store.py"} <= items.keys():
        raise ValueError("incomplete core")
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="rewrite the inventory and bridge pin")
    args = parser.parse_args()
    entries = inventory()
    bridge = BRIDGE.read_bytes()
    matches = list(PATTERN.finditer(bridge))
    if len(matches) != 1:
        raise SystemExit("Expected one core inventory pin")
    match = matches[0]
    if args.update:
        manifest = (json.dumps(entries, indent=2, sort_keys=True) + "\n").encode()
        new = bridge[:match.start(1)] + digest(manifest).encode() + bridge[match.end(1):]
        compile(new, str(BRIDGE), "exec")
        MANIFEST.write_bytes(manifest)
        BRIDGE.write_bytes(new)
    data = MANIFEST.read_bytes()
    if json.loads(data) != entries or PATTERN.search(BRIDGE.read_bytes())[1].decode() != digest(data):
        raise SystemExit("Core differs from CANDIDATE.json or bridge.py. Review before --update.")
    print(f"Core inventory OK ({len(entries)} files)")


if __name__ == "__main__":
    main()
