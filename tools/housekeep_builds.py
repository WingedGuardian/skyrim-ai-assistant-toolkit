"""Old compiler output: a project's newest builds stay ready to compile, older ones lose what the compiler and vcpkg work with.

Measured on one machine on 2026-12-27: nine builds of one project held 167 GiB, nearly all of it object files,
precompiled headers and vcpkg's own build folders, of builds nobody would open again.

WHAT GOES, permanently (a Recycle Bin holds less than one such cleanup, and frees nothing):
- object files, precompiled headers and the compiler's bookkeeping (OBJECTS) inside a folder the generator made for a
  target: `CMakeFiles/`, or `<target>.dir/` beside `<target>.vcxproj`. Where Ninja keeps a log, only objects it made;
- vcpkg's workshop: `vcpkg/blds` and `vcpkg/pkgs` in the folder this build's cache names as VCPKG_INSTALLED_DIR, unless
  another build names that folder too.
One of the newest `keep_newest` of its project loses only the workshop, without the libraries' sources and .pdb files in it,
which a debugger shows. vcpkg does not look at the rest again once a library is installed (tried on 2026-12-27: configuring and
compiling again took 3.3 s without it and 3.2 s with it, and nothing was built anew), and in one new build it was 10 of 29 GiB.
- the packages vcpkg installed for it (`libraries` = "delete"; "report" only lists them): housekeep_libraries.py, which looks at
  every byte first, writes down what goes and can bring it back. Never a folder another build names.
Everything else stays: sources, programs, DLLs, libraries the build made, symbols, logs and the CMake cache.

WHICH BUILD keeps all of it, whatever else is true:
- one written to within `idle_hours`; every compile writes. Reading does not count: a search, a backup or a look at sizes
  reads every file (2026-12-30: one `du` made nine finished builds look used for two more days). The caller may ask for a
  shorter time while a build's drive is nearly full (`hours`, see housekeep_daily.py);
  One of the newest goes like an old one, its libraries too, only while its drive is short of space (`short`), after
  `newest_idle_hours`, and after everything of the older builds;
- one that is pinned (.housekeep-keep in it or in its package folder, or anywhere above either), or that
  the caller's rules protect;
- one that another build's CMake or Ninja files name, or whose program or DLL is installed;
- one whose source folder is gone, or is the build folder itself;
- one that cannot be read, or whose git repository does not answer. What is unclear stays.

Not seen, so it has to be pinned: a build whose object files somebody only reads for longer than the wait, as a debugger does
with /DEBUG:FASTLINK symbols and an editor with precompiled headers or C++ modules; a build whose object files are used by a project that is not built with CMake, that names
them only in a Visual Studio project file or by a relative path, or that lies outside the configured roots.
Nothing is deleted unless `mode` is "delete"; the default only reports.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def _beside(name):
    """The module NAME from this folder. The background run starts with `python -I`, which does not look here by itself."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


housekeep_delete = _beside("housekeep_delete")              # first: the other one imports it
housekeep_libraries = _beside("housekeep_libraries")

DEFAULTS = {"mode": "report", "libraries": "report", "roots": [], "keep_newest": 2, "idle_hours": 48, "low_space_idle_hours": 6, "newest_idle_hours": 24,
            "installed": [], "no_builds_in": []}
PIN = ".housekeep-keep"
OBJECTS = {".obj", ".o", ".pch", ".gch", ".ifc", ".ilk", ".iobj", ".ipdb", ".tlog", ".idb"}
NEVER = {".ess", ".skse", ".esp", ".esm", ".esl", ".bsa", ".ba2"}
SKIPPED_DIRS = {".git", "node_modules", "$recycle.bin", "buildtrees"}      # buildtrees: vcpkg's own workshop
EXPANDED = os.name == "nt"                      # what needs a file nobody can replace meanwhile (housekeep_delete.py): elsewhere it is only listed
CHECK_EVERY = 200                               # files deleted between two questions whether to stop
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
REPARSE_POINT = 0x400


def open_to_read(path):
    """Housekeep puts one here that leaves no trace: its own look must not make a folder seem in use."""
    return open(path, "rb")


def _text(path) -> str:
    with open_to_read(path) as stream:
        return stream.read().decode("utf-8", "replace")


def _key(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _inside(path, folder) -> bool:
    return _key(path).startswith(_key(folder) + os.sep)


def _is_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


def _entries(folder):
    """([subfolder], [(file name, its stat)]) of one folder, links left out. The folder listing itself holds what is
    needed here on Windows, so this asks the disk once per folder and not once per file."""
    dirs, files = [], []
    with os.scandir(folder) as listing:
        for entry in listing:
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:                       # one file that vanished; the rest of the folder is still there
                continue
            if _is_link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                dirs.append(entry.path)
            else:
                files.append((entry.name, info))
    return dirs, files


def _in_slices(pool, look, level, size=256):
    """LOOK at each of LEVEL, a slice at a time. The brake counts the disk operations of every thread but can only hold the
    main one: with everything handed out at once the pool would work through a hundred thousand folders unheld."""
    for start in range(0, len(level), size):
        yield from pool.map(look, level[start:start + size])


def _vcpkg_filled(folder) -> bool:
    return os.path.isfile(os.path.join(folder, "vcpkg", "status"))


def is_there(folder) -> bool:
    """FOLDER exists, or nobody can tell: only a folder that is certainly gone counts as gone."""
    try:
        return stat.S_ISDIR(os.stat(folder).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def find(roots, check=lambda: None, closed=None) -> list:
    """[(build folder, root)]: every folder below ROOTS that holds a CMakeCache.txt, each once. Not searched inside one, nor
    where vcpkg installs: it builds small CMake projects of its own there, which name the build they serve. CHECK() is
    asked at every folder, from several threads, and stops the search by raising. CLOSED, a list, gets the folders that are there and
    could not be read: a build in one of them is not found."""
    found = {}

    def look(item):
        folder, root = item
        check()
        try:
            dirs, files = _entries(folder)
        except (FileNotFoundError, NotADirectoryError):     # it vanished
            return []
        except OSError:
            if closed is not None:
                closed.append(str(folder))
            return []
        if any(name == "CMakeCache.txt" for name, _ in files):
            found[_key(folder)] = (Path(folder), Path(root))
            return []
        return [(d, root) for d in dirs if os.path.basename(d).lower() not in SKIPPED_DIRS and not _vcpkg_filled(d)]
    real = {_key(os.path.realpath(root)): os.path.realpath(root) for root in roots if is_there(root)}
    level = [(root, root) for key, root in real.items() if not any(_inside(root, other) for other in real.values())]
    with ThreadPoolExecutor(8) as pool:                     # waiting for the disk, not computing
        while level:
            level = [item for more in _in_slices(pool, look, level) for item in more]
    return [found[key] for key in sorted(found)]


def among(cmake, vcpkg, roots) -> list:
    """What find() would give, from a walk that went everywhere and noted the folders with a CMakeCache.txt (CMAKE) and
    vcpkg's folders with a list of what is installed (VCPKG)."""
    real = {_key(os.path.realpath(root)): os.path.realpath(root) for root in roots if os.path.isdir(root)}
    filled, found = {_key(os.path.dirname(os.path.realpath(folder))) for folder in vcpkg}, {}
    for folder in sorted((os.path.realpath(folder) for folder in cmake), key=len):          # an outer one before what is in it
        root = next((r for r in sorted(real.values(), key=len) if _key(r) == _key(folder) or _inside(folder, r)), None)
        if root is None or not os.path.isfile(os.path.join(folder, "CMakeCache.txt")):
            continue
        above = [Path(folder), *Path(folder).parents]
        above = above[:next(i for i, path in enumerate(above) if _key(path) == _key(root))]
        if any(_key(path) in found or _key(path) in filled or path.name.lower() in SKIPPED_DIRS for path in above) or _key(root) in found:
            continue
        found[_key(folder)] = (Path(folder), Path(root))
    return [found[key] for key in sorted(found)]


def _git(folder, *args):
    """Git's answer, or None. Raises OSError when FOLDER is in a repository and git does not answer about it."""
    try:
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, timeout=60, **NO_WINDOW)
        if done.returncode == 0:
            return done.stdout.decode("utf-8", "surrogateescape")
    except (OSError, subprocess.SubprocessError):
        pass
    if any((above / ".git").exists() for above in [Path(folder), *Path(folder).parents]):
        raise OSError("its git repository does not answer")
    return None


def _cached(text, name) -> str:
    match = re.search(r"^{}:\w+=(.*)$".format(name), text, re.M)
    return match.group(1).strip() if match else ""


def _names(text, folder) -> bool:
    """TEXT names FOLDER or something in it, not a neighbour that only starts the same."""
    path = re.escape(str(folder).replace("\\", "/").lower())
    return re.search(path + r"(?![\w.-])", text) is not None


def _logged_by_ninja(build):
    """The files Ninja made in BUILD, by its own log; None where it keeps none. An object it does not know was put there by
    somebody, or is no object at all: 3D models end in .obj too."""
    path = build / ".ninja_log"
    if not path.is_file():
        return None
    rows = (line.split("\t") for line in _text(path).splitlines()[1:])
    return {_key(os.path.join(build, row[3])) for row in rows if len(row) > 3}


def _linked_on_purpose(path, info) -> bool:
    """Read-only and with a second name: housekeep linked it to another copy. Deleting one name frees nothing."""
    return not info.st_mode & stat.S_IWRITE and os.lstat(path).st_nlink > 1


def _study(build, root, check=lambda: None) -> dict:
    """What the rules ask of one build. Raises OSError when any of it cannot be read."""
    cache = _text(build / "CMakeCache.txt")
    source, name = _cached(cache, "CMAKE_HOME_DIRECTORY"), _cached(cache, "CMAKE_PROJECT_NAME")
    out = {"path": build, "root": root, "newest": 0.0, "products": [], "files": [], "pinned": False,
           "folders": [build], "source": source, "packages": None}
    common = _git(build.parent, "rev-parse", "--path-format=absolute", "--git-common-dir")
    where = os.path.realpath(common.strip()) if common else os.path.realpath(source or str(build))
    out["project"] = "{}|{}".format(_key(where), name)
    out["workshop"], out["library_bytes"], out["size"] = [], 0, 0
    packages = _cached(cache, "VCPKG_INSTALLED_DIR") or _cached(cache, "_VCPKG_INSTALLED_DIR")
    if packages:
        packages = Path(os.path.normpath(packages))
        if _inside(packages, root) and _key(packages) != _key(build) and _vcpkg_filled(packages) \
                and _key(os.path.realpath(packages)) == _key(packages):         # not through a link to somebody else's
            out["workshop"] = [packages / "vcpkg" / name for name in ("blds", "pkgs")]
            out["folders"] += [] if _inside(packages, build) else [packages]
            out["packages"] = packages
    logged = _logged_by_ninja(build)
    waiting, seen = [(str(folder), False) for folder in out["folders"]], set()
    while waiting:
        folder, made = waiting.pop()
        if _key(folder) in seen:
            continue
        seen.add(_key(folder))
        check()
        dirs, files = _entries(folder)
        vcpkgs = any(_key(folder) == _key(shop) or _inside(folder, shop) for shop in out["workshop"])
        names = {file.lower() for file, _ in files}
        if ".git" in names or any(os.path.basename(d).lower() == ".git" for d in dirs):
            out["pinned"] = out["pinned"] or PIN in names   # a checkout inside the build: its files are somebody's
            continue
        for sub in dirs:
            base = os.path.basename(sub).lower()
            waiting.append((sub, made or base == "cmakefiles" or
                            base.endswith(".dir") and base[:-4] + ".vcxproj" in names))
        for file, info in files:
            path, ext = os.path.join(folder, file), os.path.splitext(file)[1].lower()
            out["newest"] = max(out["newest"], info.st_mtime)
            out["size"] += info.st_size
            if out["packages"] and not vcpkgs and _inside(path, out["packages"]):
                out["library_bytes"] += info.st_size
            if file.lower() == PIN:
                out["pinned"] = True
            elif vcpkgs or made:
                if not vcpkgs and logged is not None and ext in (".obj", ".o") and _key(path) not in logged:
                    continue
                if ext not in NEVER and (vcpkgs or ext in OBJECTS) and not _linked_on_purpose(path, info):
                    out["files"].append([path, info.st_size, info.st_mtime_ns])
            elif ext in (".dll", ".exe"):
                out["products"].append((path, info.st_size))
    for folder in out["folders"]:
        tracked = _git(folder, "ls-files", "-z", "--", ".")
        if tracked:
            kept = {_key(os.path.join(folder, n)) for n in tracked.split("\0") if n}
            out["files"] = [f for f in out["files"] if _key(f[0]) not in kept]
    return out


def _config_texts(build):
    """The text of the build's own CMake and Ninja files, as paths are compared: small letters, forward slashes."""
    for path in [build / "CMakeCache.txt", build / "build.ninja", *(build / "CMakeFiles").glob("impl-*.ninja")]:
        if path.is_file():
            yield _text(path).replace("$:", ":").replace("$ ", " ") \
                .replace("\\", "/").lower()


def _sha(path) -> str:
    digest = hashlib.sha256()
    with open_to_read(path) as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _installed(folders, closed=None) -> dict:
    """{(name, size): [path]} of the files directly in the folders where built things are installed. CLOSED gets those nobody can read."""
    found = {}
    for folder in folders:
        try:
            files = _entries(folder)[1] if is_there(folder) else ()
        except OSError:
            if closed is None:
                raise
            closed.append(str(folder))
            files = ()
        for name, info in files:
            found.setdefault((name.lower(), info.st_size), []).append(os.path.join(folder, name))
    return found


def _pinned_above(build) -> bool:
    return any((folder / PIN).exists() for folder in (build, *build.parents))


def _built_with(path, build) -> bool:
    """PATH is in vcpkg's workshop and nothing a debugger shows: not a .pdb, nor a library's sources (blds/<port>/src)."""
    shop = next((shop for shop in build["workshop"] if _inside(path, shop)), None)
    if shop is None or path.lower().endswith(".pdb"):
        return False
    parts = _key(path)[len(_key(shop)) + 1:].split(os.sep)
    return not (shop.name == "blds" and len(parts) > 2 and parts[1] == "src")


def _why_kept(build, cfg, protected, now, live, newest=False, spare=False) -> str:
    """NEWEST: one that is still in use, of which only vcpkg's workshop may go. Little free space does not shorten its time.
    SPARE: one of the newest that goes for lack of room, never before its own day of rest."""
    hours = cfg["hours"](str(build["root"])) if "hours" in cfg and not newest else cfg["idle_hours"]       # asked anew before each build
    hours = max(hours, cfg["newest_idle_hours"]) if spare else hours
    if now - build["newest"] < hours * 3600:
        return "written to within {:g} hours".format(hours)
    if build["pinned"] or any(_pinned_above(folder) for folder in build["folders"]):
        return "pinned ({})".format(PIN)
    source = build["source"]
    if not source or not (Path(source) / "CMakeLists.txt").is_file():
        return "its source folder is gone, so it cannot be made again"
    if _key(source) == _key(build["path"]) or _inside(source, build["path"]):
        return "it is built inside its own source folder"
    why = next(filter(None, (protected(str(path)) for path in [*build["folders"], *(f[0] for f in build["files"])])), "")
    if why:
        return "protected ({})".format(why)
    for path, size in build["products"]:
        for there in live.get((os.path.basename(path).lower(), size), ()):
            if _sha(path) == _sha(there):
                return "its {} is installed".format(os.path.basename(path))
    return ""


def plan(cfg, protected=lambda path: "", now=None, check=lambda: None, places=None) -> dict:
    """{"clean": [{path, bytes, files, newest: only vcpkg's workshop goes}], "libraries": [{path, bytes, folder}], "kept": [{path, bytes, why}]}.
    "blocked": why nothing at all may go, or "". `bytes`: what CMake and vcpkg make again. The libraries are candidates: their bytes are compared right before they go.
    PROTECTED(path) gives a reason to keep a build because of one of its folders or files, or "". CHECK() stops it by raising.
    PLACES: the builds, when they are known (among()); otherwise it searches for them, as apply() always does."""
    cfg, now, closed = dict(DEFAULTS, **cfg), time.time() if now is None else now, []
    places = find(cfg["roots"], check, closed) if places is None else places
    live = _installed(cfg["installed"], closed)
    unknown = _could_hold_builds(closed, cfg)

    def study(item):
        path, root = item
        try:
            return _study(path, root, check)
        except OSError as error:
            return {"path": path, "files": [], "folders": [path], "newest": now, "unread": str(error)}
    with ThreadPoolExecutor(4) as pool:
        builds = list(_in_slices(pool, study, places, 8))
    for build in builds:                                    # one text at a time: a Ninja file can be tens of megabytes
        try:
            for text in _config_texts(build["path"]):
                for other in builds:
                    if other is build:
                        continue
                    if _names(text, other["path"]):
                        other.setdefault("user", build["path"])
                    if other.get("packages") and _names(text, other["packages"]):
                        other["files"] = [f for f in other["files"] if not _inside(f[0], other["packages"])]
                        other["shared"] = True
        except OSError as error:                            # whom it uses is not known: then nobody loses anything
            why = unknown or "{} could not be read ({})".format(build["path"], error)
            return {"clean": [], "libraries": [], "blocked": why,
                    "kept": [{"path": str(b["path"]), "bytes": sum(f[1] for f in b["files"]), "why": why} for b in builds]}
    rank, out = {}, {"clean": [], "libraries": [], "kept": []}
    for build in sorted(builds, key=lambda b: -b["newest"]):
        whole = 0
        if "unread" in build:
            why = "could not be read ({})".format(build["unread"])
        else:
            rank[build["project"]] = place = rank.get(build["project"], 0) + 1
            whole = sum(f[1] for f in build["files"])
            why, newest = "used by {}".format(build["user"]) if "user" in build else "", place <= cfg["keep_newest"]
            spare = newest and _spare(build, cfg)
            newest = newest and not spare
            if newest:
                build["files"] = [f for f in build["files"] if _built_with(f[0], build)]
                if not build["files"]:
                    why = "one of the newest {} of its project".format(cfg["keep_newest"])
            try:
                why = why or _why_kept(build, cfg, protected, now, live, newest, spare)
            except OSError as error:
                why = "could not be read ({})".format(error)
        row = {"path": str(build["path"]), "root": str(build.get("root", "")), "size": build.get("size", 0)}
        if "unread" not in build and spare:
            row["spare"] = True
        if why or unknown:
            out["kept"].append(dict(row, bytes=whole, why=why or unknown))
            continue
        if build["files"]:
            out["clean"].append(dict(row, bytes=sum(f[1] for f in build["files"]), files=build["files"], newest=newest))
        if build["library_bytes"] and not newest and "shared" not in build:
            out["libraries"].append(dict(row, folder=str(build["packages"]), bytes=build["library_bytes"]))
    out["blocked"] = unknown
    for name in ("clean", "libraries"):                     # one of the newest only when the older ones did not make room enough, oldest first
        spares = [row for row in out[name] if "spare" in row]
        out[name] = [row for row in out[name] if "spare" not in row] + spares[::-1]
    return out


def _could_hold_builds(closed, cfg) -> str:
    """Why nothing may go: a folder of CLOSED cannot be read, and a build in it could use any of them. The user can say that none is there."""
    known = [os.path.realpath(path) for path in cfg["no_builds_in"]]
    folder = next((path for path in sorted(closed) if not any(_key(path) == _key(top) or _inside(path, top) for top in known)), None)
    return "{} cannot be read, and something in it could use this build. If nothing does, name it in builds.no_builds_in in " \
        ".claude/housekeep.json".format(folder) if folder else ""


def _spare(build, cfg) -> bool:
    """One of the newest that goes nevertheless, because the drive has no room for the next build. _why_kept gives it its day of rest."""
    return EXPANDED and "short" in cfg and cfg["short"](str(build["root"]))


def _room_again(row, cfg) -> str:
    return "there is room enough again" if row.get("spare") and not cfg["short"](row["root"]) else ""


def stages(doc) -> list:
    """DOC in the order it is worked off: everything of the older builds, their libraries too, before anything of the newest ones."""
    return [dict(doc, clean=[row for row in doc["clean"] if bool(row.get("spare")) == spare],
                 libraries=[row for row in doc["libraries"] if bool(row.get("spare")) == spare]) for spare in (False, True)]


def apply(doc, cfg, protected=lambda path: "", now=None, stop=lambda: "", record=lambda row, done: None, check=lambda: None, gives_way=(),
          places=None) -> dict:
    """Delete what DOC (a plan) names, if a fresh look at each build still agrees -> {files, bytes, left: [(path, why)], "gave way"}.
    STOP is asked before each build and every CHECK_EVERY files; a reason ends the run there, also when it is gone a moment later. RECORD(row, [deleted paths])
    is called as each build is done; DOC says what a run that was killed in the middle of one had in hand.
    A GIVES_WAY error of CHECK or PROTECTED while it looks at one ends the run like STOP does. PLACES: the builds, when a search a moment ago found them.
    "blocked": why the fresh look lets nothing at all go, or ""."""
    done = {"files": 0, "bytes": 0, "left": [], "gave way": "", "blocked": ""}
    if dict(DEFAULTS, **cfg)["mode"] != "delete":
        done["left"] = [(row["path"], "deleting is not switched on") for row in doc["clean"]]
        return done
    settings, again = dict(DEFAULTS, **cfg), plan(cfg, protected, now, check, places)
    closed = []
    live = _installed(settings["installed"], closed)
    old = {row["path"]: row for row in again["clean"]}
    kept = {row["path"]: row["why"] for row in again["kept"]}
    ended = done["blocked"] = again["blocked"] or _could_hold_builds(closed, settings)      # the first reason to stop holds for the rest of the run
    for row in doc["clean"]:
        ended = ended or stop()
        why = ended or kept.get(row["path"], "" if row["path"] in old else "no longer an old build")
        mine = old.get(row["path"], {})
        if not why and (mine.get("newest") and not row.get("newest") or mine.get("spare") and not row.get("spare")):
            why = "it counts as one of the newest by now"
        why = why or _room_again(mine, settings)
        if not why:                                         # once more, just before: a build may have started meanwhile
            try:
                build = _study(Path(row["path"]), Path(mine["root"]), check)
                if row.get("newest"):                       # the rules are asked about what may go, as for the list
                    build["files"] = [f for f in build["files"] if _built_with(f[0], build)]
                why = _why_kept(build, settings, protected, time.time() if now is None else now, live, mine["newest"], mine.get("spare"))
            except (OSError, KeyError) as error:
                why = "could not be read ({})".format(error)
            except gives_way as error:
                why = done["gave way"] = str(error)
        if why:
            done["left"].append((row["path"], why))
            continue
        expected = {f[0] for f in mine["files"]}
        allowed, deleted = {f[0]: f for f in build["files"] if f[0] in expected}, []
        try:
            for number, (path, size, written) in enumerate(row["files"]):
                if number % CHECK_EVERY == 0:               # the first time after the study, which can take a while
                    ended = stop()
                    reason = ended or _room_again(mine, settings)
                    if reason:
                        done["left"].append((row["path"], reason))
                        break
                if _pinned_above(Path(path).parent):        # a mark in or above it, set since the build was studied
                    done["left"].append((row["path"], "pinned ({})".format(PIN)))
                    break
                if allowed.get(path) != [path, size, written]:
                    done["left"].append((path, housekeep_delete.NOT_PLANNED))
                    continue
                try:
                    housekeep_delete.delete(path, size, written)
                except OSError as error:
                    done["left"].append((path, str(error)))
                    continue
                deleted.append(path)
                done["files"] += 1
                done["bytes"] += size
        finally:
            record(row, deleted)
    return done


def clear_libraries(doc, cfg, archives, records, protected=lambda path: "", now=None, stop=lambda: "", record=lambda row, bytes: None,
                    check=lambda: None) -> dict:
    """Delete the libraries DOC (a plan) names, one build at a time, if ARCHIVES, vcpkg's store, holds every byte and a fresh look at all
    builds after that comparison still agrees -> {builds, bytes, left: [(folder, why)]}. RECORDS: the folder that says what went and can
    bring it back; what a run that was cut off left there is finished first, under the same rules. "blocked": as in apply()."""
    done, settings = {"builds": 0, "bytes": 0, "left": [], "blocked": ""}, dict(DEFAULTS, **cfg)
    if settings["mode"] != "delete" or settings["libraries"] != "delete" or not EXPANDED:
        done["left"] = [(row["folder"], "deleting libraries is not switched on" if EXPANDED else "only listed on this system")
                        for row in doc["libraries"]]
        return done
    roots, ended = [os.path.realpath(root) for root in settings["roots"]], stop()

    def tracked(folder):
        return bool(_git(os.path.dirname(folder), "ls-files", "-z", "--", folder))

    def remove(path, row):
        try:
            if tracked(housekeep_libraries.folder_of(path)):
                raise OSError("git tracks files in it")
        except OSError as error:
            done["left"].append((str(path), str(error)))
            return ""
        gone = housekeep_libraries.remove(path, stop, protected=protected, roots=roots, check=check)
        done["bytes"] += gone["bytes"]
        done["builds"] += bool(gone["files"])
        done["left"] += gone["left"]
        record(row, gone["bytes"])
        return gone["stopped"] if gone["ended"] else ""
    for path in [] if ended else housekeep_libraries.unfinished(records):
        ended = ended or remove(path, {"path": str(path)})
    for row in doc["libraries"]:
        ended = ended or stop()
        try:
            if ended:
                raise housekeep_libraries.Stays(ended)
            if archives is None:
                raise housekeep_libraries.Stays("vcpkg has no store of packages on this PC")
            proof = housekeep_libraries.prove(row["folder"], archives, check, protected)
            # Comparing 3 GiB takes a while. Which builds there are, who uses what, which are the newest, marks and writing: as it is now.
            fresh = plan(cfg, protected, now, check)
            mine = next((new for new in fresh["libraries"] if (new["folder"], new["path"]) == (row["folder"], row["path"])), None)
            ended = done["blocked"] = fresh["blocked"]
            if ended:
                raise housekeep_libraries.Stays(ended)
            if mine is None or mine.get("spare") and not row.get("spare"):
                raise housekeep_libraries.Stays("it is in use again, one of the newest, or marked to be kept")
            ended = stop()
            if ended:
                raise housekeep_libraries.Stays(ended)
            if tracked(row["folder"]):
                raise housekeep_libraries.Stays("git tracks files in it")
            enough = _room_again(mine, settings)            # the look at all builds can take minutes
            if enough:
                raise housekeep_libraries.Stays(enough)
            ended = remove(housekeep_libraries.set_aside(proof, records), row)
        except (housekeep_libraries.Stays, OSError) as error:
            done["left"].append((row["folder"], str(error)))
    return done
