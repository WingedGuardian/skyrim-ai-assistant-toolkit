"""Minimal READ-ONLY TES5 / Skyrim SE / VR plugin parser.

Adapted from the toolkit's `tools/esp_records.py` (same authors, same licence) so CodeHair does not
depend on the Skyrim install it lives beside. It exists to be an INDEPENDENT cross-check next to
xEdit/xelib/Spriggit: it reads the bytes directly.

It never writes and never guesses: a structure it cannot walk raises PluginError with the byte
offset, and a record it can read only partly is listed in Plugin.problems instead of being folded
into a clean answer.

Header flag bits follow the toolkit's measurement: 0x1 ESM, 0x80 localized, 0x200 ESL.
"""
from __future__ import annotations

import collections
import hashlib
import struct
import zlib

COMPRESSED = 0x00040000
ESM = 0x1
LOCALIZED = 0x80
ESL = 0x200

MAX_GROUP_DEPTH = 64
# One owner for "what is a plugin file"; the check modules and the baseline diff both ask here.
PLUGIN_EXT = (".esp", ".esm", ".esl")

Record = collections.namedtuple("Record", "type formid edid flags sha1 body")


class PluginError(ValueError):
    """The file is not a plugin this parser can walk; the message names the byte offset."""


class Plugin:
    def __init__(self, header, records, problems):
        self.header = header
        self.records = records
        self.problems = problems
        self.masters = masters(header.body)

    @property
    def flags(self):
        return self.header.flags

    @property
    def is_light(self):
        return bool(self.header.flags & ESL)

    @property
    def is_master_file(self):
        return bool(self.header.flags & ESM)

    def _hedr(self):
        for tag, value in subrecs(self.header.body, problems=[]):
            if tag == "HEDR" and len(value) >= 12:
                return struct.unpack_from("<fII", value, 0)
        return None

    @property
    def header_version(self):
        """The HEDR version float (1.7 for a Skyrim SE plugin, 0.94 for LE), or None without a HEDR."""
        hedr = self._hedr()
        return hedr[0] if hedr else None

    @property
    def next_object_id(self):
        """The HEDR Next Object ID: what the Creation Kit and xEdit hand to the next new record."""
        hedr = self._hedr()
        return hedr[2] if hedr else None

    def new_records(self):
        """Records this plugin defines. In-file, a plugin's own index is len(masters)."""
        own = len(self.masters)
        return [r for r in self.records if (r.formid >> 24) == own]

    def overrides(self):
        return [r for r in self.records if (r.formid >> 24) < len(self.masters)]


def read(path):
    with open(path, "rb") as f:
        return parse(f.read())


def parse(data):
    records, problems = [], []
    header = None

    def walk(off, end, depth=0):
        nonlocal header
        if depth > MAX_GROUP_DEPTH:
            raise PluginError("GRUPs nested deeper than {} at offset {}".format(MAX_GROUP_DEPTH, off))
        while off < end:
            if off + 24 > end:
                raise PluginError("truncated record header at offset {}".format(off))
            typ = data[off:off + 4]
            size = struct.unpack_from("<I", data, off + 4)[0]
            if typ == b"GRUP":
                if size < 24 or off + size > end:
                    raise PluginError("GRUP at offset {} has an impossible size {}".format(off, size))
                walk(off + 24, off + size, depth + 1)
                off += size
                continue
            if off + 24 + size > end:
                raise PluginError("record {} at offset {} runs past its group or the file".format(
                    typ.decode("latin-1"), off))
            flags, fid = struct.unpack_from("<II", data, off + 8)
            body = data[off + 24:off + 24 + size]
            name = typ.decode("latin-1")
            if flags & COMPRESSED:
                try:
                    body = zlib.decompress(body[4:])
                except zlib.error as exc:
                    problems.append("{} {:08X} at offset {}: compressed body does not inflate ({})".format(
                        name, fid, off, exc))
            edid = ""
            issues = []
            fields = subrecs(body, problems=issues)
            problems.extend("{} {:08X} at offset {}: {}".format(name, fid, off, issue) for issue in issues)
            for tag, value in fields:
                if tag == "EDID":
                    edid = value.rstrip(b"\0").decode("latin-1")
                    break
            rec = Record(name, fid, edid, flags & ~COMPRESSED, hashlib.sha1(body).hexdigest(), body)
            if typ == b"TES4" and header is None and off == 0:
                header = rec
            else:
                records.append(rec)
            off += 24 + size

    walk(0, len(data))
    if header is None:
        raise PluginError("not a TES4 plugin: the file does not start with a TES4 header record")
    plugin = Plugin(header, records, problems)
    seen = collections.Counter(r.formid for r in records)
    for fid, n in sorted(seen.items()):
        if n > 1:
            problems.append("FormID {:08X} appears {} times (types: {})".format(
                fid, n, ",".join(r.type for r in records if r.formid == fid)))
    for r in records:
        if (r.formid >> 24) > len(plugin.masters):
            problems.append("{} {:08X} {}: master index {:02X} is past the {} master(s)".format(
                r.type, r.formid, r.edid, r.formid >> 24, len(plugin.masters)))
    return plugin


def record_key(record):
    """The identity of a record across two versions of a plugin: FormID plus type.

    The type is in the key on purpose: a FormID that changed from WEAP to ARMO is a different
    record to fix, not the same one edited.
    """
    return "{:08X}:{}".format(record.formid, record.type)


def masters(header_body):
    return [v.rstrip(b"\0").decode("latin-1") for t, v in subrecs(header_body, problems=[]) if t == "MAST"]


def subrecs(body, problems=None):
    """Split [(tag, bytes)], validating every boundary. XXXX sizes exactly the next subrecord."""
    out, i, big = [], 0, None

    def fail(reason):
        message = "subrecord at body offset {}: {}".format(i, reason)
        if problems is None:
            raise PluginError(message)
        problems.append(message)
        return out

    while i < len(body):
        if i + 6 > len(body):
            return fail("truncated subrecord header")
        t = body[i:i + 4].decode("latin-1")
        n = struct.unpack_from("<H", body, i + 4)[0]
        if t == "XXXX":
            if n != 4:
                return fail("XXXX length must be four bytes")
            if big is not None:
                return fail("XXXX has no following ordinary subrecord")
            if i + 10 > len(body):
                return fail("truncated XXXX payload")
            big = struct.unpack_from("<I", body, i + 6)[0]
            i += 10
            continue
        if big is not None:
            n, big = big, None
        if i + 6 + n > len(body):
            return fail("{} payload length {} runs past the record body".format(t, n))
        out.append((t, body[i + 6:i + 6 + n]))
        i += 6 + n
    if big is not None:
        return fail("dangling XXXX without its following subrecord")
    return out
