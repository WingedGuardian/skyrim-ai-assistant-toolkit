#!/usr/bin/env python3
"""Snapshot the loaded character before a mod-update wave, again after it, and say what changed.

    python tools/game_snapshot.py capture before.json      # needs the game running with the save loaded
    python tools/game_snapshot.py capture after.json
    python tools/game_snapshot.py diff before.json after.json

`capture` asks DevBench (read-only `inspect` calls, nothing is changed in the game) for the player, inventory,
quests, active effects and game state, and writes them with the time and DevBench's identity (the game's pid and
exe from /api/health). It covers only those five kinds; anything DevBench's `inspect` does not report is not
compared. A kind DevBench does not offer (404) is recorded as unsupported; any other failure (a 504 while the game
is busy or loading, a refused call) fails the capture, so a half-read character is never written. `diff` compares
two snapshots field by field and refuses a snapshot holding a failed read. List entries are matched by their id
(formId/formID/id/editorId/name, numbered when one id appears more than once) rather than by position, so an item
that moved in a list is not reported as changed. Fields that always differ between two reads (frame counters,
timestamps) are ignored.

Port: $DEVBENCH_PORT, else Data/SKSE/Plugins/devbench/runtime.json, else 8921 for VR and 8920 for SE/AE.
Exit codes: 0 ok (diff: identical) · 1 differences found · 2 usage, no save loaded, DevBench unreachable or busy,
or an unreadable or incomplete snapshot.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KINDS = ("state", "player", "inventory", "quests", "effects")
VOLATILE = {"frame", "lastTaskFrame", "pendingTasks", "time", "timestamp", "gameTime", "realTime", "uptime",
            "blockedBy", "notices"}
ID_KEYS = ("formId", "formID", "id", "editorId", "editorID", "name")


def game_root() -> Path:
    """The game folder ($SKYRIM_GAME_ROOT, skyrim-paths.env, else the toolkit's folder), as devbench_own reads it:
    a toolkit installed outside the game folder must still find the game's port (4.5.0 review S3)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import skyrim_paths
        return Path(skyrim_paths.game_root(toolkit=ROOT)[0])
    except (ImportError, ValueError, OSError) as error:
        print("note: the game folder could not be read from the paths file ({}); using the toolkit folder"
              .format(error), file=sys.stderr)
        return ROOT


def port() -> int:
    if os.environ.get("DEVBENCH_PORT"):
        return int(os.environ["DEVBENCH_PORT"])
    game = game_root()
    runtime = game / "Data" / "SKSE" / "Plugins" / "devbench" / "runtime.json"
    try:
        return int(json.loads(runtime.read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return 8921 if (game / "SkyrimVR.exe").exists() else 8920


def inspect(kind: str, base: str, timeout: float = 15.0):
    request = urllib.request.Request(base + "/api/tool/inspect", data=json.dumps({"kind": kind}).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


class Incomplete(ValueError):
    """A capture or a snapshot that does not hold a full, successful read."""


def health(base: str, timeout: float = 5.0) -> dict:
    """DevBench's off-thread /api/health; {} when it has none (DevBench before 1.11.0) or does not answer."""
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=timeout) as response:
            body = json.load(response)
    except (urllib.error.URLError, OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def identity(base: str, timeout: float = 5.0) -> dict:
    """The game DevBench answers for (pid, exe), from the off-thread /api/health; {} when it has none."""
    found = health(base, timeout)
    return {k: found.get(k) for k in ("pid", "exe", "vr") if k in found}


def settled(found: dict, when: str) -> None:
    """Raise Incomplete while a load is under way or no save is loaded (review 2026-12-09: inspect answers 200 on a
    loading screen, so a capture taken then was written as complete)."""
    frame = found.get("frame")
    if found.get("lastLifecycle") == "preLoadGame":
        raise Incomplete("a load was in progress {} the capture; wait until the save has finished loading, then "
                         "capture again".format(when))
    if isinstance(frame, int) and frame < 0:
        raise Incomplete("no save is loaded; load the save you are keeping, then capture")


def capture(out: Path, base: str | None = None) -> dict:
    base = base or "http://127.0.0.1:{}".format(port())
    before = health(base)
    settled(before, "at the start of")
    snap = {"schema": 1, "taken": datetime.datetime.now().astimezone().isoformat(), "devbench": base,
            "game": {k: before.get(k) for k in ("pid", "exe", "vr") if k in before}, "kinds": {}}
    for kind in KINDS:
        try:
            snap["kinds"][kind] = inspect(kind, base)
        except urllib.error.HTTPError as error:
            if error.code != 404:      # review 2026-12-08: a 504 (busy, loading) was stored as data and diffed as equal
                raise Incomplete("DevBench could not read '{}' (HTTP {}); wait until the game is idle with the save "
                                 "loaded, then capture again".format(kind, error.code)) from error
            snap["kinds"][kind] = {"_unsupported": "HTTP 404"}     # this DevBench has no such kind
    state = snap["kinds"].get("state") or {}
    if isinstance(state, dict) and state.get("playerLoaded") is False:
        raise Incomplete("no save is loaded; load the save you are keeping, then capture")
    after = health(base)
    settled(after, "at the end of")
    if before.get("pid") is not None and after.get("pid") != before.get("pid"):
        raise Incomplete("the game DevBench answers for changed during the capture; capture again")
    out.write_text(json.dumps(snap, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return snap


def check_complete(snap: dict, name: str) -> None:
    """Refuse a snapshot holding a failed read (one written by an older capture): it would diff as 'no change'."""
    bad = [k for k, v in (snap.get("kinds") or {}).items() if isinstance(v, dict) and "_error" in v]
    if bad:
        raise Incomplete("{} holds failed reads ({}); capture it again".format(name, ", ".join(sorted(bad))))


def _key(entry):
    if isinstance(entry, dict):
        for name in ID_KEYS:
            if entry.get(name) not in (None, ""):
                return "{}={}".format(name, entry[name])
    return None


def flatten(value, path="", out=None) -> dict:
    """path -> leaf value. Lists of id-carrying dicts are keyed by id, others by position."""
    out = {} if out is None else out
    if isinstance(value, dict):
        for name, child in value.items():
            if name in VOLATILE:
                continue
            flatten(child, "{}.{}".format(path, name) if path else name, out)
    elif isinstance(value, list):
        keys = [_key(entry) for entry in value]
        keyed = all(keys)
        if keyed and len(set(keys)) != len(keys):     # one id twice (an item with different extra data): number
            seen = {}                                  # the repeats, so the rest of the list stays matched by id
            for index, k in enumerate(keys):
                seen[k] = seen.get(k, 0) + 1
                if seen[k] > 1:
                    keys[index] = "{}#{}".format(k, seen[k])
        for index, entry in enumerate(value):
            flatten(entry, "{}[{}]".format(path, keys[index] if keyed else index), out)
        if not value:
            out[path] = []
    else:
        out[path] = value
    return out


def diff(before: dict, after: dict) -> list:
    a, b = flatten(before.get("kinds", before)), flatten(after.get("kinds", after))
    rows = []
    for path in sorted(set(a) | set(b)):
        if path not in b:
            rows.append(("removed", path, a[path], None))
        elif path not in a:
            rows.append(("added", path, None, b[path]))
        elif a[path] != b[path]:
            rows.append(("changed", path, a[path], b[path]))
    return rows


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if len(args) == 2 and args[0] == "capture":
            snap = capture(Path(args[1]))
            print("captured {} ({})".format(args[1], ", ".join(sorted(snap["kinds"]))))
            return 0
        if len(args) == 3 and args[0] == "diff":
            before, after = (json.loads(Path(p).read_text(encoding="utf-8")) for p in args[1:])
            check_complete(before, args[1])
            check_complete(after, args[2])
            rows = diff(before, after)
            for kind, path, old, new in rows:
                print("{:8} {}: {} -> {}".format(kind, path, json.dumps(old), json.dumps(new)))
            print("{} difference(s)".format(len(rows)))
            return 1 if rows else 0
    except (OSError, ValueError, urllib.error.URLError) as error:
        print("ERROR: {}: {}".format(type(error).__name__, error), file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
