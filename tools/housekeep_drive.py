"""What a whole drive holds: every large folder, where its bytes are, what it is and when it was last written. It only looks.

Housekeep cleans the folders it was given and nothing else. A drive can still be full, and then somebody has to know of what
(user, 2026-12-31: everything on the disk should deserve to be there). Names and sizes only, nothing leaves this PC.
"""
from __future__ import annotations

import os
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GIB = 1024 ** 3
SLICE = 512
REPARSE_POINT = 0x400
WHOLE = ("Windows", "game")         # nobody needs to know what is inside
ORDER = ("work folder", "backup", "unknown", "game", "program", "Windows")


def _entries(folder):
    """([subfolder], bytes of its own files, their newest write, it is a GOG game), or None when it cannot be read."""
    dirs, size, written, gog = [], 0, 0.0, False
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
                    gog = gog or entry.name.lower().startswith("goggame-")
    except OSError:
        return None
    return dirs, size, written, gog


def _on(path, device) -> bool:
    try:
        return os.lstat(path).st_dev == device
    except OSError:
        return False


def look(top, check=lambda: None) -> dict:
    """The tree below TOP: {"path", "bytes", "written", "gog", "sub": [...]} with everything below counted in, and "closed": the folders
    nobody may read. CHECK() is asked for every few hundred folders and stops it by raising."""
    root = {"path": str(top), "bytes": 0, "written": 0.0, "gog": False, "sub": [], "closed": []}
    own = os.stat(top).st_dev
    level, levels = [root], []
    with ThreadPoolExecutor(8) as pool:                     # waiting for the disk, not computing
        while level:
            levels.append(level)
            below = []
            for start in range(0, len(level), SLICE):
                check()
                part = level[start:start + SLICE]
                for node, seen in zip(part, pool.map(lambda node: _entries(node["path"]), part)):
                    if seen is None:
                        root["closed"].append(node["path"])
                        continue
                    dirs, node["bytes"], node["written"], node["gog"] = seen
                    if os.name != "nt":                     # another drive is mounted there (on Windows that is a link, left out already)
                        dirs = [path for path in dirs if _on(path, own)]
                    node["sub"] = [{"path": path, "bytes": 0, "written": 0.0, "gog": False, "sub": []} for path in dirs]
                    below += node["sub"]
            level = below
    for level in reversed(levels):                          # from the bottom up, each folder into the one above it
        for node in level:
            node["bytes"] += sum(sub["bytes"] for sub in node["sub"])
            node["written"] = max([node["written"], *(sub["written"] for sub in node["sub"])])
    return root


def _what(node, above, depth, work) -> str:
    """What NODE is, or "" when that is to be decided below it."""
    path = Path(node["path"])
    name, key = path.name.lower(), os.path.normcase(str(path))
    if depth == 1 and name in ("windows", "windows.old", "$windows.~bt", "programdata", "recovery", "system volume information"):
        return "Windows" if name != "programdata" else "program"
    if node["gog"] or path.parent.name.lower() == "common" and path.parent.parent.name.lower() == "steamapps":
        return "game"
    if any(key.startswith(folder + os.sep) for folder in work):
        return "work folder"
    if "backup" in name:
        return "backup"
    if depth == 2 and path.parent.name.lower().startswith("program files"):
        return "program"
    return above


def rows(root, work=(), least=GIB) -> list:
    """[{path, bytes, written, what}], each byte in one row: a folder is split up as long as a folder in it has LEAST bytes. What is
    left over beside those stays with the folder itself."""
    work, out = [os.path.normcase(os.path.normpath(str(path))) for path in work], []

    def split(node, above, depth):
        what = _what(node, above, depth, work)
        large = [sub for sub in node["sub"] if sub["bytes"] >= least and
                 (what in ("", "program") or any(folder.startswith(os.path.normcase(sub["path"])) for folder in work))]
        if what in WHOLE or not large or what == "work folder" or what == "program" and depth > 1 or what == "backup":
            large = []
        rest = node["bytes"] - sum(sub["bytes"] for sub in large)
        for sub in large:
            split(sub, what, depth + 1)
        if rest >= least or rest and not large:
            out.append({"path": node["path"], "bytes": rest, "written": node["written"], "what": what or "unknown", "part": bool(large)})
        elif rest:
            small[0] += rest
    small = [0]
    split(root, "", 0)
    if small[0]:
        out.append({"path": root["path"], "bytes": small[0], "written": root["written"], "what": "small things", "part": True})
    return sorted(out, key=lambda row: -row["bytes"])


def tell(root, found, used, total, now=None) -> str:
    """The report as text."""
    now = time.time() if now is None else now

    def size(amount):
        return "{:,.1f} GiB".format(amount / GIB) if amount >= GIB / 10 or not amount else "{:,} bytes".format(amount)
    lines = ["# What is on {}".format(root["path"]), "",
             "{} of {} used. Only looked at: names and sizes, nothing was changed. Sizes are the length of the files; one with "
             "several names counts under each, and a compressed one takes less.".format(size(used), size(total)), ""]
    kinds = {}
    for row in found:
        kinds.setdefault(row["what"], []).append(row)
    lines += ["- {}: {}".format(kind, size(sum(row["bytes"] for row in kinds[kind])))
              for kind in sorted(kinds, key=lambda kind: -sum(row["bytes"] for row in kinds[kind]))]
    missing = used - root["bytes"]
    if missing > 0:
        lines.append("- not explained by any folder: {} (Windows' own files, other people's folders, restore points)".format(size(missing)))
    if root["closed"]:
        lines.append("- {} folder(s) could not be read; the first: {}".format(len(root["closed"]), root["closed"][0]))
    for kind in [*ORDER, *(kind for kind in kinds if kind not in ORDER)]:
        if kind in kinds:
            lines += ["", "## {}".format(kind.capitalize()), ""]
            lines += ["- {}  {}{}, last written {}".format(size(row["bytes"]), row["path"], " (the rest of it)" if row["part"] else "",
                                                          "{:.0f} days ago".format(max(0, now - row["written"]) / 86400) if row["written"] else "never")
                      for row in kinds[kind]]
    return "\n".join(lines) + "\n"
