"""The libraries vcpkg installed for a build nobody opens any more: about 3 GiB each on one PC, 42 packages in 25 builds.

vcpkg keeps a zip of every package it ever built in a store of its own and unpacks it from there for the next build. So an old
build's copy can go when, and only when, that store holds every byte of it. That is looked at, not concluded from a name or a
fingerprint: somebody may have patched a header in the installed folder, or put a library of their own beside the others.

THE ORDER, so that a build is never left with half its libraries:
1. prove(): every file is the same, byte for byte, as in the store; nothing else is there but vcpkg's own lists; and no rule of the
   caller protects one of them. Otherwise everything stays.
2. set_aside(): a record is written elsewhere (the lists, and the digest and store file of everything), then the folder gets
   another name. Windows refuses that while a program has something in it open. vcpkg sees that nothing is installed and unpacks it anew
   when the build is wanted again. It would not if its list of what is installed were still there.
3. remove(): the renamed folder is deleted, once the store was found to hold all of it still, and each file only if it has the
   content that was compared. Anything there that is not in the record stops it. unfinished() names what a run
   that was cut off left behind. One small file comes back under the old name: LOOKED_UP.
restore() makes the very same folder again from the record and the store, also when the project needs other libraries by now.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import stat
import time
import uuid
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from pathlib import Path

import housekeep_delete

PIN = ".housekeep-keep"
ASIDE = ".housekeep-"
REPARSE_POINT = 0x400
IN_THE_ZIP_ONLY = {"build_info", "control"}                 # vcpkg reads these from a package and does not install them
LISTS = re.compile(r"vcpkg/(status(-old)?|manifest-info\.json|compiler-file-hash-cache\.json|vcpkg-lock\.json|vcpkg-running\.lock|"
                   r"updates/\d+|info/[^/]+\.list)", re.I)
# Where the registry of the project's ports stood when vcpkg last asked. Without it vcpkg asks again, and then no build works offline,
# although the store holds everything (measured with vcpkg 2026-10-29).
LOOKED_UP = "vcpkg/vcpkg-lock.json"
BLOCK = 1 << 20
BAD_ZIP = (OSError, zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, KeyError)


def _from_outside(error) -> bool:
    """A reason of the caller to stop (a game began), which is a RuntimeError as well, and not one that zipfile raised."""
    return isinstance(error, RuntimeError) and type(error) not in (RuntimeError, NotImplementedError)


class Stays(Exception):
    """Why the folder stays as it is."""


class NotOurs(Stays):
    """It is none of housekeep's business, or no longer: nothing at all is done there."""


def open_to_read(path):
    """Housekeep puts one here that leaves no trace: its own look must not make a folder seem in use."""
    return open(path, "rb")


def store() -> Path | None:
    """vcpkg's store of packages on this PC, or None."""
    given = os.environ.get("VCPKG_DEFAULT_BINARY_CACHE")
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    path = Path(given) if given else Path(base) / "vcpkg" / "archives" if base else None
    return path if path and path.is_dir() else None


def _walk(folder, check):
    """({path within FOLDER: (path, stat)} of every file, [every folder within it]). A link, or something attached to a file or
    folder, anywhere: Stays."""
    found, folders, waiting = {}, [], [(str(folder), "")]
    while waiting:
        here, rel = waiting.pop()
        check()
        _nothing_attached(here)
        with os.scandir(here) as listing:
            for entry in listing:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
                    raise Stays("it holds a link: {}".format(entry.path))
                if stat.S_ISDIR(info.st_mode):
                    folders.append(rel + entry.name)
                    waiting.append((entry.path, rel + entry.name + "/"))
                else:
                    _nothing_attached(entry.path)
                    found[rel + entry.name] = (entry.path, info)
    return found, sorted(folders)


def _nothing_attached(path):
    if housekeep_delete.attached(path):
        raise Stays("something is attached to {}, and no comparison of contents shows it".format(path))


def _installed(folder, files):
    """{(package, triplet): fingerprint}, from vcpkg's list and the updates it has not worked into it yet."""
    texts = [name for name in sorted(files) if re.fullmatch(r"vcpkg/(status|updates/\d+)", name)]
    if "vcpkg/status" not in texts:
        raise Stays("vcpkg's list of what is installed is missing")
    out = {}
    for name in texts:
        for part in re.split(r"\r?\n\r?\n", Path(files[name][0]).read_text(encoding="utf-8")):
            row = dict(re.findall(r"^([A-Za-z-]+): (.*?)\r?$", part, re.M))
            if "Package" not in row or "Feature" in row:
                continue
            key, state = (row["Package"], row.get("Architecture", "")), row.get("Status", "")
            if state.endswith(" not-installed"):
                out.pop(key, None)
            elif state != "install ok installed":
                raise Stays("vcpkg has not finished installing {}".format(key[0]))
            else:
                out[key] = row.get("Abi", "")
    return out


def _same(path, stream, what):
    """The digest of the file at PATH, which must hold exactly what STREAM gives."""
    digest = hashlib.sha256()
    with open_to_read(path) as mine:
        while True:
            theirs, own = stream.read(BLOCK), mine.read(BLOCK)
            if theirs != own:
                raise Stays("{} is not the same in vcpkg's store".format(what))
            if not own:
                return digest.hexdigest()
            digest.update(own)


def _nothing_protected(folder, files, folders, protected):
    """PROTECTED(path) gives a reason to keep a file or folder. One is enough: the installation goes as a whole or not at all."""
    for name in ["", *folders, *files]:
        why = protected(os.path.join(folder, *name.split("/")) if name else str(folder))
        if why:
            raise Stays("{} is protected ({})".format(name or "the folder", why))


def prove(folder, archives, check=lambda: None, protected=lambda path: "") -> dict:
    """What set_aside() needs, once every byte of FOLDER was found in ARCHIVES, vcpkg's store, and PROTECTED() has nothing against any
    of it; Stays if not. CHECK() is asked at every file and stops it by raising."""
    folder = Path(folder)
    try:
        files, folders = _walk(folder, check)
        _nothing_protected(folder, files, folders, protected)
        info = os.lstat(folder)
        packages = _installed(folder, files)
        names, proven, zips = {name.lower(): name for name in files}, {}, {}
        for (package, triplet), abi in sorted(packages.items()):
            if not re.fullmatch(r"[0-9a-f]{64}", abi):
                raise Stays("vcpkg noted no fingerprint for {}".format(package))
            archive = Path(archives) / abi[:2] / (abi + ".zip")
            if not archive.is_file():
                raise Stays("{} is not in vcpkg's store".format(package))
            zips[abi] = str(archive)
            try:
                with zipfile.ZipFile(archive) as bundle:
                    for member in bundle.infolist():
                        if member.is_dir() or member.filename.lower() in IN_THE_ZIP_ONLY:
                            continue
                        check()
                        name = names.get("{}/{}".format(triplet, member.filename).lower())
                        if name is None:
                            raise Stays("{} of {} is missing".format(member.filename, package))
                        path, written = files[name]
                        with bundle.open(member) as stream:
                            digest = _same(path, stream, name)
                        proven[name] = [written.st_size, written.st_mtime_ns, digest, abi, member.filename]
            except BAD_ZIP as error:
                if _from_outside(error):
                    raise
                raise Stays("{} in vcpkg's store cannot be read ({})".format(package, error)) from error
        lists = {}
        for name in sorted(set(files) - set(proven)):
            if not LISTS.fullmatch(name):
                raise Stays("{} is not from vcpkg's store".format(name))
            path, written = files[name]
            data = Path(path).read_bytes()
            lists[name] = [written.st_size, written.st_mtime_ns, base64.b64encode(data).decode()]
            if len(data) != written.st_size:
                raise Stays("{} is being written".format(name))
    except OSError as error:
        raise Stays("it cannot be read ({})".format(error)) from error
    if not proven:
        raise Stays("no library is installed there")
    return {"folder": str(folder), "is": [info.st_dev, info.st_ino], "folders": folders, "files": proven, "lists": lists,
            "zips": zips}


def _planned(record):
    return {**{name: row[:2] for name, row in record["files"].items()}, **{name: row[:2] for name, row in record["lists"].items()}}


def _unchanged(folder, record):
    files, folders = _walk(folder, lambda: None)
    info = os.lstat(folder)
    if {name: [at.st_size, at.st_mtime_ns] for name, (_, at) in files.items()} != _planned(record) or folders != record["folders"] or \
            [info.st_dev, info.st_ino] != record["is"]:
        raise Stays("it was changed meanwhile")


NAME = re.compile(r"(?!.*(?:^|/)\.\.?(?:/|$))[^\\:*?\"<>|\x00-\x1f/]+(?:/[^\\:*?\"<>|\x00-\x1f/]+)*")


def _read(path) -> dict:
    """The record at PATH. Raises OSError when it is none of ours: nothing is deleted or written by what it says then."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            record = json.load(stream)
        folder, aside = Path(record["folder"]), Path(record["aside"])
        sound = folder.is_absolute() and re.fullmatch(re.escape(folder.name + ASIDE) + "[0-9a-f]{12}", aside.name) and \
            aside.parent == folder.parent and aside.name.endswith(Path(path).name[-20:-8]) and record["files"] and \
            all(NAME.fullmatch(name) for name in [*record["files"], *record["lists"], *record["folders"]]) and \
            all(LISTS.fullmatch(name) for name in record["lists"]) and not set(record["files"]) & set(record["lists"]) and \
            all(len(row) == 5 and row[3] in record["zips"] for row in record["files"].values()) and len(record["is"]) == 2
    except (*BAD_ZIP, ValueError, TypeError, AttributeError) as error:
        raise OSError("{} is no record of libraries ({})".format(path, error)) from error
    if not sound:
        raise OSError("{} is no record of libraries that this version can trust".format(path))
    return record


def _write(path, record) -> None:
    part = path.with_name(path.name + ".tmp")
    with open(part, "wb") as raw:
        with gzip.open(raw, "wt", encoding="utf-8") as stream:
            json.dump(record, stream)
        raw.flush()
        os.fsync(raw.fileno())
    os.replace(part, path)


def set_aside(proof, records) -> Path:
    """Write the record of PROOF into the folder RECORDS and give the libraries another name -> the record. Stays, and nothing has
    changed, when a file is no longer the one that was compared or a program has one open."""
    folder, key = Path(proof["folder"]), uuid.uuid4().hex[:12]
    aside, path = folder.with_name(folder.name + ASIDE + key), Path(records) / "{}-{}.json.gz".format(time.strftime("%Y%m%d"), key)
    try:
        _unchanged(folder, proof)
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, dict(proof, aside=str(aside)))
    except OSError as error:
        raise Stays("no record of it could be written ({})".format(error)) from error
    try:
        os.rename(folder, aside)
    except OSError as error:
        path.unlink()
        raise Stays("a program uses it ({})".format(error)) from error
    try:
        _unchanged(aside, proof)                            # what was written until the very moment of the new name
    except (Stays, OSError) as error:
        os.rename(aside, folder)
        path.unlink()
        raise Stays(str(error)) from error
    return path


@contextmanager
def _held_open(zips):
    """{fingerprint: its zip}, all of them open, so that nobody changes or empties the store meanwhile. Raises one of BAD_ZIP."""
    with ExitStack() as stack:
        yield {abi: stack.enter_context(zipfile.ZipFile(stack.enter_context(housekeep_delete.unchanged(path)))) for abi, path in zips.items()}


def _all_there(bundles, record, check) -> None:
    """The store holds everything of RECORD, also what was deleted already: otherwise the rest is not deleted either, because nobody
    could make the folder whole again."""
    for name, (_, _, digest, abi, member) in record["files"].items():
        check()
        found = hashlib.sha256()
        with bundles[abi].open(member) as stream:
            for block in iter(lambda: stream.read(BLOCK), b""):
                found.update(block)
        if found.hexdigest() != digest:
            raise OSError("{} is another one by now".format(name))


def _is_ours(record, aside, roots) -> None:
    """ASIDE is the folder of RECORD, reached through no link, in a place where housekeep may work. Otherwise NotOurs, and nothing at all is
    done there, not even renamed back."""
    info = os.lstat(aside)
    if [info.st_dev, info.st_ino] != record["is"]:
        raise NotOurs("another folder has its name")
    here = os.path.normcase(os.path.realpath(aside))
    if here != os.path.normcase(str(aside)):
        raise NotOurs("it is reached through a link")
    if roots is not None and not any(here.startswith(os.path.normcase(os.path.realpath(root)) + os.sep) for root in roots):
        raise NotOurs("housekeep no longer works there; it is {} under another name".format(Path(record["folder"]).name))


def _still_whole(record, aside, files, folders, protected) -> None:
    """Nobody made something of the folder since it was set aside, and no rule speaks for a file in it. Otherwise Stays."""
    if os.path.lexists(record["folder"]):
        raise Stays("there is a new {} beside it".format(Path(record["folder"]).name))
    more = sorted((set(files) - set(_planned(record))) | (set(folders) - set(record["folders"])))
    if more:
        raise Stays("{} was put there meanwhile".format(more[0]))
    if _pinned(aside):
        raise Stays("pinned ({})".format(PIN))
    _nothing_protected(aside, files, folders, protected)
    _nothing_protected(record["folder"], files, folders, protected)         # a rule or a note names it as it was called


def _give_back(record, path, aside, roots) -> None:
    """The folder gets its name back, if nothing of it is gone and nobody took the name."""
    try:
        _is_ours(record, aside, roots)
        _unchanged(aside, record)
        if not os.path.lexists(record["folder"]):
            os.rename(aside, record["folder"])
            path.unlink()
    except (Stays, OSError):
        pass                                                # begun, or no longer what it was: it stays under this name, and so does the record


def _pinned(folder) -> bool:
    return any(os.path.lexists(here / PIN) for here in (Path(folder), *Path(folder).parents))


def remove(path, stop=lambda: "", every=200, protected=lambda path: "", roots=None, check=lambda: None) -> dict:
    """Delete what the record at PATH set aside -> {files, bytes, left: [(path, why)], stopped, ended: by STOP()}. Before the first deletion, also when it
    goes on with what an earlier run left: the store holds all of it, nothing was added, PROTECTED() has nothing against it and it lies in one
    of ROOTS. STOP() is asked first and every EVERY files. A reason before anything is gone gives the folder its name back."""
    path = Path(path)
    done = {"files": 0, "bytes": 0, "left": [], "stopped": "", "ended": False}
    record = _read(path)
    aside = Path(record["aside"])
    if not aside.is_dir():
        return done
    try:
        _is_ours(record, aside, roots)
    except (NotOurs, OSError) as error:
        return dict(done, stopped=str(error), left=[(str(aside), str(error))])
    planned, lists = _planned(record), {name: hashlib.sha256(base64.b64decode(row[2])).hexdigest() for name, row in record["lists"].items()}
    try:
        files, folders = _walk(aside, check)
        _still_whole(record, aside, files, folders, protected)
        with _held_open(record["zips"]) as bundles:
            _all_there(bundles, record, check)              # minutes, for 3 GiB: so the rest is asked again after it
            _is_ours(record, aside, roots)
            _still_whole(record, aside, *_walk(aside, check), protected)
            for number, (name, (file, _)) in enumerate(sorted(files.items())):
                done["stopped"] = stop() if number % every == 0 else ""
                if done["stopped"]:
                    done["ended"] = True                    # a reason for the whole run, not one of this folder
                    break
                if _pinned(os.path.dirname(file)):
                    raise Stays("pinned ({})".format(PIN))
                size, written = planned[name]
                try:
                    housekeep_delete.delete(file, size, written, digest=lists.get(name) or record["files"][name][2])
                except OSError as error:
                    done["left"].append((file, str(error)))
                    continue
                done["files"] += 1
                done["bytes"] += size
    except Stays as error:
        done["stopped"] = str(error)
    except BAD_ZIP as error:
        if _from_outside(error):                            # put off: the caller has to hear it
            _give_back(record, path, aside, roots)
            raise
        done["stopped"] = "vcpkg's store does not hold all of it any more, or the folder cannot be read ({})".format(error)
    if done["stopped"]:
        done["left"].append((str(aside), done["stopped"]))
        _give_back(record, path, aside, roots)
        return done
    for name in sorted(record["folders"], key=len, reverse=True):
        try:
            os.rmdir(aside / name)                          # only an empty one goes, and only one the record knows
        except OSError:
            pass
    try:
        os.rmdir(aside)
        _leave_lookup(record)
    except OSError:
        pass                                                # not empty yet; or the next build asks the registry, which is no loss
    return done


def _give_name(part, goal) -> None:
    """Rename PART, which was written a moment ago, to GOAL. A virus scanner or the search index opens new files, and as long as it has one
    open Windows refuses (seen with 4,456 of them): so again for about half a minute, unless something is at GOAL by then."""
    for wait in (0.1, 0.3, 1, 2, 4, 8, 15, None):
        try:
            return os.rename(part, goal)
        except PermissionError:
            if wait is None or os.path.lexists(goal):
                raise
            time.sleep(wait)


def _leave_lookup(record) -> None:
    """LOOKED_UP is there again, alone, unless a new build has begun in the meantime."""
    folder = Path(record["folder"])
    if LOOKED_UP not in record["lists"] or os.path.lexists(folder):
        return
    part = folder.with_name(folder.name + ".restoring-" + uuid.uuid4().hex[:8])
    os.mkdir(part)                                          # new, and only where the build still is
    try:
        os.mkdir(part / "vcpkg")
        _, written, data = record["lists"][LOOKED_UP]
        _put(part, LOOKED_UP, base64.b64decode(data), written)
        _give_name(part, folder)
    except OSError:
        _drop_lookup(part, record)
        raise


def _only_lookup(folder, record) -> bool:
    """FOLDER has nothing that the folder of RECORD has not: LOOKED_UP with the same bytes and time, and empty folders by the same
    names, as _leave_lookup() and a build without a network leave them. So nothing is lost when the whole folder takes its place.
    A link, a second name of the file or a read-only mark is something of its own."""
    try:
        if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(str(folder)):
            return False
        files, folders = _walk(folder, lambda: None)
        size, written, data = record["lists"][LOOKED_UP]
        info = os.stat(folder / LOOKED_UP)                  # not from the folder's listing: on Windows that knows no second names
        if info.st_nlink != 1 or not info.st_mode & stat.S_IWRITE:
            return False
        return set(files) == {LOOKED_UP} and set(folders) <= set(record["folders"]) and \
            [files[LOOKED_UP][1].st_size, files[LOOKED_UP][1].st_mtime_ns] == [size, written] and \
            Path(files[LOOKED_UP][0]).read_bytes() == base64.b64decode(data)
    except (Stays, OSError, KeyError):
        return False


def _drop_lookup(aside, record) -> None:
    """Delete what _only_lookup() saw in ASIDE, which has a name nobody else knows. What cannot go, stays."""
    size, written, data = record["lists"][LOOKED_UP]
    try:
        if os.path.lexists(aside / LOOKED_UP):
            housekeep_delete.delete(aside / LOOKED_UP, size, written, digest=hashlib.sha256(base64.b64decode(data)).hexdigest())
        for name in sorted(record["folders"], key=len, reverse=True):
            if os.path.isdir(aside / name):
                os.rmdir(aside / name)                      # only an empty one goes
        os.rmdir(aside)
    except OSError:
        pass


def _take_the_place(part, goal, record) -> None:
    """PART becomes GOAL, where only LOOKED_UP waits. That folder gets another name first and is looked at there: nobody can add to it
    any more, and it gets its own name back when anything is wrong."""
    aside = goal.with_name(goal.name + ".before-restore-" + uuid.uuid4().hex[:8])
    os.rename(goal, aside)
    try:
        if not _only_lookup(aside, record):
            raise OSError("something is there already: {}".format(goal))
        _give_name(part, goal)
    except BaseException as error:
        try:
            if os.path.lexists(goal):
                raise OSError("something new is there")
            os.rename(aside, goal)
        except OSError:
            raise OSError("{}; what was there before is now {}".format(error, aside)) from error
        raise
    _drop_lookup(aside, record)


def folder_of(path) -> str:
    """The name the libraries of the record at PATH had."""
    return _read(path)["folder"]


def unfinished(records) -> list:
    """The records whose folder still waits to be deleted under its other name."""
    out = []
    for path in sorted(Path(records).glob("*.json.gz")):
        try:
            if os.path.isdir(_read(path)["aside"]):
                out.append(path)
        except OSError:
            continue                                        # unreadable: nothing is deleted by it
    return out


def restore(path, to=None) -> Path:
    """Make the folder of the record at PATH again, at its old place or at TO. It appears complete or not at all, and replaces nothing."""
    record = _read(path)
    goal = Path(to or record["folder"])
    waiting = goal == Path(record["folder"]) and os.path.lexists(goal) and _only_lookup(goal, record)
    if os.path.lexists(goal) and not waiting:
        raise OSError("something is there already: {}".format(goal))
    part = goal.with_name(goal.name + ".restoring-" + uuid.uuid4().hex[:8])
    part.mkdir(parents=True)
    made = []
    try:
        for name in record["folders"]:
            (part / name).mkdir(parents=True, exist_ok=True)
        bundles = {}
        try:
            for name, (size, written, digest, abi, member) in record["files"].items():
                if abi not in bundles:
                    bundles[abi] = zipfile.ZipFile(record["zips"][abi])
                data = bundles[abi].read(member)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise OSError("{} is not the same any more in {}".format(member, record["zips"][abi]))
                made.append((_put(part, name, data, written), size, written, digest))
        finally:
            for bundle in bundles.values():
                bundle.close()
        for name, (size, written, data) in record["lists"].items():
            data = base64.b64decode(data)
            made.append((_put(part, name, data, written), size, written, hashlib.sha256(data).hexdigest()))
        if waiting:
            _take_the_place(part, goal, record)
        else:
            _give_name(part, goal)
    except BaseException as error:
        for file, size, written, digest in made:            # only what this call wrote: somebody else's file keeps its folder
            try:
                housekeep_delete.delete(file, size, written, digest=digest)
            except OSError:
                pass
        for here, _, _ in os.walk(part, topdown=False):
            try:
                os.rmdir(here)
            except OSError:
                pass
        if isinstance(error, BAD_ZIP) and not isinstance(error, OSError):
            raise OSError("vcpkg's store cannot be read ({})".format(error)) from error
        raise
    return goal


def _put(folder, name, data, written) -> Path:
    path = folder / name
    with open(path, "xb") as out:
        try:
            out.write(data)
        except BaseException:                               # a full drive: half a file of ours
            out.close()
            path.unlink()
            raise
    os.utime(path, ns=(written, written))
    return path
