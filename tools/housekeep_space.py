"""What the work folders hold, and saying so in a way that somebody acts on.

A limit nobody hears of is a number in a file: on one machine the 25 GiB limit stood at 188 GiB, and housekeep's daily run
had failed for two weeks behind a line of small print. So this writes few sentences, only about what the user can decide,
each with what stays and why, and they come back with every session until it is settled. The limit is soft: nothing is
refused or stopped.
"""
from __future__ import annotations

import json
import os
import stat
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GIB = 1024 ** 3
NAMED = 5                           # folders put to somebody in one message; more would not be read
WORTH_NAMING = GIB                  # a smaller folder changes nothing
GROWN = 1.25                        # an accepted folder is brought up again once it is this much larger
LOOK_BACK = 3 * 86400               # fast loss: compared with the best of these days
RECORDS, RECORD_ITEMS = 60, 80
RECORD_FILE, FAILURE_FILE, ACCEPTED_FILE = "space.json", "failures.json", "accepted.json"
IN_USE = "in use"                   # a reason of its own: nobody has to decide about it, housekeep looks again later
REPARSE_POINT = 0x400


def _key(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _entries(folder):
    """([subfolder], bytes of its own files, their newest write); links and what cannot be read are left out."""
    dirs, size, written = [], 0, 0.0
    try:
        with os.scandir(folder) as listing:
            for entry in listing:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    dirs.append(entry.path)
                else:
                    size, written = size + info.st_size, max(written, info.st_mtime)
    except OSError:
        pass
    return dirs, size, written


SLICE = 256


def measure(roots, check=lambda: None) -> list:
    """[{path, bytes, written}]: every folder directly in a root, and a root itself for the files lying loose in it. A root
    inside another one is a root of its own and not counted twice; so is a folder that only collects repositories.
    CHECK() is asked at every folder, from several threads, and stops it by raising."""
    tops = {_key(root): str(Path(os.path.normpath(root))) for root in roots if os.path.isdir(root)}
    for root in list(tops.values()):
        for sub in _entries(root)[0]:
            if not os.path.exists(os.path.join(sub, ".git")) and \
                    sum(os.path.exists(os.path.join(inner, ".git")) for inner in _entries(sub)[0]) > 1:
                tops.setdefault(_key(sub), sub)
    found, level = {}, [(path, None) for path in tops.values()]

    def look(item):
        folder, owner = item
        check()
        return item, _entries(folder)
    with ThreadPoolExecutor(8) as pool:                     # waiting for the disk, not computing
        while level:
            following = []
            # A slice at a time: the brake counts every thread's disk operations but can only hold the main one.
            for (folder, owner), (dirs, size, written) in (
                    done for start in range(0, len(level), SLICE) for done in pool.map(look, level[start:start + SLICE])):
                mine = found.setdefault(owner or folder, {"path": owner or folder, "bytes": 0, "written": 0.0})
                mine["bytes"] += size
                mine["written"] = max(mine["written"], written)
                following += [(sub, owner or sub) for sub in dirs if _key(sub) not in tops]
            level = following
    return [item for item in found.values() if item["bytes"]]


def over_limit(items, limit_gib, why, accepted) -> str:
    """One paragraph, or "" when the work folders are within the limit or nothing is left for the user to decide. WHY(item):
    the reason it stays, IN_USE, or "" when housekeep will take care of it."""
    total = sum(item["bytes"] for item in items)
    if not limit_gib or total <= limit_gib * GIB:
        return ""
    left, busy = [], 0
    for item in sorted(items, key=lambda i: -i["bytes"]):
        reason = why(item) if item["bytes"] >= WORTH_NAMING else ""
        if reason == IN_USE:
            busy += item["bytes"]
        elif reason and item["bytes"] > accepted.get(item["path"], 0) * GROWN:
            left.append("{} ({:.1f} GiB, {})".format(item["path"], item["bytes"] / GIB, reason))
    if not left:
        return ""
    return "The work folders hold {:.1f} GiB, over the {:g} GiB limit (soft: nothing is stopped). Housekeep did what it may. For " \
           "the user to decide, delete, move away or keep: {}{}.{}".format(
               total / GIB, limit_gib, "; ".join(left[:NAMED]),
               "; and {} more".format(len(left) - NAMED) if len(left) > NAMED else "",
               " {:.1f} GiB more is in use, and housekeep looks at it again later.".format(busy / GIB) if busy else "")


def fast_loss(records, warn_gib, now) -> str:
    """What the drive lost since its best day of the last three, and what grew most since then; "" below WARN_GIB."""
    recent = [r for r in records if now - r["at"] <= LOOK_BACK]
    if len(recent) < 2 or not warn_gib:
        return ""
    last, best = recent[-1], max(recent[:-1], key=lambda r: r["free"])
    lost = best["free"] - last["free"]
    if lost < warn_gib * GIB:
        return ""
    grew = sorted(((size - best["items"].get(path, 0), path) for path, size in last["items"].items()), reverse=True)
    named = ", ".join("{} +{:.0f}".format(path, more / GIB) for more, path in grew[:NAMED] if more >= WORTH_NAMING)
    return "The drive lost {:.0f} GiB in {:.0f} day(s). Grew most (GiB): {}".format(
        lost / GIB, max(1, (last["at"] - best["at"]) / 86400), named or "nothing in the work folders")


def _read(folder, name, kind):
    try:
        value = json.loads((Path(folder) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _write(folder, name, value) -> None:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / ".{}-{}.tmp".format(name, uuid.uuid4().hex)
    try:
        part.write_text(json.dumps(value), encoding="utf-8")
        os.replace(part, folder / name)
    finally:
        part.unlink(missing_ok=True)


def records(folder) -> list:
    return [r for r in _read(folder, RECORD_FILE, list) if isinstance(r, dict) and isinstance(r.get("items"), dict)
            and all(isinstance(r.get(name), (int, float)) for name in ("at", "free"))]


def remember(folder, record) -> None:
    items = sorted(record["items"].items(), key=lambda pair: -pair[1])[:RECORD_ITEMS]
    _write(folder, RECORD_FILE, (records(folder) + [dict(record, items=dict(items))])[-RECORDS:])


def _still_failing(part, record) -> str:
    count = record.get("count", 0) if isinstance(record, dict) else 0
    return "Housekeep's {} has failed {} times in a row, so nothing is being cleaned there: {}".format(
        part, count, record.get("reason", "")) if isinstance(count, int) and count > 1 else ""


def failed(folder, part, reason, now) -> str:
    """Count a failure of PART; from the second in a row on, the sentence about it."""
    known = _read(folder, FAILURE_FILE, dict)
    before = known.get(part) if isinstance(known.get(part), dict) else {}
    count = before.get("count", 0) + 1 if isinstance(before.get("count", 0), int) else 1
    known[part] = {"count": count, "since": before.get("since", now), "reason": str(reason)[:300]}
    _write(folder, FAILURE_FILE, known)
    return _still_failing(part, known[part])


def put_off(folder, part, reason, now) -> str:
    """PART gave way to a game: no failure, until it has not been done for more than three days. What failed before that
    has still failed, and stays said."""
    known, name = _read(folder, FAILURE_FILE, dict), "put off: " + part
    since = known[name].get("since", now) if isinstance(known.get(name), dict) else now
    known[name] = {"since": since, "reason": str(reason)[:300]}
    _write(folder, FAILURE_FILE, known)
    days = (now - since) / 86400
    if days > 3:
        return "Housekeep's {} has not been done for {:.0f} days: {}".format(part, days, known[name]["reason"])
    return _still_failing(part, known.get(part))


def worked(folder, part) -> None:
    known = _read(folder, FAILURE_FILE, dict)
    if [name for name in (part, "put off: " + part) if known.pop(name, None) is not None]:
        _write(folder, FAILURE_FILE, known)


def accepted(folder) -> dict:
    return {path: size for path, size in _read(folder, ACCEPTED_FILE, dict).items() if isinstance(size, (int, float))}


def accept(folder, path, size) -> None:
    """The user has seen PATH at this SIZE and keeps it: quiet until it is GROWN."""
    _write(folder, ACCEPTED_FILE, dict(accepted(folder), **{str(path): size}))
