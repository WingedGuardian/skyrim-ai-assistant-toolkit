"""A package as a list of (path, size, sha256) plus a way to read one entry's bytes.

A folder and a zip are the same thing to every check. Paths are normalised to forward slashes;
nothing is extracted, so verifying a hostile archive cannot write anything anywhere.
"""
from __future__ import annotations

import hashlib
import os
import zipfile
from dataclasses import dataclass

CHUNK = 1 << 20


class PackageError(RuntimeError):
    """The path is not a package this tool can read."""


@dataclass(frozen=True)
class Entry:
    path: str
    size: int
    sha256: str


class Package:
    def __init__(self, label, entries, reader, head_reader=None, zip_meta=None):
        self.label = label
        self.entries = list(entries)
        self._reader = reader
        self._head_reader = head_reader
        # {entry name: (zip flag bits, compression type)} for a zip; empty for a folder.
        self.zip_meta = zip_meta or {}

    @property
    def names_lower(self):
        return {e.path.lower(): e.path for e in self.entries}

    @property
    def basenames_lower(self):
        return {e.path.rsplit("/", 1)[-1].lower() for e in self.entries}

    def read(self, path):
        for e in self.entries:
            if e.path.lower() == path.lower():
                return self._reader(e.path)
        raise KeyError(path)

    def head(self, path, count=64):
        """The first `count` bytes of one entry, without reading the rest (a BSA can be gigabytes)."""
        for e in self.entries:
            if e.path.lower() == path.lower():
                if self._head_reader is not None:
                    return self._head_reader(e.path, count)
                return self._reader(e.path)[:count]
        raise KeyError(path)

    def select(self, predicate):
        return [e for e in self.entries if predicate(e.path.lower())]

    def summary(self):
        low = [e.path.lower() for e in self.entries]
        return {
            "label": self.label,
            "files": len(self.entries),
            "bytes": sum(e.size for e in self.entries),
            "plugins": sum(1 for p in low if p.rsplit(".", 1)[-1] in ("esp", "esm", "esl")),
            "scripts": sum(1 for p in low if p.endswith(".pex")),
            "meshes": sum(1 for p in low if p.endswith(".nif")),
        }


def open_package(path, hashes=True):
    """Open a folder or a .zip/.bsa-agnostic archive as a Package. Read-only, never extracts."""
    abspath = os.path.abspath(path)
    if os.path.isdir(abspath):
        return _folder(abspath, hashes)
    if os.path.isfile(abspath) and zipfile.is_zipfile(abspath):
        return _zip(abspath)
    raise PackageError("not a folder or a readable zip archive: {}".format(path))


def _hash_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _folder(root, hashes=True):
    entries = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(base, name)
            if os.path.islink(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if not hashes:
                # a scan that never compares bytes with a baseline does not need a digest of every file
                try:
                    entries.append(Entry(rel, os.path.getsize(full), ""))
                except OSError:
                    pass
                continue
            h = hashlib.sha256()
            size = 0
            with open(full, "rb") as f:
                for chunk in iter(lambda: f.read(CHUNK), b""):
                    h.update(chunk)
                    size += len(chunk)
            entries.append(Entry(rel, size, h.hexdigest()))

    def reader(rel, root=root):
        with open(os.path.join(root, *rel.split("/")), "rb") as f:
            return f.read()

    def head_reader(rel, count, root=root):
        with open(os.path.join(root, *rel.split("/")), "rb") as f:
            return f.read(count)

    return Package(root, entries, reader, head_reader)


def _zip(path):
    zf = zipfile.ZipFile(path)
    entries = []
    meta = {}
    for info in zf.infolist():
        if info.is_dir():
            continue
        meta[info.filename] = (info.flag_bits, info.compress_type)
        h = hashlib.sha256()
        size = 0
        try:
            with zf.open(info) as fp:
                for chunk in iter(lambda: fp.read(CHUNK), b""):
                    h.update(chunk)
                    size += len(chunk)
            entries.append(Entry(info.filename, size, h.hexdigest()))
        except (RuntimeError, NotImplementedError, zipfile.BadZipFile):
            # Encrypted, or a compression Python cannot read: the entry is listed with its stored
            # size and no digest, and CH-PKG-016 reports it instead of the whole run failing here.
            entries.append(Entry(info.filename, info.file_size, ""))

    def reader(name, path=path):
        # Reopen per read: a held ZipFile keeps a Windows handle, and the caller then cannot delete
        # or move the archive it just verified.
        with zipfile.ZipFile(path) as zf, zf.open(name) as fp:
            return fp.read()

    def head_reader(name, count, path=path):
        with zipfile.ZipFile(path) as zf, zf.open(name) as fp:
            return fp.read(count)

    return Package(path, entries, reader, head_reader, meta)


def hash_file(path):
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
            size += len(chunk)
    return size, h.hexdigest()
