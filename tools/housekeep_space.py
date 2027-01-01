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
import time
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
WALK_FILE, LOOK_FILE = "walk.json", "look.json"
IN_USE = "in use"                   # a reason of its own: nobody has to decide about it, housekeep looks again later
REPARSE_POINT = 0x400


def _key(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _entries(folder):
    """([subfolder], bytes of its own files, their newest write, {file name}); links and what cannot be read are left out."""
    dirs, size, written, names = [], 0, 0.0, set()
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
                    names.add(entry.name)
    except OSError:
        pass
    return dirs, size, written, names


SLICE = 256
SAVE_EVERY_S = 300                  # what a run that is killed loses of its walk
LOOK_EVERY_S = 20 * 3600
WALK_DAYS = 30                      # a walk that took longer tells about folders as they were a month ago: start over


def system_files(drive) -> int:
    """Bytes of the larger of Windows' page file and hibernation file on DRIVE ("C:"); 0 without them. From the folder listing:
    nobody can open them."""
    if os.name != "nt":
        return 0
    try:
        with os.scandir(drive + "\\") as listing:
            return max((e.stat(follow_symlinks=False).st_size for e in listing if e.name.lower() in ("pagefile.sys", "hiberfil.sys")),
                       default=0)
    except OSError:
        return 0


MOST_FREE = 200 * 10 ** 9           # a tenth of a very large drive is more than anybody's next builds need
BUILDS_FILE = "largest-builds.json"


def goal(total, windows, largest) -> int:
    """Bytes that should stay free on a drive of TOTAL bytes: a tenth of it, and always room for what Windows may take (WINDOWS: its
    page or hibernation file) and for the largest build seen there. Only from what is so now: a rule that learned from past days fell to
    nothing after three quiet ones. It decides how soon files go that can be made again, and never what may go."""
    return max(min(total // 10, MOST_FREE), windows + largest)


def _drive(path) -> str:
    return _key(os.path.splitdrive(os.path.abspath(path))[0] or "/")


def identity(path) -> str:
    """This folder on this drive: another drive with the same letter and the same folders is another one. "" when it does not answer."""
    try:
        info = os.stat(path)
    except OSError:
        return ""
    return "{}:{}".format(info.st_dev, info.st_ino)


def _volume(path) -> str:
    """The drive itself, not its letter: another one can have that letter tomorrow. "" when it does not answer."""
    path = os.path.abspath(path)
    while not os.path.exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    try:
        return str(os.stat(path).st_dev)
    except OSError:
        return ""


def largest_build(folder, path) -> int:
    """Bytes of the largest build seen on the drive of PATH; 0 when none was."""
    size = _read(folder, BUILDS_FILE, dict).get(_volume(path))
    return size if _is_number(size) and size > 0 else 0


def note_builds(folder, sizes) -> None:
    """SIZES: {build folder: bytes}, taken before anything of them was cleaned."""
    known = _read(folder, BUILDS_FILE, dict)
    found = dict(known)
    for path, size in sizes.items():
        volume = _volume(path)
        if volume:
            found[volume] = max(size, found[volume] if _is_number(found.get(volume)) else 0)
    if found != known:
        _write(folder, BUILDS_FILE, found)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_link(path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


def _root_keys(roots) -> list:
    return sorted({_key(root) for root in roots if os.path.isdir(root)})


def _start(roots, now) -> dict:
    """A walk that has not begun. Its items: every folder directly in a root, and a root itself for the files lying loose in
    it. A root inside another one is a root of its own and not counted twice; so is a folder that only collects repositories."""
    tops = {_key(root): str(Path(os.path.normpath(root))) for root in roots if os.path.isdir(root)}
    for root in list(tops.values()):
        for sub in _entries(root)[0]:
            if not os.path.exists(os.path.join(sub, ".git")) and \
                    sum(os.path.exists(os.path.join(inner, ".git")) for inner in _entries(sub)[0]) > 1:
                tops.setdefault(_key(sub), sub)
    return {"roots": _root_keys(roots), "began": now, "tops": sorted(tops), "left": [[path, None] for path in tops.values()],
            "folders": 0, "found": {}, "cmake": [], "vcpkg": []}


def _go_on(walk, check, over=lambda: False, save=lambda: None) -> None:
    """Go on with WALK until OVER(); an error of CHECK, asked at every folder from several threads, leaves it as it was
    before the last slice."""
    left, tops, found = walk["left"], set(walk["tops"]), walk["found"]

    def look(item):
        check()
        return _entries(item[0])
    saved = time.monotonic()
    with ThreadPoolExecutor(8) as pool:                     # waiting for the disk, not computing
        while left and not over():
            # A slice at a time: the brake counts every thread's disk operations but can only hold the main one. From the
            # end, so that what is left stays short.
            part = left[-SLICE:]
            seen = list(pool.map(look, part))
            del left[-SLICE:]
            for (folder, owner), (dirs, size, written, names) in zip(part, seen):
                mine = found.setdefault(owner or folder, {"path": owner or folder, "bytes": 0, "written": 0.0})
                mine["bytes"] += size
                mine["written"] = max(mine["written"], written)
                left += [[sub, owner or sub] for sub in dirs if _key(sub) not in tops]
                if "CMakeCache.txt" in names:
                    walk["cmake"].append(folder)
                if "status" in names and os.path.basename(folder).lower() == "vcpkg":
                    walk["vcpkg"].append(folder)
            walk["folders"] += len(part)
            if time.monotonic() - saved >= SAVE_EVERY_S:
                save()
                saved = time.monotonic()


def _items(walk) -> list:
    return [item for item in walk["found"].values() if item["bytes"]]


def measure(roots, check=lambda: None) -> list:
    """[{path, bytes, written}] of all ROOTS, in one go."""
    walk = _start(roots, 0)
    _go_on(walk, check)
    return _items(walk)


def _resumable(walk, roots, now) -> bool:
    kinds = {"roots": list, "began": (int, float), "tops": list, "left": list, "folders": int, "found": dict, "cmake": list, "vcpkg": list}
    return all(isinstance(walk.get(name), kind) for name, kind in kinds.items()) and walk["roots"] == _root_keys(roots) \
        and 0 <= now - walk["began"] < WALK_DAYS * 86400 \
        and all(isinstance(pair, list) and len(pair) == 2 for pair in walk["left"]) \
        and all(isinstance(item, dict) and {"path", "bytes", "written"} <= set(item) for item in walk["found"].values())


def look(folder, roots, now, over=lambda: False, check=lambda: None) -> bool:
    """Go on with the walk over ROOTS that is kept in FOLDER, until it is done or OVER() -> whether last_look() is of today.
    A million folders take hours at the speed of the background run, more than one day may have for it."""
    walk = _read(folder, WALK_FILE, dict)
    if not _resumable(walk, roots, now):
        first = walk.get("first")
        last = last_look(folder)
        if last and last["roots"] == _root_keys(roots) and 0 <= now - last["began"] < LOOK_EVERY_S:
            return True
        walk = dict(_start(roots, now), first=first if _is_number(first) else now)
    try:
        _go_on(walk, check, over, lambda: _write(folder, WALK_FILE, walk))
    except (TypeError, ValueError, LookupError, AttributeError):
        (Path(folder) / WALK_FILE).unlink(missing_ok=True)      # a damaged file: it would stop every later run as well
        raise
    except BaseException:
        _write(folder, WALK_FILE, walk)
        raise
    if walk["left"]:
        _write(folder, WALK_FILE, walk)
        return False
    _write(folder, LOOK_FILE, {"roots": walk["roots"], "began": walk["began"], "tops": walk["tops"], "items": _items(walk),
                               "cmake": walk["cmake"], "vcpkg": walk["vcpkg"]})
    (Path(folder) / WALK_FILE).unlink(missing_ok=True)
    return True


def last_look(folder):
    """The last walk that was finished: {roots, began, tops, items, cmake: [folder with a CMakeCache.txt], vcpkg}, or None."""
    last = _read(folder, LOOK_FILE, dict)
    return last if all(isinstance(last.get(name), list) for name in ("roots", "tops", "items", "cmake", "vcpkg")) and \
        _is_number(last.get("began")) and all(
            isinstance(item, dict) and isinstance(item.get("path"), str) and _is_number(item.get("bytes")) and _is_number(item.get("written"))
            for item in last["items"]) else None


def folders_so_far(folder) -> int:
    count = _read(folder, WALK_FILE, dict).get("folders")
    return count if isinstance(count, int) else 0


def days_under_way(folder, now) -> float:
    """How long the present walk has been going on, also when it had to start over."""
    first = _read(folder, WALK_FILE, dict).get("first")
    return (now - first) / 86400 if _is_number(first) else 0


def bytes_now(look, path, check=lambda: None, over=lambda: False):
    """What the item PATH of LOOK holds now, counted as the look did; None when OVER() came first."""
    tops = look.get("tops", [])
    if _key(path) in tops:                                  # a root: only the files lying loose in it
        return _entries(path)[1]
    if _is_link(path):                                      # moved elsewhere since; the look does not follow links either
        return 0
    walk = {"left": [[path, None]], "tops": tops, "folders": 0, "found": {}, "cmake": [], "vcpkg": []}
    _go_on(walk, check, over)
    return None if walk["left"] else sum(item["bytes"] for item in walk["found"].values())


def freed(folder, path, size) -> None:
    """SIZE bytes below PATH are gone since the last look."""
    last = last_look(folder)
    held = [item for item in last["items"] if (_key(path) + os.sep).startswith(_key(item["path"]) + os.sep)] if last else []
    if held:
        item = max(held, key=lambda item: len(item["path"]))
        item["bytes"] = max(0, item["bytes"] - size)
        _write(folder, LOOK_FILE, last)


def below_goal(items, free_and_goal) -> tuple:
    """(a sentence for every drive of ITEMS with less free than it should, the items on those drives). FREE_AND_GOAL(path)."""
    said, there = [], set()
    for path in {_drive(item["path"]): item["path"] for item in items}.values():
        try:
            free, aim = free_and_goal(path)
        except OSError:
            continue
        if free < aim:
            there.add(_drive(path))
            said.append("Drive {} has {:.0f} GiB free, and housekeep aims for {:.0f} GiB there.".format(
                _drive(path).upper(), free / GIB, aim / GIB))
    return " ".join(sorted(said)), [item for item in items if _drive(item["path"]) in there]


def over_limit(items, limit_gib, why, accepted, fresh=lambda item: item["bytes"], seen="", short="") -> str:
    """One paragraph, or "" when the work folders are within the limit or nothing is left for the user to decide. SHORT: a sentence
    about a drive with too little free; then the folders are named within the limit too, but a drive that is full of other things is
    nothing to be told about at every start. WHY(item):
    the reason it stays, IN_USE, or "" when housekeep will take care of it. FRESH(item): its size now, asked before it is
    named, because the user may have cleared it since. SEEN: words for when the other sizes were taken, if not today."""
    total = sum(item["bytes"] for item in items)
    if not short and (not limit_gib or total <= limit_gib * GIB):
        return ""
    left, busy = [], 0
    for item in sorted(items, key=lambda i: -i["bytes"]):
        reason = why(item) if item["bytes"] >= WORTH_NAMING else ""
        if reason == IN_USE:
            busy += item["bytes"]
        elif reason and item["bytes"] > accepted.get(item["path"], 0) * GROWN:
            if len(left) < NAMED:
                before, item["bytes"] = item["bytes"], fresh(item)
                total += item["bytes"] - before
                if item["bytes"] < WORTH_NAMING or item["bytes"] <= accepted.get(item["path"], 0) * GROWN:
                    continue
            left.append("{} ({:.1f} GiB, {})".format(item["path"], item["bytes"] / GIB, reason))
    over = limit_gib and total > limit_gib * GIB
    if not left or not (over or short):
        return ""
    return "{}{}Housekeep did what it may. For the user to decide, delete, move away or keep: {}{}.{}".format(
               short + " " if short else "",
               "The work folders hold {:.1f} GiB{}, over the {:g} GiB limit (soft: nothing is stopped). ".format(
                   total / GIB, seen, limit_gib) if over else "", "; ".join(left[:NAMED]),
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
    looks = [record.get("look", record["at"]) for record in (last, best)]          # None: no look was finished by then
    if None in looks or looks[0] == looks[1]:
        named = "not known yet, the next look at the work folders will tell"
    return "The drive lost {:.0f} GiB in {:.0f} day(s). Grew most (GiB): {}".format(
        lost / GIB, max(1, (last["at"] - best["at"]) / 86400), named or "nothing in the work folders")


def _read(folder, name, kind):
    try:
        value = json.loads((Path(folder) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _replace(part, path) -> None:
    """os.replace(), again for about a second while Windows refuses: a virus scanner or the search index has the old file open."""
    for wait in (0.02, 0.05, 0.1, 0.3, 0.5, None):
        try:
            return os.replace(part, path)
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def _write(folder, name, value) -> None:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / ".{}-{}.tmp".format(name, uuid.uuid4().hex)
    try:
        part.write_text(json.dumps(value), encoding="utf-8")
        _replace(part, folder / name)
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
