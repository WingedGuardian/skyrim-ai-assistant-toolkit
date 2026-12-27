"""Where may finished work go? Most people have no NAS, so nothing here takes one for granted.

1. `archive_root` names a place (a NAS share, another drive, a folder): there, when it answers and has room. While it does
   not answer the work stays where it is: a second archive somewhere else would only have to be found again later.
2. Nothing is named: a zip on the same drive, but only when it saves real space and leaves the drive enough room to write
   it. Measured on one machine on 2026-12-27: game captures shrank to 18%, benchmark runs to 59%.
3. Neither helps: the work stays, and the user is told the choices. A second drive with room is offered, never taken: it
   may be a backup disk, or belong to somebody else.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import zlib
from pathlib import Path

WORTH_IT = 0.30                     # a zip on the same drive must save at least this part
MARK = ".housekeep-archive"
SAMPLE_FILES, SAMPLE_BYTES = 12, 256 * 1024
GIB = 1024 ** 3


def saving(folder, read=lambda path: open(path, "rb")) -> float:
    """The part a zip of FOLDER would save, judged by pieces of its largest files. 0.0 when it cannot be read. READ opens a
    file; housekeep passes one that leaves no trace, because it leaves alone what somebody read lately."""
    sizes = []
    for where, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(where, name)
            try:
                sizes.append((os.lstat(path).st_size, path))
            except OSError:
                continue
    plain = packed = 0
    for size, path in sorted(sizes, reverse=True)[:SAMPLE_FILES]:
        try:
            with read(path) as stream:
                stream.seek(max(0, size // 2 - SAMPLE_BYTES // 2))      # the middle: a header compresses unlike the rest
                piece = stream.read(SAMPLE_BYTES)
        except OSError:
            continue
        weight = size / max(1, len(piece))
        plain += len(piece) * weight
        packed += min(len(piece), len(zlib.compress(piece, 6))) * weight
    return 1 - packed / plain if plain else 0.0


def free_bytes(path) -> int:
    """Free space where PATH is or would be."""
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


def other_drives(path) -> list:
    """[(root, free bytes)] of this computer's other built-in drives. Windows only; elsewhere the user names a place."""
    if sys.platform != "win32":
        return []
    import ctypes
    kernel, found = ctypes.windll.kernel32, []
    kernel.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    for number in range(26):
        root = "{}:\\".format(chr(65 + number))
        fixed = 3
        if kernel.GetLogicalDrives() >> number & 1 and kernel.GetDriveTypeW(root) == fixed \
                and root.lower() != (os.path.splitdrive(os.path.abspath(path))[0] + "\\").lower():
            try:
                found.append((root, shutil.disk_usage(root).free))
            except OSError:
                continue
    return found


def _answers(folder) -> bool:
    """The named folder itself has to be there. Making it would put the archive on whatever answers for its parent: the
    system disk, where a share is not mounted."""
    try:
        return folder.is_dir()
    except OSError:
        return False


def _known(record) -> list:
    try:
        known = json.loads(Path(record).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return known if isinstance(known, list) else []


def stranger(place, record) -> str:
    """Why PLACE is not the archive folder used before, or "". An unplugged share can leave its empty folder behind, and a
    drive letter can belong to another disk today: a zip written there would be the only copy, in the wrong place."""
    if (Path(place) / MARK).is_file() or os.path.normcase(str(place)) not in _known(record):
        return ""
    return "waits: {0} is there, but not the archive folder used before (its file {1} is missing). If it is the right one, " \
           "put an empty file {1} into it".format(place, MARK)


def settle(place, record) -> None:
    """Mark PLACE as the archive folder, on its first use, and remember in RECORD that it carries the mark."""
    why = stranger(place, record)
    if why:
        raise OSError(why)
    mark = Path(place) / MARK
    if not mark.is_file():
        mark.write_text("Housekeep archives finished work here. It checks for this file before it deletes an original.\n",
                        encoding="utf-8")
    known, record = _known(record), Path(record)
    if os.path.normcase(str(place)) not in known:
        record.parent.mkdir(parents=True, exist_ok=True)
        part = record.with_name("{}.{}.tmp".format(record.name, os.getpid()))
        part.write_text(json.dumps([*known, os.path.normcase(str(place))]), encoding="utf-8")
        os.replace(part, record)


def choose(work, size, archive_root="", local_root="", *, floor, free=free_bytes, other_drives=other_drives,
           saving=saving, record=None) -> dict:
    """{"folder": where to zip WORK (SIZE bytes) or None, "saves": part saved on this drive, "why", "ask"}. FLOOR: bytes
    that must stay free. `ask`: what only the user can decide, or ""."""
    if size <= 0:
        return {"folder": None, "saves": 0.0, "why": "nothing to move", "ask": ""}
    if archive_root:
        place = Path(archive_root)
        if not _answers(place):
            return {"folder": None, "saves": 0.0, "ask": "",
                    "why": "waits: {} cannot be reached now".format(archive_root)}
        why = stranger(place, record) if record else ""
        if why:
            return {"folder": None, "saves": 0.0, "why": why, "ask": ""}
        if free(place) < size + floor:
            return {"folder": None, "saves": 0.0, "why": "no room in {}".format(archive_root),
                    "ask": "{} is nearly full: make room there or name another place (archive_root)".format(archive_root)}
        return {"folder": str(place), "saves": 1.0, "why": "", "ask": ""}
    part = saving(work)
    if part >= WORTH_IT and free(local_root) >= size + floor:
        return {"folder": str(local_root), "saves": part, "why": "", "ask": ""}
    why = "no room to zip it on this drive" if part >= WORTH_IT else "a zip on this drive would not save enough"
    roomy = [root for root, there in sorted(other_drives(work), key=lambda d: -d[1]) if there >= size + max(floor, 50 * GIB)]
    offer = "move it to {} (set archive_root), ".format(roomy[0]) if roomy else \
        "name another drive or a network folder (archive_root), "
    return {"folder": None, "saves": part, "why": why, "ask": offer + "delete it, or keep it"}
