"""Regenerate tools/codehair.lock.json from the vendored copy and an upstream checkout (developer-only, never shipped).

    python scripts/codehair-lock.py <upstream checkout of CageTV/codehair at REVISION> <REVISION> <VERSION>

The lock records the sha256 of every SHIPPED file under tools/vendor/codehair/ (what check-release-payload.py
verifies), and for each file that differs from upstream: the upstream sha256 (or "added") and why, so a later update
knows exactly which local fixes to carry. The reasons are kept from the previous lock; a new difference without one
makes this refuse, so no patch is ever unexplained.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VENDOR = REPO / "tools/vendor/codehair"
LOCK = REPO / "tools/codehair.lock.json"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    upstream, revision, version = Path(argv[0]), argv[1], argv[2]
    old = json.loads(LOCK.read_text(encoding="ascii")) if LOCK.exists() else {}
    reasons = {p["path"]: p["why"] for p in old.get("patched", [])}
    files, patched, missing = {}, [], []
    for p in sorted(VENDOR.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(VENDOR).as_posix()
        files["tools/vendor/codehair/" + rel] = sha(p)
        up = upstream / rel
        up_sha = sha(up) if up.is_file() else "added"
        if up_sha != files["tools/vendor/codehair/" + rel]:
            key = "tools/vendor/codehair/" + rel
            if key not in reasons:
                missing.append(key)
            patched.append({"path": key, "upstream_sha256": up_sha, "why": reasons.get(key, "")})
    if missing:
        print("refused: these differ from upstream and have no reason in the lock yet:\n  " + "\n  ".join(missing))
        return 1
    lock = {"v": 1, "project": "codehair", "upstream": "https://github.com/CageTV/codehair", "license": "MIT",
            "revision": revision, "version": version, "files": files, "patched": patched}
    LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="ascii", newline="\n")
    print("wrote {}: {} files, {} differ from upstream".format(LOCK.relative_to(REPO), len(files), len(patched)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
