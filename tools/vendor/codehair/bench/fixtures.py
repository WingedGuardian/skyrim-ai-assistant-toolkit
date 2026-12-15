"""Synthetic mod packages: one clean, and helpers to break it one rule at a time.

Everything is built from bytes here, so the fixtures are reviewable in the diff and no game file
is needed. A package is a folder; a zip is built only where a rule needs one (unsafe paths cannot
exist on disk).
"""
from __future__ import annotations

import os
import struct

# ---------------------------------------------------------------- bytes

# Real Papyrus magic, measured on shipped .pex files: FA 57 C0 DE, then version 03 02.
PEX = b"\xfa\x57\xc0\xde" + b"\x03\x02" + b"\0" * 30
def nif(bs_version=100, user_version=12):
    """A NIF header as Skyrim writes it: text line, version 20.2.0.7, endian, user version, block
    count, BS version. SE is user 12 / BS 100; Oldrim is 12 / 83."""
    return (b"Gamebryo File Format, Version 20.2.0.7\n" + struct.pack("<IBIII", 0x14020007, 1,
            user_version, 0, bs_version) + b"\x08RootNode" + b"\0" * 8)


def bsa(version=105, size=64):
    return b"BSA\0" + struct.pack("<I", version) + b"\0" * (size - 8)


NIF = nif()
PSC = b"Scriptname TestScript\n"
INFO_XML = (b'<?xml version="1.0" encoding="utf-8"?>\n'
            b"<fomod><Name>Test Mod</Name><Author>Test</Author><Version>1.0.0</Version></fomod>\n")
MODULE_XML = (b'<?xml version="1.0" encoding="utf-8"?>\n'
              b'<config><moduleName>Test</moduleName><installSteps><installStep name="Main">'
              b'<optionalFileGroups><group name="Options" type="SelectExactlyOne"><plugins>'
              b'<plugin name="Core"><description>core</description><files>'
              b'<file source="options\\optional.esp" destination=""/>'
              b'</files><typeDescriptor><type name="Optional"/></typeDescriptor></plugin></plugins></group></optionalFileGroups>'
              b"</installStep></installSteps></config>\n")


def subrec(tag, payload):
    return tag + struct.pack("<H", len(payload)) + payload


def record(typ, formid, body, flags=0):
    """One TES5 record. The header is 24 bytes: type, size, flags, formid, then 8 bytes of
    version control that the parser (like the game) reads past but does not interpret."""
    return (typ + struct.pack("<I", len(body)) + struct.pack("<II", flags, formid)
            + struct.pack("<HHHH", 44, 0, 0, 0) + body)


def _wstr(text):
    raw = text.encode("utf-8")
    return struct.pack("<H", len(raw)) + raw


def vmad(scripts):
    """A VMAD payload (version 5, object format 2). `scripts` = [(script, [(property, formid)])]: every
    property is an object property, and formid 0 is the unbound (null) value."""
    out = struct.pack("<HHH", 5, 2, len(scripts))
    for name, props in scripts:
        out += _wstr(name) + b"\x00" + struct.pack("<H", len(props))
        for pname, formid in props:
            out += _wstr(pname) + bytes([1, 1]) + struct.pack("<HhI", 0, -1, formid)
    return out


def plugin(masters=("Skyrim.esm", "Update.esm"), records=(), flags=0, version=1.7, next_id=None,
           deleted=()):
    if next_id is None:        # what the Creation Kit would write: one above the highest own id
        own = [r[0] & 0x00FFFFFF for r in records if (r[0] >> 24) == len(masters)]
        next_id = max(own) + 1 if own else 0x800
    body = subrec(b"HEDR", struct.pack("<fII", version, len(records), next_id))
    for master in masters:
        body += subrec(b"MAST", master.encode("ascii") + b"\0") + subrec(b"DATA", b"\0" * 8)
    data = record(b"TES4", 0, body, flags=flags)
    for item in records:
        formid, edid = item[0], item[1]
        body = subrec(b"EDID", edid.encode("ascii") + b"\0")
        if len(item) > 2:                       # (formid, edid, vmad payload): a record with scripts attached
            body += subrec(b"VMAD", item[2])
        data += record(b"WEAP", formid, body + subrec(b"DATA", b"\0" * 8))
    for formid in deleted:                     # placed references carrying the deleted flag (0x20)
        data += record(b"REFR", formid, b"", flags=0x20)
    return data


# ---------------------------------------------------------------- folders

def write(root, rel, data):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def remove(root, rel):
    os.remove(os.path.join(root, *rel.split("/")))


def build_clean(dest):
    """A package that must produce zero findings. Every other fixture is this one, broken."""
    os.makedirs(dest, exist_ok=True)
    write(dest, "TestMod.esp", plugin(flags=0x200, records=[(0x02000800, "TestSword")]))
    write(dest, "readme.txt", b"Test Mod\r\n")
    write(dest, "License.txt", b"MIT\r\n")
    write(dest, "meshes/test.nif", NIF)
    write(dest, "textures/test.dds", b"DDS " + b"\0" * 124)
    write(dest, "Scripts/TestScript.pex", PEX)
    write(dest, "Scripts/Source/TestScript.psc", PSC)
    write(dest, "fomod/Info.xml", INFO_XML)
    write(dest, "fomod/ModuleConfig.xml", MODULE_XML)
    write(dest, "options/optional.esp", plugin(flags=0x200, records=[(0x02000900, "OptionalSword")]))
    return dest
