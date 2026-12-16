"""Regenerate tools/codehair.lock.json from the vendored copy and an upstream checkout (developer-only, never shipped).

    python scripts/codehair-lock.py <upstream checkout of CageTV/codehair at REVISION> <REVISION> <VERSION>

The lock records the sha256 of every SHIPPED file under tools/vendor/codehair/ (what check-release-payload.py
verifies), and for each file that differs from upstream: the upstream sha256 (or "added") and why, so a later update
knows exactly which local fixes to carry. A reason is kept from the previous lock only while the patched file still
has the sha256 the reason was written for; a new difference, or a patched file edited again, makes this refuse until
its reason is written (edit "why" and delete "sha256" in the lock), so no patch is ever explained by an older reason.
The upstream checkout must be at REVISION with no local changes.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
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
    quiet = {"creationflags": 0x08000000} if sys.platform == "win32" else {}

    def git(*args):
        return subprocess.run(["git", "-C", str(upstream), *args], capture_output=True, text=True,
                              check=True, **quiet).stdout.strip()

    try:
        head = git("rev-parse", "HEAD")
        dirty = git("status", "--porcelain")
    except (OSError, subprocess.CalledProcessError) as exc:
        print("refused: cannot verify the upstream checkout: {}".format(exc))
        return 1
    if head != revision:
        print("refused: the upstream checkout is at revision {}, not {}".format(head or "(none)", revision))
        return 1
    if dirty:
        print("refused: the upstream checkout has local changes:\n" + dirty)
        return 1
    old = json.loads(LOCK.read_text(encoding="ascii")) if LOCK.exists() else {}
    # A reason written for this version of the file: no "sha256" yet (just written) or the same sha256 as now.
    reasons = {p["path"]: (p["why"], p.get("sha256")) for p in old.get("patched", [])}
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
            why, written_for = reasons.get(key, ("", None))
            if not why.strip() or written_for not in (None, files[key]):
                missing.append(key)
            patched.append({"path": key, "upstream_sha256": up_sha, "sha256": files[key], "why": why})
    if missing:
        print("refused: these differ from upstream with no reason written for their current bytes (a new patch, or a "
              "patched file edited again: write its \"why\" in the lock and delete its \"sha256\"):\n  "
              + "\n  ".join(missing))
        return 1
    lock = {"v": 1, "project": "codehair", "upstream": "https://github.com/CageTV/codehair", "license": "MIT",
            "revision": revision, "version": version, "files": files, "patched": patched}
    LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="ascii", newline="\n")
    print("wrote {}: {} files, {} differ from upstream".format(LOCK.relative_to(REPO), len(files), len(patched)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
