"""The libraries vcpkg installed for a build nobody opens any more: about 3 GiB each on one PC, 42 packages in 25 builds.

vcpkg keeps a zip of every package it ever built in a store of its own and unpacks it from there for the next build. So an old
build's copy can go when, and only when, that store holds every byte of it. That is looked at, not concluded from a name or a
fingerprint: somebody may have patched a header in the installed folder, or put a library of their own beside the others.

THE ORDER, so that a build is never left with half its libraries:
1. prove(): every file is the same, byte for byte, as in the store; nothing else is there but vcpkg's own lists. Otherwise
   everything stays.
2. set_aside(): a record is written elsewhere (the lists, and the digest and store file of everything), then the folder gets
   another name. Windows refuses that while a program has something in it open. vcpkg sees that nothing is installed and unpacks it anew
   when the build is wanted again. It would not if its lists were still there.
3. remove(): the renamed folder is deleted, each file only if it still has the content that was compared and the store still holds it. unfinished() names what a run
   that was cut off left behind.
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
from contextlib import contextmanager
from pathlib import Path

import housekeep_delete

PIN = ".housekeep-keep"
ASIDE = ".housekeep-"
REPARSE_POINT = 0x400
IN_THE_ZIP_ONLY = {"build_info", "control"}                 # vcpkg reads these from a package and does not install them
LISTS = re.compile(r"vcpkg/(status(-old)?|manifest-info\.json|compiler-file-hash-cache\.json|vcpkg-lock\.json|vcpkg-running\.lock|"
                   r"updates/\d+|info/[^/]+\.list)", re.I)
BLOCK = 1 << 20
BAD_ZIP = (OSError, zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, KeyError)


class Stays(Exception):
    """Why the folder stays as it is."""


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
    """{path within FOLDER: (path, stat)} of every file. A link, or something attached to a file or folder, anywhere: Stays."""
    found, waiting = {}, [(str(folder), "")]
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
                    waiting.append((entry.path, rel + entry.name + "/"))
                else:
                    _nothing_attached(entry.path)
                    found[rel + entry.name] = (entry.path, info)
    return found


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


def prove(folder, archives, check=lambda: None) -> dict:
    """What set_aside() needs, once every byte of FOLDER was found in ARCHIVES, vcpkg's store; Stays if not. CHECK() is asked at
    every file and stops it by raising."""
    folder = Path(folder)
    try:
        files = _walk(folder, check)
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
                        path, info = files[name]
                        with bundle.open(member) as stream:
                            digest = _same(path, stream, name)
                        proven[name] = [info.st_size, info.st_mtime_ns, digest, abi, member.filename]
            except BAD_ZIP as error:
                raise Stays("{} in vcpkg's store cannot be read ({})".format(package, error)) from error
        lists = {}
        for name in sorted(set(files) - set(proven)):
            if not LISTS.fullmatch(name):
                raise Stays("{} is not from vcpkg's store".format(name))
            path, info = files[name]
            data = Path(path).read_bytes()
            lists[name] = [info.st_size, info.st_mtime_ns, base64.b64encode(data).decode()]
            if len(data) != info.st_size:
                raise Stays("{} is being written".format(name))
    except OSError as error:
        raise Stays("it cannot be read ({})".format(error)) from error
    if not proven:
        raise Stays("no library is installed there")
    return {"folder": str(folder), "files": proven, "lists": lists, "zips": zips}


def _planned(record):
    return {**{name: row[:2] for name, row in record["files"].items()}, **{name: row[:2] for name, row in record["lists"].items()}}


def _unchanged(folder, record):
    now = {name: [info.st_size, info.st_mtime_ns] for name, (_, info) in _walk(folder, lambda: None).items()}
    if now != _planned(record):
        raise Stays("it was changed meanwhile")


def _read(path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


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
    """{fingerprint: its zip}, all of them open, so that nobody empties the store meanwhile. Raises one of BAD_ZIP."""
    streams = {}
    try:
        for abi, path in zips.items():
            streams[abi] = open(path, "rb")
        yield {abi: zipfile.ZipFile(stream) for abi, stream in streams.items()}
    finally:
        for stream in streams.values():
            stream.close()


def _give_back(record, path, aside) -> None:
    """Nothing was deleted yet: the folder gets its name back, unless there is a new one by now."""
    if set(_walk(aside, lambda: None)) == set(_planned(record)) and not Path(record["folder"]).exists():
        os.rename(aside, record["folder"])
        path.unlink()


def remove(path, stop=lambda: "", every=200) -> dict:
    """Delete what the record at PATH set aside -> {files, bytes, left: [(path, why)], stopped}. Every file is compared once more, with
    the record and with the store as they are at that moment. STOP() is asked first and every EVERY files; a reason before the first
    deletion gives the folder its name back."""
    path = Path(path)
    record = _read(path)
    aside, done = Path(record["aside"]), {"files": 0, "bytes": 0, "left": [], "stopped": ""}
    if not aside.is_dir():
        return done
    lists = {name: hashlib.sha256(base64.b64decode(row[2])).hexdigest() for name, row in record["lists"].items()}
    try:
        with _held_open(record["zips"]) as bundles:
            for number, (name, (file, _)) in enumerate(sorted(_walk(aside, lambda: None).items())):
                done["stopped"] = stop() if number % every == 0 else ""
                if done["stopped"]:
                    break
                size, written, digest = [*record["lists"][name][:2], lists[name]] if name in lists else record["files"].get(name, [0, 0, ""])[:3]
                if not digest:
                    done["left"].append((file, "nobody compared it"))
                    continue
                if name not in lists and _content(bundles, record["files"][name]) != digest:
                    raise OSError("{} is another one by now".format(name))
                try:
                    housekeep_delete.delete(file, size, written, digest=digest)
                except OSError as error:
                    done["left"].append((file, str(error)))
                    continue
                done["files"] += 1
                done["bytes"] += size
    except (Stays, *BAD_ZIP) as error:
        done["stopped"] = "vcpkg's store does not hold all of it any more, or the folder was changed ({})".format(error)
    if done["stopped"]:
        if not done["files"]:
            _give_back(record, path, aside)
        return done
    for here, _, _ in os.walk(aside, topdown=False):
        try:
            os.rmdir(here)                                  # only an empty one goes
        except OSError:
            pass
    return done


def _content(bundles, row) -> str:
    """The digest of what the store holds for ROW of a record."""
    found = hashlib.sha256()
    with bundles[row[3]].open(row[4]) as stream:
        for block in iter(lambda: stream.read(BLOCK), b""):
            found.update(block)
    return found.hexdigest()


def unfinished(records) -> list:
    """The records whose folder still waits to be deleted under its other name."""
    out = []
    for path in sorted(Path(records).glob("*.json.gz")):
        try:
            if os.path.isdir(_read(path)["aside"]):
                out.append(path)
        except (OSError, ValueError, KeyError, EOFError, zlib.error):
            continue                                        # unreadable: nothing is deleted by it
    return out


def restore(path, to=None) -> Path:
    """Make the folder of the record at PATH again, at its old place or at TO. It appears complete or not at all, and replaces nothing."""
    record = _read(path)
    goal = Path(to or record["folder"])
    if goal.exists():
        raise OSError("something is there already: {}".format(goal))
    part = goal.with_name(goal.name + ".restoring-" + uuid.uuid4().hex[:8])
    part.mkdir(parents=True)
    try:
        bundles = {}
        try:
            for name, (size, written, digest, abi, member) in record["files"].items():
                if abi not in bundles:
                    bundles[abi] = zipfile.ZipFile(record["zips"][abi])
                data = bundles[abi].read(member)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise OSError("{} is not the same any more in {}".format(member, record["zips"][abi]))
                _put(part, name, data, written)
        finally:
            for bundle in bundles.values():
                bundle.close()
        for name, (size, written, data) in record["lists"].items():
            _put(part, name, base64.b64decode(data), written)
        os.rename(part, goal)
    except BaseException as error:
        for here, _, files in os.walk(part, topdown=False):         # made here a moment ago, by this call
            for file in files:
                os.unlink(os.path.join(here, file))
            os.rmdir(here)
        if isinstance(error, BAD_ZIP) and not isinstance(error, OSError):
            raise OSError("vcpkg's store cannot be read ({})".format(error)) from error
        raise
    return goal


def _put(folder, name, data, written) -> None:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(written, written))
