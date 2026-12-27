"""Old compiler output: a project keeps its newest builds whole, older ones lose what the compiler makes again.

Measured on one machine on 2026-12-27: nine builds of one project held 167 GiB, most of it object files, precompiled
headers and downloaded libraries of builds nobody would open again. None of it was the only copy of anything.

A build folder is one that CMake made (it holds CMakeCache.txt). It is left whole while it is
- one of the newest `keep_newest` of its project (same repository, same CMake project name),
- written to within `idle_hours`,
- pinned (.housekeep-keep in it or in a folder above it, up to the configured root) or protected by the caller's rule,
- used by another build (its path stands in that build's CMake or Ninja files),
- behind something installed (one of its DLLs is, byte for byte, in an `installed` folder), or
- a library build: it made no program or DLL, so its .lib files may be what it was made for.

Of the others only files that the compiler, CMake or vcpkg make again are deleted, permanently: a Recycle Bin holds
less than one such cleanup and frees nothing. Programs, DLLs, symbols, logs, CMakeCache.txt, sources, saves and plugins
stay, as does anything git tracks. Nothing is deleted unless `mode` is "delete"; the default only reports.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULTS = {"mode": "report", "roots": [], "keep_newest": 2, "idle_hours": 48, "installed": []}
PIN = ".housekeep-keep"
MADE = {".obj", ".pch", ".lib", ".ifc", ".o", ".a", ".ilk", ".iobj", ".ipdb", ".tlog", ".idb"}
MADE_DIRS = {"cmakefiles", "vcpkg_installed"}                   # everything in them, but for KEPT below
KEPT = {".dll", ".exe", ".pdb", ".log"}                         # of the project itself; vcpkg brings its own again
NEVER = {".ess", ".skse", ".esp", ".esm", ".esl", ".bsa", ".ba2"}
RECORDS = {"cmakecache.txt", "build.ninja", "compile_commands.json", PIN}
SKIPPED_DIRS = {".git", "node_modules", "$recycle.bin"}
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
REPARSE_POINT = 0x400


def _is_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


def _entries(folder):
    """([subfolder], [(file name, its stat)]) of one folder, links left out. The folder listing itself holds what is
    needed here on Windows, so this asks the disk once per folder and not once per file."""
    dirs, files = [], []
    with os.scandir(folder) as listing:
        for entry in listing:
            info = entry.stat(follow_symlinks=False)
            if _is_link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                dirs.append(entry.path)
            else:
                files.append((entry.name, info))
    return dirs, files


def _walk(top):
    """(folder, [(file name, its stat)]) below TOP. What cannot be read raises: a half-seen build is no proof."""
    waiting = [str(top)]
    while waiting:
        folder = waiting.pop()
        dirs, files = _entries(folder)
        waiting += dirs
        yield folder, files


def _git(folder, *args):
    try:
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, timeout=60, **NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def find(roots) -> list:
    """The CMake build folders below ROOTS. Presets below one `build` folder (build/release beside build/vcpkg_installed)
    are one build: that folder."""
    found = {}

    def look(item):
        folder, root = item
        try:
            dirs, files = _entries(folder)
        except OSError:                                     # a folder that vanished or is closed to us holds no build
            return []
        if any(name == "CMakeCache.txt" for name, _ in files):
            path = Path(folder)
            if path.parent.name.lower() in ("build", "b") and path.parent != Path(root):
                path = path.parent
            found[os.path.normcase(str(path))] = (path, Path(root))
            return []
        return [(d, root) for d in dirs if os.path.basename(d).lower() not in SKIPPED_DIRS]
    level = [(str(root), root) for root in roots if os.path.isdir(root)]
    with ThreadPoolExecutor(8) as pool:                     # waiting for the disk, not computing
        while level:
            level = [item for more in pool.map(look, level, chunksize=64) for item in more]
    paths = sorted(found.items())
    return [value for key, value in paths if not any(key.startswith(other + os.sep) for other, _ in paths)]


def _config_text(build) -> str:
    text = []
    for folder in [build, *(p for p in build.iterdir() if p.is_dir() and not _is_link(p.lstat()))]:
        for name in ("CMakeCache.txt", "build.ninja", "CMakeUserPresets.json"):
            if (folder / name).is_file():
                text.append((folder / name).read_text(encoding="utf-8", errors="replace"))
    return "\n".join(text)


def _project(build, text) -> str:
    """Builds with the same answer are builds of the same thing: one repository, whichever worktree, and one CMake name."""
    name = re.search(r"^CMAKE_PROJECT_NAME:\w+=(.*)$", text, re.M)
    common = _git(build.parent, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return "{}|{}".format(os.path.normcase(os.path.realpath(common.strip())) if common else "",
                          name.group(1).strip() if name else "")


def _goes(build, folder, name) -> bool:
    parts = [part.lower() for part in Path(os.path.relpath(folder, build)).parts]
    ext, low = os.path.splitext(name)[1].lower(), name.lower()
    if ext in NEVER or low in RECORDS:
        return False
    if ext in KEPT and "vcpkg_installed" not in parts:
        return False
    return ext in MADE or any(part in MADE_DIRS for part in parts)


def _look(build) -> dict:
    """Everything the rules ask of one build: its newest write, its own programs and DLLs, and the files that may go."""
    newest, products, files = 0.0, [], []
    for folder, names in _walk(build):
        parts = {part.lower() for part in Path(os.path.relpath(folder, build)).parts}
        for name, info in names:
            path = os.path.join(folder, name)
            newest = max(newest, info.st_mtime)
            if os.path.splitext(name)[1].lower() in (".dll", ".exe") and not parts & (MADE_DIRS | {"_deps"}):
                products.append((path, info.st_size))
            if _goes(build, folder, name):
                files.append([path, info.st_size, info.st_mtime_ns])
    tracked = _git(build, "ls-files", "-z", "--full-name", "--", ".")
    if tracked:
        top = (_git(build, "rev-parse", "--show-toplevel") or "").strip()
        names = {os.path.normcase(os.path.normpath(os.path.join(top, n))) for n in tracked.split("\0") if n}
        files = [f for f in files if os.path.normcase(os.path.normpath(f[0])) not in names]
    return {"newest": newest, "products": products, "files": files}


def _sha(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _installed(folders) -> dict:
    """{(name, size): [path]} of the files directly in the folders where built things are installed."""
    found = {}
    for folder in folders:
        for entry in os.scandir(folder) if os.path.isdir(folder) else ():
            if entry.is_file():
                found.setdefault((entry.name.lower(), entry.stat().st_size), []).append(entry.path)
    return found


def _pinned(build, root) -> bool:
    folder = build
    while True:
        if (folder / PIN).exists():
            return True
        if folder == root or folder == folder.parent:
            return False
        folder = folder.parent


def _uses(text, build) -> bool:
    text = text.lower().replace("$:", ":").replace("\\", "/")
    return str(build).lower().replace("\\", "/") + "/" in text


def plan(cfg, protected=lambda path: "", now=None) -> dict:
    """{"clean": [{path, bytes, files}], "kept": [{path, bytes, why}]}. `bytes`: what the compiler makes again."""
    cfg, now = dict(DEFAULTS, **cfg), time.time() if now is None else now

    def study(item):
        path, root = item
        try:
            text = _config_text(path)
            return dict(_look(path), path=path, root=root, text=text, project=_project(path, text))
        except OSError as error:
            return {"path": path, "files": [], "newest": now, "why": "could not be read ({})".format(error)}
    with ThreadPoolExecutor(8) as pool:
        builds = list(pool.map(study, find(cfg["roots"])))
    live, rank = _installed(cfg["installed"]), {}
    out = {"clean": [], "kept": []}
    for build in sorted(builds, key=lambda b: -b["newest"]):
        why = build.get("why") or _why_kept(build, builds, cfg, protected, now, live)
        if "project" in build:
            rank[build["project"]] = place = rank.get(build["project"], 0) + 1
            if not why and place <= cfg["keep_newest"]:
                why = "one of the newest {} of its project".format(cfg["keep_newest"])
        row = {"path": str(build["path"]), "bytes": sum(f[1] for f in build["files"])}
        if why:
            out["kept"].append(dict(row, why=why))
        elif build["files"]:
            out["clean"].append(dict(row, files=build["files"]))
    return out


def _why_kept(build, builds, cfg, protected, now, live) -> str:
    if now - build["newest"] < cfg["idle_hours"] * 3600:
        return "written to within {} hours".format(cfg["idle_hours"])
    if _pinned(build["path"], build["root"]):
        return "pinned ({})".format(PIN)
    why = protected(build["path"])
    if why:
        return "protected ({})".format(why)
    if not build["products"]:
        return "makes no program or DLL: its libraries may be what it is for"
    for other in builds:
        if other is not build and "text" in other and _uses(other["text"], build["path"]):
            return "used by {}".format(other["path"])
    for path, size in build["products"]:
        for there in live.get((os.path.basename(path).lower(), size), ()):
            if _sha(path) == _sha(there):
                return "its {} is installed".format(os.path.basename(path))
    return ""


def apply(doc, cfg, protected=lambda path: "", now=None, stop=lambda: "") -> dict:
    """Delete what DOC (a plan) names, if a fresh look at each build still agrees -> {files, bytes, left: [(path, why)]}.
    `stop` is asked before each build; a reason ends the run there."""
    done = {"files": 0, "bytes": 0, "left": []}
    if dict(DEFAULTS, **cfg)["mode"] != "delete":
        done["left"] = [(row["path"], "deleting is not switched on") for row in doc["clean"]]
        return done
    again = plan(cfg, protected, now)
    fresh = {row["path"]: {f[0]: f for f in row["files"]} for row in again["clean"]}
    kept = {row["path"]: row["why"] for row in again["kept"]}
    for row in doc["clean"]:
        reason = stop()
        if reason:
            done["left"].append((row["path"], reason))
            continue
        if row["path"] not in fresh:
            done["left"].append((row["path"], kept.get(row["path"], "no longer an old build")))
            continue
        for path, size, written in row["files"]:
            if fresh[row["path"]].get(path) != [path, size, written]:
                done["left"].append((path, "not what was planned"))
                continue
            try:
                os.unlink(path)
            except OSError as error:
                done["left"].append((path, str(error)))
                continue
            done["files"] += 1
            done["bytes"] += size
    return done
