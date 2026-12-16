#!/usr/bin/env python3
"""mod-issue-finder -- cross-read a mod's scripts, its plugin bindings and the Papyrus log, and report the
bugs that only show up when a player runs it.

The class of bug this exists for is the one nobody reports for years, because it is QUIET: a script property the
plugin never bound (Last Seed 5.3's `ArnleifChest`: three errors every 24 game hours, invisible in a long log), or a
"busy" flag that only a lost event can clear (Campfire's placement lock: a timeout that logs and then carries on as if
it had the lock). Both were found by hand, in about an hour each, by reading THREE layers together:

  1. the Papyrus source -- what the code does,
  2. the plugin's VMAD -- which property is actually filled in, and with what,
  3. a real Papyrus.N.log -- which of the suspects is firing in a player's game.

Nothing else in the toolkit reads more than one of those layers. This tool reads all three and joins them. It is
READ-ONLY by construction: it never writes a plugin, a script or a load order, and its output goes to one report
folder. That also keeps it inside the guard rules -- there is nothing here for a guard to refuse.

WHAT IT CHECKS (and what it deliberately does not)
--------------------------------------------------
A1/A2  unbound property, used without a None guard        -- the Last Seed shape. The highest-value check.
A3     the plugin binds a property the source never declares -- stale .pex / renamed property, or a parent script.
A5     GetFormFromFile on another plugin                  -- returns None with no error when that mod is absent.
B7     a wait loop that times out and carries on          -- the Campfire shape. No post-loop verification.
B8     a loop with no wait and no progress                -- Papyrus does not preempt inside a function.
B10    a one-shot timer never re-armed, or a repeating one stacked
C13    StorageUtil / JContainers keys that are only ever added
D      log join: a static finding whose script (or function) is in the log is CONFIRMED FIRING, and ranks first

NOT implemented, with the reason (also printed at the end of every report):
A4 alias-with-no-fill-path (quest alias fill rules are CK-side and location/condition driven; a static "no fill"
verdict is not provable), B6 whole-script stuck-state dataflow (B7 covers the observable half; B6 alone is a
false-positive machine, so it ships as a co-note on B7 instead of its own tier), C11 load-restore of script state
(folded into B7's evidence: a B7 flag that OnLoad never re-initialises is named in the finding), C12 init-order.
A2 against a property that is BOUND but points at a record another plugin can delete is also not reported: nothing in
the file format says which records another mod deletes, and the honest answer is "review", which is noise.

UNCERTAINTY IS NAMED, NEVER SMOOTHED
------------------------------------
Every finding carries a tier (DEFINITE / LIKELY / REVIEW) and an evidence kind:
  MEASURED  read out of file bytes (a VMAD property's null object, a line number)
  READ      read out of the source text (a call, a loop condition)
  INFERRED  a pattern, not a fact (whether a loop's missing post-check is deliberate)
The report prints its denominators first, and the unexamined / excused counts PRINT EVEN AT ZERO -- a survey that
only prints what it found cannot be told apart from one that never looked. Same discipline as papyrus-triage.py.

This file is the whole add-on: one script, Python 3, no toolkit and no install. It reads; it never writes a plugin,
a script or a load order, and its only output is one report folder.

Usage
-----
  python mod-issue-finder.py --mods-dir "C:/Modlists/MyList/mods" --mod "Last Seed"   # MO2 mod, by name
  python mod-issue-finder.py --mod "C:/some/folder"        # any folder holding Scripts/ and a plugin
  python mod-issue-finder.py --plugin "Campfire.esm"       # bindings + the scripts beside the plugin
  python mod-issue-finder.py --profile                     # every ENABLED mod in the MO2 profile
  ... [--log Papyrus.0.log] [--out DIR] [--only A1,B7,B10] [--json] [--quiet]
  python mod-issue-finder.py --self-test                   # the calibration, as assertions

  --mods-dir / --profile-dir, else $SKYRIM_MO2_MODS / $SKYRIM_LOADORDER_DIR, else a skyrim-paths.env beside this
  script (SKYRIM_MO2_MODS= and SKYRIM_LOADORDER_DIR=, one per line). A folder path needs none of them.
  A mod that ships its scripts inside a BSA must be extracted first, or point --mod at its Scripts/ folder.

Exit: 0 nothing found - 1 findings - 2 could not check (named, never a silent "clean")
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import struct
import zlib
import subprocess
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window for child processes on Windows
import sys
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------- where things are
# This file is the WHOLE add-on: Python 3, and nothing else. It imports nothing from the toolkit it grew up in, so
# the folder can be dropped anywhere. The mods folder is found three ways, in this order: --mods-dir/
# --profile-dir on the command line, $SKYRIM_MO2_MODS / $SKYRIM_LOADORDER_DIR, then a skyrim-paths.env beside this
# script (or up to two folders above it). Nothing is guessed from a path baked in by whoever wrote it.
HOME = Path(__file__).resolve().parent
MODS_DIR: str | None = None        # from --mods-dir, set in main() before any name is resolved
PROFILE_DIR: str | None = None
PATH_KEYS = ("SKYRIM_MO2_MODS", "SKYRIM_LOADORDER_DIR")


def _paths_file() -> dict:
    """The two keys this add-on needs, from `skyrim-paths.env` beside it or up to two folders above.

    A plain reader, deliberately not bash: a value is taken literally and quotes are stripped, and an unreadable
    file is skipped rather than guessed at. It exists so an existing toolkit's paths file works here with no second
    setup; without one, --mods-dir or $SKYRIM_MO2_MODS is the whole configuration.
    """
    for folder in (HOME, HOME.parent, HOME.parent.parent):
        for name in ("skyrim-paths.env", ".claude/skyrim-paths.env"):
            path = folder / name
            if not path.is_file():
                continue
            try:
                text = path.read_bytes().decode("utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            found: dict = {}
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].lstrip()
                key, sep, value = line.partition("=")
                key = key.strip()
                if not sep or key not in PATH_KEYS:
                    continue
                value = value.strip().strip("'\"")
                if value:
                    found.setdefault(key, value)
            if found:
                return found
    return {}


def mods_dir() -> str:
    """MO2's `mods/` folder, or "" -- the caller names what to set rather than falling back to a guess."""
    return (MODS_DIR or os.environ.get("SKYRIM_MO2_MODS")
            or _paths_file().get("SKYRIM_MO2_MODS", ""))


def profile_dir() -> str:
    """The MO2 profile folder (the one holding `modlist.txt`), or ""."""
    return (PROFILE_DIR or os.environ.get("SKYRIM_LOADORDER_DIR")
            or _paths_file().get("SKYRIM_LOADORDER_DIR", ""))


def active_plugins():
    """(set of lowercase plugin names that are ACTIVE, source text) -- or (None, why) when no profile is known.

    MO2 writes `plugins.txt` with a `*` before every enabled plugin; `loadorder.txt` lists all of them. The base game
    masters are never listed in plugins.txt for Skyrim SE, so they are added. This is what turns an A5 soft
    dependency from "this might be absent" into "this IS absent in the profile you gave me".
    """
    prof = profile_dir()
    if not prof:
        return None, "no --profile-dir / SKYRIM_LOADORDER_DIR: the load order was not consulted"
    root = Path(prof)
    names = None
    plugins_txt = root / "plugins.txt"
    if plugins_txt.is_file():
        try:
            lines = plugins_txt.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return None, f"could not read {plugins_txt}: {exc}"
        names = {ln[1:].strip().casefold() for ln in lines if ln.startswith("*") and ln[1:].strip()}
        if not names:                                   # an old-style plugins.txt lists only the active ones
            names = {ln.strip().casefold() for ln in lines if ln.strip() and not ln.startswith("#")}
        src = str(plugins_txt)
    elif (root / "loadorder.txt").is_file():
        try:
            lines = (root / "loadorder.txt").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return None, f"could not read loadorder.txt: {exc}"
        names = {ln.strip().casefold() for ln in lines if ln.strip() and not ln.startswith("#")}
        src = str(root / "loadorder.txt")
    if not names:
        return None, f"no plugins.txt or loadorder.txt in {root}"
    return names | BASE_MASTERS, src


TOOL_VERSION = "1.1.2"
TIERS = ("DEFINITE", "LIKELY", "REVIEW")

# --------------------------------------------------------------------------- what a Papyrus type word can be
PRIMITIVES = {"int", "float", "bool", "string", "var"}
# Used only to tell a LOCAL declaration (`FormList list`) from an assignment (`a b`), so an unknown form type is
# not an error -- it just means that line is not read as a declaration.
FORM_TYPES = {
    "objectreference", "actor", "form", "quest", "referencealias", "alias", "spell", "armor", "weapon",
    "potion", "miscobject", "leveleditem", "leveledactor", "leveledspell", "formlist", "globalvariable", "keyword",
    "sound", "sounddescriptor", "topic", "scene", "package", "cell", "worldspace", "location", "message", "idle",
    "perk", "ark", "race", "class", "faction", "magiceffect", "enchantment", "shaderparticlegeometry",
    "visualeffect", "static", "activator", "container", "door", "light", "furniture", "voicetype", "materialobject",
    "impactdataset", "explosion", "projectile", "textureset", "imagespace", "imagesspacemodifier", "musictrack",
    "wordofpower", "shout", "soulgem", "scroll", "ingredient", "ammo", "book", "key", "outfit", "relationship",
    "encounterzone", "art", "equipslot", "associationtype", "action", "constructibleobject", "reverbparameters",
    "camerashot", "addonnode", "materialtype", "debris", "defaultobject", "dualcastdata", "effectshader",
    "footstep", "footstepset", "grass", "hazard", "headpart", "landtexture", "leveledcharacter", "movementtype",
    "navmesh", "owner", "topicinfo", "tree", "water", "weather", "scriptobject", "game", "utility", "debug",
    "math", "storageutil", "jcontainers", "jarray", "jmap", "jvalue", "jdb", "jformdb", "input", "ui", "stringutil",
}

# The base masters: always loaded, so `GetFormFromFile("...", "Skyrim.esm")` can never return None the way a soft
# dependency can. Mirrors tools/plugin-check.py's implicit-masters list on purpose -- the same set, in one place per
# tool, rather than importing a module whose own imports would make this tool heavier than it needs to be.
BASE_MASTERS = {"skyrim.esm", "update.esm", "dawnguard.esm", "hearthfires.esm", "dragonborn.esm", "skyrimvr.esm"}

# --------------------------------------------------------------------------- VMAD field codes
PROP_OBJECT, PROP_STRING, PROP_INT, PROP_FLOAT, PROP_BOOL = 1, 2, 3, 4, 5
PROP_OBJECT_ARRAY, PROP_STRING_ARRAY, PROP_INT_ARRAY, PROP_FLOAT_ARRAY, PROP_BOOL_ARRAY = 11, 12, 13, 14, 15
NULL_FORM = 0
NULL_ALIAS = -1

CHECK_DIRECT = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\s*\.\s*([A-Za-z_]\w*)\s*\(")


# =========================================================================== the plugin: TES4 records + VMAD
def _u16(b: bytes, o: int) -> int:
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from("<I", b, o)[0]


def iter_records(data: bytes, start: int = 0, end: int | None = None):
    """Yield (record_type, form_id, body) depth-first, transparently into GRUPs.

    A GRUP's size INCLUDES its 24-byte header while a record's does not -- the classic off-by-24 in every
    hand-rolled plugin reader, and it does not fail loudly: it drifts one record at a time and then reports a
    confident, wrong inventory. Compressed records (flag 0x00040000) carry a 4-byte uncompressed size.
    """
    end = len(data) if end is None else end
    i = start
    while i + 24 <= end:
        rtype = data[i:i + 4]
        size = _u32(data, i + 4)
        if size < 24:
            return
        if rtype == b"GRUP":
            yield from iter_records(data, i + 24, min(i + size, end))
            i += size
            continue
        if i + 24 + size > end:
            return
        flags = _u32(data, i + 8)
        form_id = _u32(data, i + 12)
        body = data[i + 24:i + 24 + size]
        if flags & 0x00040000:
            try:
                import zlib
                body = zlib.decompress(body[4:])
            except Exception:
                body = b""
        yield rtype, form_id, body
        i += 24 + size


def iter_subrecords(body: bytes):
    """Yield (type, data). An XXXX extended-size subrecord is spliced onto the one that follows it."""
    i = 0
    pending = None
    n = len(body)
    while i + 6 <= n:
        stype = body[i:i + 4]
        size = _u16(body, i + 4)
        start = i + 6
        payload = body[start:start + size]
        i = start + size
        if stype == b"XXXX":
            pending = _u32(body, start) if size >= 4 else None
            continue
        if pending is not None:
            payload = body[start:start + pending]
            i = start + pending
            pending = None
        yield stype, payload


def bstring(b: bytes, o: int):
    """(text, next_offset). VMAD names are length-prefixed with NO terminator -- measured, not assumed: in a real
    record the byte after a 16-character property name is the property's type (0x01), not a NUL."""
    n = _u16(b, o)
    return b[o + 2:o + 2 + n].decode("utf-8", "replace"), o + 2 + n


def _read_object(payload: bytes, o: int, objfmt: int):
    """((form_id, alias), offset) for one object slot. MEASURED on a real SE plugin: the union is
    `unused u16, alias i16, formID u32` -- 4,951 of 4,951 object slots decoded to a master index inside the
    plugin's master list, while the other field order decoded 148 of 4,951 and produced nonsense."""
    if objfmt >= 2:
        alias = struct.unpack_from("<h", payload, o + 2)[0]
        return (_u32(payload, o + 4), alias), o + 8
    return (_u32(payload, o + 2), NULL_ALIAS), o + 6


def read_vmad(payload: bytes):
    """Parse a VMAD into (version, format, [(script_name, status, [(prop, type, value, status)])], complete).

    `complete` is False when a property type this reader does not know (a struct) stopped it: the caller must count
    that record as PARTLY read rather than pretend the rest of its properties are unbound. That distinction is the
    whole safety property of this check -- a parse that gives up quietly reports bound properties as missing.
    """
    if len(payload) < 6:
        return 0, 0, [], False
    version, objfmt, count = _u16(payload, 0), _u16(payload, 2), _u16(payload, 4)
    o = 6
    out = []
    try:
        for _ in range(count):
            name, o = bstring(payload, o)
            o += 1                                            # editing status
            nprops = _u16(payload, o)
            o += 2
            props = []
            for _ in range(nprops):
                pname, o = bstring(payload, o)
                ptype, pstatus = payload[o], payload[o + 1]
                o += 2
                if ptype == PROP_OBJECT:
                    value, o = _read_object(payload, o, objfmt)
                elif ptype == PROP_STRING:
                    value, o = bstring(payload, o)
                elif ptype == PROP_INT:
                    value, o = struct.unpack_from("<i", payload, o)[0], o + 4
                elif ptype == PROP_FLOAT:
                    value, o = struct.unpack_from("<f", payload, o)[0], o + 4
                elif ptype == PROP_BOOL:
                    value, o = payload[o], o + 1
                elif ptype == PROP_OBJECT_ARRAY:
                    n = _u32(payload, o)
                    o += 4
                    value = []
                    for _ in range(n):
                        item, o = _read_object(payload, o, objfmt)
                        value.append(item)
                elif ptype == PROP_STRING_ARRAY:
                    n = _u32(payload, o)
                    o += 4
                    value = []
                    for _ in range(n):
                        item, o = bstring(payload, o)
                        value.append(item)
                elif ptype in (PROP_INT_ARRAY, PROP_FLOAT_ARRAY):
                    n = _u32(payload, o)
                    fmt = "<%di" % n if ptype == PROP_INT_ARRAY else "<%df" % n
                    value = list(struct.unpack_from(fmt, payload, o + 4))
                    o += 4 + 4 * n
                elif ptype == PROP_BOOL_ARRAY:
                    n = _u32(payload, o)
                    value = list(payload[o + 4:o + 4 + n])
                    o += 4 + n
                else:
                    return version, objfmt, out, False            # struct (16) or a game this reader is not for
                props.append((pname, ptype, value, pstatus))
            out.append((name, 0, props))
    except (struct.error, IndexError):
        return version, objfmt, out, False
    return version, objfmt, out, True


@dataclass
class Attachment:
    """One (record, script) binding: what the plugin actually fills in for one attached script."""
    script: str
    plugin: str
    record_type: str
    form_id: int
    editor_id: str
    props: dict                            # name.casefold() -> (type, value)
    complete: bool

    @property
    def where(self) -> str:
        edid = f" ({self.editor_id})" if self.editor_id else ""
        return f"{self.plugin} {self.record_type} {self.form_id:08X}{edid}"


def read_plugin(path: Path, want_scripts: set | None = None):
    """(masters, attachments, stats) for one plugin.

    `stats` counts every VMAD the reader met, split into fully-read and partly-read, so the report can show a
    denominator instead of a claim. Only records whose scripts are wanted are kept when `want_scripts` is given.
    """
    data = path.read_bytes()
    masters: list[str] = []
    for rtype, form_id, body in iter_records(data):
        if rtype == b"TES4":
            for st, sd in iter_subrecords(body):
                if st == b"MAST":
                    masters.append(sd.split(b"\x00")[0].decode("utf-8", "replace"))
            break
    attachments: list[Attachment] = []
    stats = Counter()
    stats["records"] = 0
    for rtype, form_id, body in iter_records(data):
        stats["records"] += 1
        if rtype == b"TES4" or not body:
            continue
        edid = ""
        vmad = None
        for st, sd in iter_subrecords(body):
            if st == b"EDID" and not edid:
                edid = sd.split(b"\x00")[0].decode("utf-8", "replace")
            elif st == b"VMAD":
                vmad = sd
        if vmad is None:
            continue
        stats["vmad"] += 1
        version, objfmt, scripts, complete = read_vmad(vmad)
        stats["vmad_complete" if complete else "vmad_partial"] += 1
        for name, _status, props in scripts:
            if want_scripts is not None and name.casefold() not in want_scripts:
                continue
            attachments.append(Attachment(
                script=name, plugin=path.name, record_type=rtype.decode("latin-1", "replace"), form_id=form_id,
                editor_id=edid, props={n.casefold(): (t, v) for n, t, v, _s in props}, complete=complete))
    return masters, attachments, stats


# =========================================================================== the Papyrus source model
SCRIPT_RE = re.compile(r"^\s*scriptname\s+([A-Za-z_]\w*)(?:\s+extends\s+([A-Za-z_]\w*))?", re.I)
PROP_RE = re.compile(
    r"^\s*([A-Za-z_]\w*)\s*(\[\s*\])?\s+property\s+([A-Za-z_]\w*)\s*(?:=\s*([^;]*?))?\s*\bauto\b(.*)$", re.I)
PROP_PLAIN_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*(\[\s*\])?\s+property\s+([A-Za-z_]\w*)", re.I)
FUNC_RE = re.compile(r"^\s*(?:[A-Za-z_]\w*\s+)?(function|event)\s+([A-Za-z_]\w*)\s*\((.*)\)\s*$", re.I)
END_FUNC_RE = re.compile(r"^end(Function|Event)\b", re.I)
STATE_RE = re.compile(r"^\s*state\s+([A-Za-z_]\w*)\s*$", re.I)
DECL_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*(\[\s*\])?\s+([A-Za-z_]\w*)\s*(?:=\s*(.+))?$", re.I)
ASSIGN_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*(\+=|-=|\*=|/=|%=|=)\s*(.+)$")
IDENT_RE = re.compile(r"(?<![\w.])[A-Za-z_]\w*")


def strip_comment(line: str) -> str:
    """Drop a `;` comment, honouring double-quoted strings (a `;` inside a message is not a comment)."""
    out = []
    in_string = False
    for ch in line:
        if ch == '"':
            in_string = not in_string
        elif ch == ";" and not in_string:
            break
        out.append(ch)
    return "".join(out).rstrip()


@dataclass
class Property:
    name: str
    type: str
    array: bool
    auto: bool
    flags: set
    default: str
    line: int

    @property
    def is_object(self) -> bool:
        """A form reference, not a number: `int[]` is not an object, `Form[]` is."""
        return self.type.lower() not in PRIMITIVES


@dataclass
class Stmt:
    line: int
    text: str
    func: str | None
    state: str | None
    ifs: tuple


@dataclass
class Loop:
    start: int
    end: int
    cond: str
    func: str | None
    state: str | None
    body: list = field(default_factory=list)

    @property
    def cond_idents(self) -> set:
        return {m.group(0).casefold() for m in IDENT_RE.finditer(self.cond)}


@dataclass
class ScriptSource:
    path: Path
    name: str
    extends: str | None = None
    properties: list = field(default_factory=list)
    stmts: list = field(default_factory=list)
    loops: list = field(default_factory=list)
    functions: list = field(default_factory=list)      # [(name, kind, depth, state)]
    script_vars: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    decompiled: bool = False

    def func_of(self, line: int):
        for s in self.stmts:
            if s.line == line:
                return s.func
        return None


def parse_psc(path: Path, text: str, decompiled: bool = False) -> ScriptSource:
    """A deliberately small parser: only the shapes the checks need (properties, blocks, calls, assignments)."""
    src = ScriptSource(path=path, name=path.stem, decompiled=decompiled)
    src.lines = text.splitlines()
    func_stack: list[tuple[str, str]] = []
    state = None
    if_stack: list[str] = []
    loop_stack: list[Loop] = []
    in_block_comment = False
    in_doc = False

    for idx, raw in enumerate(src.lines, start=1):
        text_l = strip_comment(raw).strip()
        if in_doc:
            if "}" in raw:
                in_doc = False
            continue
        if in_block_comment:
            if ";/" in raw:
                in_block_comment = False
            continue
        if text_l.startswith(";/"):
            if ";/" not in text_l[2:]:
                in_block_comment = True
            continue
        if text_l.startswith("{"):
            if "}" not in text_l:
                in_doc = True
            continue
        if not text_l:
            continue

        m = SCRIPT_RE.match(text_l)
        if m:
            src.name = m.group(1)
            src.extends = m.group(2)
            continue

        m = PROP_RE.match(text_l)
        if m:
            flags = {w.casefold() for w in re.findall(r"[A-Za-z]+", m.group(5) or "")}
            src.properties.append(Property(name=m.group(3), type=m.group(1), array=bool(m.group(2)), auto=True,
                                           flags=flags, default=(m.group(4) or "").strip(), line=idx))
            continue
        m = PROP_PLAIN_RE.match(text_l)
        if m:
            # Declared WITHOUT `auto`: it has a getter/setter, and the CK cannot fill it. Not a binding.
            src.properties.append(Property(name=m.group(3), type=m.group(1), array=bool(m.group(2)), auto=False,
                                           flags=set(), default="", line=idx))
            continue

        m = STATE_RE.match(text_l)
        if m:
            state = m.group(1)
            continue
        if re.match(r"^endState\b", text_l, re.I):
            state = None
            continue

        m = FUNC_RE.match(text_l)
        if m:
            func_stack.append((m.group(1).casefold(), m.group(2)))
            src.functions.append((m.group(2), m.group(1).casefold(), len(func_stack), state))
            continue
        if END_FUNC_RE.match(text_l):
            if func_stack:
                func_stack.pop()
            continue

        if re.match(r"^if\b", text_l, re.I):
            if_stack.append(text_l[2:].strip())
            continue
        if re.match(r"^elseIf\b", text_l, re.I):
            if if_stack:
                if_stack[-1] = text_l[6:].strip()
            continue
        if re.match(r"^else\b", text_l, re.I):
            if if_stack:
                if_stack[-1] = "(else) " + if_stack[-1]
            continue
        if re.match(r"^endif\b", text_l, re.I):
            if if_stack:
                if_stack.pop()
            continue
        if re.match(r"^while\b", text_l, re.I):
            loop_stack.append(Loop(start=idx, end=idx, cond=text_l[5:].strip(),
                                   func=func_stack[-1][1] if func_stack else None, state=state))
            src.loops.append(loop_stack[-1])
            continue
        if re.match(r"^endWhile\b", text_l, re.I):
            if loop_stack:
                loop_stack.pop().end = idx
            continue

        stmt = Stmt(line=idx, text=text_l, func=func_stack[-1][1] if func_stack else None,
                    state=state, ifs=tuple(if_stack))
        src.stmts.append(stmt)
        for loop in loop_stack:
            loop.body.append(stmt)
        if not func_stack:
            m = DECL_RE.match(text_l)
            if m and m.group(1).casefold() in (FORM_TYPES | PRIMITIVES):
                src.script_vars.append((m.group(3), m.group(1).casefold()))
    return src


# =========================================================================== findings
@dataclass
class Finding:
    check: str
    tier: str
    mod: str
    script: str
    line: int | None
    function: str | None
    what: str
    evidence: str
    detail: str
    fix: str
    source_path: str = ""
    log_entries: int = 0
    log_function_hits: int = 0
    log_shapes: list = field(default_factory=list)
    is_new: bool | None = None          # None = no baseline was given

    @property
    def fingerprint(self) -> str:
        """A key that survives a re-run and a line shift: the check, the script, the function and the finding's own
        words with every number removed (line numbers, counts). Two runs of an unchanged mod give the same keys; a
        fixed finding disappears and a new one gets a new key, which is what suppression and the diff mode need."""
        words = re.sub(r"\d+", "#", self.what)
        raw = "|".join((self.check, self.script.casefold(), (self.function or "").casefold(), words))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]

    @property
    def sort_key(self):
        return (TIERS.index(self.tier), -self.log_function_hits, -self.log_entries, self.mod,
                self.script, self.line or 0)

    def as_dict(self):
        return {
            "check": self.check, "tier": self.tier, "mod": self.mod, "script": self.script, "line": self.line,
            "function": self.function, "what": self.what, "evidence": self.evidence, "detail": self.detail,
            "fix": self.fix, "source": self.source_path, "log_entries": self.log_entries,
            "log_function_hits": self.log_function_hits, "log_shapes": self.log_shapes,
            "fingerprint": self.fingerprint, "new": self.is_new,
        }


TIER_MEANING = {
    "DEFINITE": "provable from the files: this will misfire in game",
    "LIKELY": "the shape is right and the usual escape clause is absent; one look decides",
    "REVIEW": "a pattern worth a look; it may be deliberate",
}

CHECKS_NOT_RUN = (
    ("A4", "alias with no fill path: quest alias filling is CK-side and condition/location driven, so a static "
           "'nothing can fill this' verdict is not provable from the files"),
    ("B6", "whole-script stuck-state dataflow: reported as B7 evidence instead, because alone it fires on most "
           "well-written mods"),
    ("C11", "state not restored on load: named inside the B7 finding that depends on it (a B7 flag that OnLoad "
            "never re-initialises is the same defect seen from the other end)"),
    ("C12", "OnInit work that depends on other mods: game-start ordering is not visible in the files"),
)


def has_guard(stmt: Stmt, name: str) -> bool:
    """True when some enclosing `if` mentions the identifier -- a real None check, or at least an attempt."""
    pat = re.compile(r"(?<![\w.])%s\b" % re.escape(name), re.I)
    return any(pat.search(cond) for cond in stmt.ifs)


def mentions(text: str, name: str) -> bool:
    return re.search(r"(?<![\w.])%s\b" % re.escape(name), text, re.I) is not None


def calls_on(text: str, name: str) -> str | None:
    """The method called ON the identifier (`ArnleifChest.GetItemCount(...)` -> GetItemCount)."""
    m = re.search(r"(?<![\w.])%s\s*\.\s*([A-Za-z_]\w*)\s*\(" % re.escape(name), text, re.I)
    return m.group(1) if m else None


def assigned_line(sources: list, name: str):
    """(line, script) for the first assignment TO the identifier (`X = ...`, `X += ...`, `Obj.X = ...`)."""
    for src in sources:
        for s in src.stmts:
            m = ASSIGN_RE.match(s.text)
            if m and m.group(1).casefold() == name.casefold():
                return s.line, src
            m = re.match(r"^\s*[A-Za-z_]\w*\s*\.\s*([A-Za-z_]\w*)\s*=", s.text)
            if m and m.group(1).casefold() == name.casefold():
                return s.line, src
    return None, None


# =========================================================================== the checks
def ancestor_chain(src: ScriptSource, all_scripts: dict):
    """([ancestors, nearest first], complete) for a script's `extends` chain.

    MEASURED, and the reason this exists: a VMAD script entry lists a script's INHERITED properties too. Last Seed's
    `_Seed_AlcoholSystem` extends `_Seed_AlcoholBaseSystem`, and its record binds 543 properties the child never
    declares -- all of them the parent's. Without this walk A3 fires 543 times on a perfectly good mod: a check that
    is technically correct and practically useless. `complete` is False when the chain leaves the scripts in scope,
    which is the difference between "stale .pex" and "parent not shipped".
    """
    out, seen = [], {src.name.casefold()}
    parent = src.extends
    while parent:
        key = parent.casefold()
        if key in seen:
            return out, False                                  # a cycle, or a script extending itself
        seen.add(key)
        ancestor = all_scripts.get(key)
        if ancestor is None:
            return out, False                                  # parent not shipped: cannot tell stale from inherited
        out.append(ancestor)
        parent = ancestor.extends
    return out, True


def build_assignment_index(scripts: dict):
    """{property_name: [(script, line)]} for every assignment in scope, whether bare (`X = ...`) or through another
    object (`GetFatigueSystem().attributeSpells = new Spell[6]`).

    MEASURED: Last Seed 2026 assigns `attributeSpells` in `_Seed_FatigueSystem` (line 96) but declares it in the parent
    `_Seed_AttributeSystem`, which is also attached to a record of its own. Chain-local assignment detection called all
    five of those properties DEFINITE -- they are runtime-filled, exactly as the base class intends.
    """
    index: dict = defaultdict(list)
    for src in scripts.values():
        for s in src.stmts:
            target = None
            m = ASSIGN_RE.match(s.text)
            if m:
                target = m.group(1)
            else:
                m = re.match(r"^\s*[A-Za-z_]\w*\s*\.\s*([A-Za-z_]\w*)\s*=", s.text)
                if m:
                    target = m.group(1)
            if target and (src, s.line) not in index[target.casefold()]:
                index[target.casefold()].append((src, s.line))
    return index


def function_calls(src: ScriptSource, name: str):
    """Statements in `src` that call the function `name` (`Foo()`, `self.Foo()`, `Obj.Foo()` is NOT a same-script call)."""
    pat = re.compile(r"(?<![\w.])(?:self\s*\.\s*)?%s\s*\(" % re.escape(name), re.I)
    return [s for s in src.stmts if pat.search(s.text)]


def caller_verdict(src: ScriptSource, func: str | None, prop: str, matcher=None) -> str:
    """How a use inside `func` is reached: 'entry' (an event, or no function), 'guarded-at-callers', 'external'
    (nothing in this script calls it), or 'unguarded'.

    MEASURED on Campfire 2026: its optional assets are used in `PlaceObject_SitFurniture1()` and the GUARD lives at the
    call site (`if FireAsset_SitFurniture1 && PositionRef_SitFurniture1`). Reading the use alone called 80 of those
    DEFINITE -- technically "used with no None check on that line" and completely wrong about the mod.
    """
    if not func:
        return "entry"
    kinds = {name.casefold(): kind for name, kind, _d, _s in src.functions}
    if kinds.get(func.casefold()) == "event":
        return "entry"
    calls = function_calls(src, func)
    if not calls:
        return "external"                                  # public API, or called from another script

    def guarded(stmt: Stmt) -> bool:
        # A5 passes a matcher ("does any enclosing if mention this plugin name?"); everything else asks about a
        # property identifier. Same question, same answer path.
        if matcher is not None:
            return any(matcher(cond) for cond in stmt.ifs)
        return has_guard(stmt, prop)

    return "guarded-at-callers" if all(guarded(s) for s in calls) else "unguarded"


def check_bindings(mod: str, scripts: dict, attachments: dict, findings: list, counts: Counter,
                   all_scripts: dict | None = None, assignment_index: dict | None = None):
    """A1/A2/A3. The Last Seed check, and the only one that needs the plugin.

    Three de-duplication rules, each measured against a real mod and each the difference between a report and noise:

    1. Group by the script that DECLARES a property. The VMAD lists inherited properties on the child's record, so a
       base script's property has to be looked up through the `extends` chain -- and then reported once, not once per
       attached child (Last Seed's `_Seed_HungerSystem_Follower1/2/3` printed the same defect three times).
    2. Blank on SOME records and filled on others is an OPTIONAL property, not a defect (Campfire 2026: 324 of its 651
       property slots; treating them as defects produced 459 false findings).
    3. A property used in a function whose every caller guards it is not a defect (Campfire's asset layer again: the
       guard sits at the call site, not around the use).

    What survives all three is a property that is blank on EVERY record it is attached to and reached without a guard.
    That is the Last Seed shape, and it stays an individual finding: there are few of them and each one is a bug.
    """
    all_scripts = all_scripts or scripts
    groups: dict = {}
    meta = []
    unused_by_owner: dict = defaultdict(list)
    optional_by_owner: dict = defaultdict(list)
    definite: list = []
    filled_by_owner: dict = defaultdict(list)
    guarded_by_owner: dict = defaultdict(list)
    external_by_owner: dict = defaultdict(list)

    for key, src in scripts.items():
        attached = attachments.get(key)
        chain, chain_complete = ancestor_chain(src, all_scripts)
        if attached and not all(a.complete for a in attached):
            counts["bindings_partly_read"] += 1
        owned = ([(src, p) for p in src.properties if p.auto]
                 + [(o, p) for o in chain for p in o.properties if p.auto])
        if not owned:
            continue
        if attached:
            counts["scripts_declaring_properties"] += 1
        else:
            counts["scripts_without_attachment"] += 1
        code = [src] + chain
        meta.append((src, attached, {p.name.casefold() for _o, p in owned}, chain_complete))
        for owner, prop in owned:
            g = groups.setdefault((owner.name.casefold(), prop.name.casefold()),
                                  {"owner": owner, "prop": prop, "attached": [], "code": code})
            if attached:
                g["attached"].append((src, attached))

    for g in groups.values():
        owner, prop = g["owner"], g["prop"]
        if not g["attached"]:
            continue                                    # attached nowhere: not judgeable, counted above
        counts["properties_checked"] += 1
        if not prop.is_object:
            counts["property_non_object"] += 1
            continue
        unbound: list = []
        total = 0
        for _script, atts in g["attached"]:
            for a in atts:
                total += 1
                entry = a.props.get(prop.name.casefold())
                if entry is None:
                    if a.complete:
                        unbound.append(("absent", a))
                    continue
                ptype, value = entry
                if ptype == PROP_OBJECT:
                    form_id, alias = value
                    if form_id == NULL_FORM and alias == NULL_ALIAS:
                        unbound.append(("null", a))
                    elif form_id == NULL_FORM and alias >= 0:
                        counts["properties_bound_by_alias"] += 1
        if not unbound:
            counts["properties_bound"] += 1
            continue
        counts["properties_unbound"] += 1
        if len(unbound) < total:
            counts["properties_optional"] += 1
            optional_by_owner[owner.name].append((owner, prop))
            continue
        first_script = g["attached"][0][0]
        code = g["code"]
        fill_line, fill_owner = assigned_line(code, prop.name)
        if fill_line is None and assignment_index:
            hits = assignment_index.get(prop.name.casefold())
            if hits:
                fill_owner, fill_line = hits[0]          # filled from another script, or from a descendant
        uses = [(c, s) for c in code for s in c.stmts if mentions(s.text, prop.name)]
        origin = "" if owner is first_script else f" (declared in parent {owner.name})"
        where = ", ".join(f"{kind} on {a.where}" for kind, a in unbound[:3])
        if fill_line is not None:
            counts["properties_excused_runtime_filled"] += 1
            filled_by_owner[owner.name].append((prop, fill_line, fill_owner, where))
            continue
        if not uses:
            counts["properties_unused"] += 1
            unused_by_owner[owner.name].append((owner, prop))
            continue
        unguarded = [(c, s) for c, s in uses if not has_guard(s, prop.name)]
        if not unguarded:
            counts["properties_guarded"] += 1
            guarded_by_owner[owner.name].append((prop, uses[0][1], where))
            continue
        first_src, first = unguarded[0]
        method = calls_on(first.text, prop.name)
        verdicts = {caller_verdict(c, s.func, prop.name) for c, s in unguarded}
        use_line = (f"{first_src.name}.{first.func}():{first.line}: `{first.text[:110]}`")
        if verdicts == {"guarded-at-callers"}:
            counts["properties_guarded_at_callers"] += 1
            guarded_by_owner[owner.name].append((prop, first, where, "callers"))
            continue
        if verdicts == {"external"}:
            counts["properties_external"] += 1
            external_by_owner[owner.name].append((prop, first_src, first, where))
            continue
        counts["definite"] += 1
        definite.append({
            "prop": prop, "origin": origin, "where": where, "src": first_src, "stmt": first,
            "method": method, "uses": len(unguarded), "script": first_script.name, "use_line": use_line,
        })

    # ---- A2, the product: a property blank on every record it is on, reached without a guard.
    for d in definite:
        findings.append(Finding(
            check="A2", tier="DEFINITE", mod=mod, script=d["script"], line=d["stmt"].line,
            function=d["stmt"].func,
            what=f"`{d['prop'].name}`{d['origin']} is never bound, and is used with no None check",
            evidence="MEASURED",
            detail=(f"{d['where']} | {d['uses']} unguarded use(s), first at {d['use_line']}"
                    + (f" | calls {d['method']}() on it -- the log will say 'Cannot call {d['method']}() on a None "
                       f"object'" if d["method"] else
                       " | passed as an argument, so the None travels into the callee's own checks")),
            fix=f"bind `{d['prop'].name}` in the CK, or wrap every use in `if {d['prop'].name}`",
            source_path=str(d["src"].path)))

    # ---- the rest, one aggregate per declaring script: same shape repeated N times is one fact, not N.
    def _names(items, getter=lambda i: i[0].name):
        names = [getter(i) for i in items]
        return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")

    for owner_name, items in unused_by_owner.items():
        owner, first = items[0]
        findings.append(Finding(
            check="A1", tier="REVIEW", mod=mod, script=owner_name, line=first.line, function=None,
            what=f"{len(items)} property/properties in {owner_name} are never bound and never used ({_names(items[0:])})",
            evidence="MEASURED", source_path=str(owner.path),
            detail=("Blank CK slots that nothing dereferences: no run-time error, but either dead weight or a feature "
                    "that was cut."),
            fix="bind them, or delete them and recompile"))

    for owner_name, items in optional_by_owner.items():
        owner, first = items[0]
        findings.append(Finding(
            check="A1", tier="REVIEW", mod=mod, script=owner_name, line=first.line, function=None,
            what=f"{len(items)} properties in {owner_name} are blank on some records and filled on others "
                 f"({_names(items)})",
            evidence="MEASURED", source_path=str(owner.path),
            detail=("That is what an optional property looks like, and it is normal -- listed so the count stays "
                    "visible. Only a property blank on EVERY record was checked for a None-guard defect."),
            fix="nothing, if blank is a supported state for these records"))

    for owner_name, items in filled_by_owner.items():
        prop, line, where_src, _where = items[0]
        findings.append(Finding(
            check="A1", tier="REVIEW", mod=mod, script=owner_name, line=line, function=where_src.func_of(line),
            what=f"{len(items)} properties in {owner_name} are unbound in the plugin and filled at run time "
                 f"({_names(items)})",
            evidence="MEASURED", source_path=str(where_src.path),
            detail=(f"The Campfire pattern: {where_src.name} assigns them (line {line} for `{prop.name}`), so the CK "
                    f"slot is meant to be empty. Only a problem if a code path reads one before its assignment."),
            fix="nothing, unless something reads one before the assignment"))

    for owner_name, items in guarded_by_owner.items():
        prop, first, _where = items[0][:3]
        at_callers = len(items[0]) == 4
        findings.append(Finding(
            check="A1", tier="LIKELY", mod=mod, script=owner_name, line=first.line, function=first.func,
            what=f"{len(items)} properties in {owner_name} are never bound and only used behind a None guard "
                 f"({_names(items)})",
            evidence="MEASURED", source_path=str(next(a for a in all_scripts.values()
                                                      if a.name.casefold() == owner_name.casefold()).path),
            detail=(f"{'Every caller of the function is guarded' if at_callers else 'Every use is guarded'}, so no "
                    f"error reaches the log -- the guarded branch simply never runs. Correct if the guard is the "
                    f"intended off-switch; a silently dead feature if the property was supposed to be set."),
            fix="bind them in the CK, or leave the guard as the intended switch"))

    for owner_name, items in external_by_owner.items():
        prop, src_first, first, _where = items[0]
        funcs = sorted({s.func for _p, _c, s, _w in items if s.func})
        findings.append(Finding(
            check="A1", tier="REVIEW", mod=mod, script=owner_name, line=first.line, function=first.func,
            what=f"{len(items)} properties in {owner_name} are never bound and used only in functions nothing in "
                 f"this script calls ({_names(items)})",
            evidence="MEASURED", source_path=str(src_first.path),
            detail=(f"First use at {src_first.name}.{first.func}():{first.line}. No local caller exists for "
                    f"{', '.join(f'{f}()' for f in funcs[:3])}, so the None guard may sit in the calling script or in "
                    f"a `CallFunction` by name -- follow the caller before believing this is a defect."),
            fix=f"find the caller and check it guards `{prop.name}`, or bind the property"))

    # ---- A3: the plugin fills a property nothing in the `extends` chain declares, and only when the WHOLE chain was
    # shipped -- an unresolvable parent is not evidence of staleness.
    for src, attached, known_names, chain_complete in meta:
        if not attached or not all(a.complete for a in attached):
            continue
        undeclared = sorted({pname for a in attached for pname, (ptype, _v) in a.props.items()
                             if ptype == PROP_OBJECT and pname not in known_names})
        if not undeclared:
            continue
        if not chain_complete:
            counts["a3_excused_parent_not_shipped"] += 1
            continue
        counts["vmad_props_undeclared_in_source"] += len(undeclared)
        shown = ", ".join(undeclared[:5]) + (f" and {len(undeclared) - 5} more" if len(undeclared) > 5 else "")
        findings.append(Finding(
            check="A3", tier="REVIEW", mod=mod, script=src.name, line=None, function=None,
            what=f"{len(undeclared)} property/properties are filled in the plugin but declared nowhere in this "
                 f"script's inheritance chain ({shown})",
            evidence="MEASURED",
            detail=(f"{attached[0].where} binds them, and the whole `extends` chain was available to check against. "
                    f"Either the installed .pex is a different build from the .psc beside it -- how a release ships "
                    f"the wrong script -- or the source is missing a property block."),
            fix="diff the .pex against the .psc (Champollion), or add the missing property block",
            source_path=str(src.path)))


def check_soft_dependencies(mod: str, scripts: dict, own_plugins: set, findings: list, counts: Counter,
                            active: set | None = None, soft_calls: dict | None = None,
                            attachments: dict | None = None, hard_masters: dict | None = None):
    """A5: GetFormFromFile against another plugin. The toolkit's 'own your records' rule, made mechanical.

    An OPTIONAL integration checks for the plugin first (`Game.GetModByName("X.esp")`, or the mod's own
    `isFrostfallLoaded` flag) and that is correct code, not a defect -- measured on Last Seed, where 67 of 73 calls
    were guarded that way. Reporting those would have buried the six real DEFINITE findings under them.
    """
    for src in scripts.values():
        body = "\n".join(src.lines)
        for s in src.stmts:
            if "getformfromfile" not in s.text.casefold():
                continue
            m = re.search(r'getformfromfile\s*\(\s*[^,]+,\s*"([^"]+)"', s.text, re.I)
            if not m:
                continue
            counts["getformfromfile_calls"] += 1
            plugin = m.group(1)
            if plugin.casefold() in own_plugins or plugin.casefold() in BASE_MASTERS:
                counts["getformfromfile_own"] += 1
                continue
            if hard_masters is not None and plugin.casefold() in hard_masters[src.name.casefold()]:
                # A master of every plugin that runs this script: the game does not load the script without it, so
                # the call cannot return None for the reason A5 exists (the other mod is absent). The call site is
                # still recorded, so a log that shows the plugin missing keeps its evidence.
                if soft_calls is not None:
                    soft_calls.setdefault(plugin.casefold(), []).append((src.name, s.line, False))
                counts["getformfromfile_hard_master"] += 1
                continue
            stem = plugin.rsplit(".", 1)[0]
            tokens = [t for t in re.split(r"[^A-Za-z0-9]+", stem)
                      if len(t) > 4 and t.casefold() not in {"patch", "main", "update", "core", "json", "plugin"}]
            guarded = bool(re.search(r'GetModByName\s*\(\s*"%s"' % re.escape(plugin), body, re.I))
            if not guarded:
                guarded = any(t.casefold() in cond.casefold() for cond in s.ifs for t in tokens)
            if not guarded:
                guarded = any(st.func in (s.func, None) and re.match(r"^if\b", st.text, re.I)
                              and any(t.casefold() in st.text.casefold() for t in tokens)
                              for st in src.stmts if st.line < s.line)
            if not guarded:
                # The guard may sit at the CALL SITE: Last Seed's `getBathingInSkyrimMessage()` fetches four globals
                # unguarded and is only called from `if ...isBathingInSkyrimLoaded`. Measured: this clause alone
                # accounts for most of that script's 19 GetFormFromFile calls.
                def mentions_plugin(cond: str, _tokens=tuple(t.casefold() for t in tokens)) -> bool:
                    return any(t in cond.casefold() for t in _tokens)

                guarded = caller_verdict(src, s.func, plugin, matcher=mentions_plugin) == "guarded-at-callers"
            if not guarded:
                # An availability PROBE is the guard itself: `isFooLoaded = Game.GetFormFromFile(0x800, "Foo.esp")` stores
                # the answer in a flag, and `If Game.GetFormFromFile(...)` tests it on the spot. Measured on Wild
                # Instincts: the HiS/Hunterborn "is X installed" blocks were reported as unguarded DEFINITE findings.
                lhs = re.match(r"^\s*(?:[A-Za-z_][\w:\[\]]*\s+)?([A-Za-z_][\w.]*)\s*=\s*\(?\s*Game\s*\.\s*GetFormFromFile",
                               s.text, re.I)
                flag = bool(lhs and re.search(r"load|install|present|exist|enabled|detect|found|avail", lhs.group(1), re.I))
                if flag or re.match(r"^\s*(?:else\s*)?if\b", s.text, re.I):
                    guarded = True
                    counts["getformfromfile_probes"] += 1
            if soft_calls is not None:
                soft_calls.setdefault(plugin.casefold(), []).append((src.name, s.line, guarded))
            if guarded:
                counts["getformfromfile_guarded"] += 1
                continue
            absent = active is not None and plugin.casefold() not in active
            present = active is not None and not absent
            # A script no record in the plugins read attaches to may be dead code (a stale copy in a BSA) or a library
            # called by other scripts. "Absent" is then a lead, not a fact: LIKELY, and the report says why.
            detached = attachments is not None and src.name.casefold() not in attachments
            if detached:
                counts["getformfromfile_detached"] += 1
            if absent:
                counts["getformfromfile_absent_in_profile"] += 1
            findings.append(Finding(
                check="A5", tier="DEFINITE" if (absent and not detached) else "LIKELY", mod=mod, script=src.name,
                line=s.line,
                function=s.func,
                what=(f'`GetFormFromFile(..., "{plugin}")` borrows a record from a plugin that is NOT in the active '
                      f'load order' if absent else
                      f'`GetFormFromFile(..., "{plugin}")` borrows a record from another plugin'),
                evidence="MEASURED" if (absent and not detached) else "READ",
                detail=(("The plugin is not active in the profile this run was given, and nothing guards the call, so "
                         "it returns None here and now with no error and the feature silently does not work."
                         + (" BUT this script is attached to no record in the plugins read: it may be dead code (for "
                            "example a stale copy inside a BSA) or a library other scripts call, so check that it "
                            "runs before believing it." if detached else ""))
                        if absent else
                        ("When that plugin is absent the call returns None with no error and the feature silently "
                         "does not work -- the failure mode the toolkit's own 'own your records' rule exists for."
                         + (" The plugin IS active in the profile given, so it works on this install and breaks on one "
                            "without it." if present else ""))),
                fix="copy the record into this plugin instead of fetching it at run time",
                source_path=str(src.path)))


def check_loops(mod: str, scripts: dict, findings: list, counts: Counter):
    """B8 (no wait, no progress) and B7 (times out, carries on)."""
    for src in scripts.values():
        for loop in src.loops:
            counts["loops"] += 1
            body_text = " ".join(s.text for s in loop.body)
            has_wait = bool(re.search(r"(?<![\w.])(Utility\s*\.\s*)?Wait\s*\(", body_text, re.I)
                            or re.search(r"RegisterForSingle\w+\s*\(", body_text, re.I))
            counter = None
            bounds = set()
            for m in re.finditer(r"(?<![\w.])([A-Za-z_]\w*)\s*(<|<=|>|>=)\s*([A-Za-z_][\w.]*|[0-9.]+)", loop.cond):
                counter = m.group(1).casefold()
                if re.match(r"[A-Za-z_]", m.group(3)):
                    bounds.add(m.group(3).casefold())
            idents = loop.cond_idents - {"utility", "self", "true", "false", "none", "new"}
            if counter:
                idents.discard(counter)
            # The other side of a counter comparison (`stp < nGrow`) is a bound, not something the loop waits for,
            # as long as the body writes the counter and never the bound: a loop that only counts to it (an animation
            # in steps) waits on nothing. A flag beside it (`!done && i < limit`) stays a waited-on condition, and so
            # does a comparison whose left side only an event moves (`loaded < expected`).
            counts_itself = bool(counter) and bool(re.search(
                r"(?<![\w.])%s\s*(\+=|-=|\*=|/=|\+\+|--|=(?!=))" % re.escape(counter), body_text, re.I))
            for bound in (bounds if counts_itself else ()):
                if not re.search(r"(?<![\w.])%s\s*(\+=|-=|\*=|/=|\+\+|--|=(?!=))" % re.escape(bound), body_text, re.I):
                    idents.discard(bound)
            progresses = False
            for ident in (idents | {counter} if counter else idents):
                if re.search(r"(?<![\w.])%s\s*(\+=|-=|\*=|/=|\+\+|--|=)" % re.escape(ident), body_text, re.I):
                    progresses = True
            exits_early = bool(re.search(r"(?<![\w.])return\b", body_text, re.I))
            body_calls = bool(re.search(r"[A-Za-z_]\w*\s*\(", body_text))
            if not has_wait and not progresses and not exits_early:
                counts["loops_without_wait"] += 1
                findings.append(Finding(
                    # A body that CALLS something could change the condition in a function this parser cannot follow
                    # (and, for an empty body, there is nothing to follow at all) -- so the tier says which it is.
                    check="B8", tier="REVIEW" if body_calls else "LIKELY", mod=mod, script=src.name,
                    line=loop.start, function=loop.func,
                    what=("loop has no wait and no write to its own condition"
                          if not body_calls else
                          "loop has no wait; nothing in the body writes its condition, only calls"),
                    evidence="READ",
                    detail=(f"`while {loop.cond}` at line {loop.start}, body of {loop.end - loop.start} line(s), no "
                            f"Utility.Wait, no assignment to anything in the condition, no return."
                            + (" It calls out, and Papyrus does not yield at a call either -- only at a Wait -- so this "
                               "spins unless that call itself waits. Review, not a verdict." if body_calls else
                               " Nothing in the body can change it, so this spins until the thread is killed.")),
                    fix="add `Utility.Wait(0.1)` to the body, or make the condition provably progress",
                    source_path=str(src.path)))
                continue
            if not (has_wait and idents):
                counts["wait_loops_counter_only"] += 1 if has_wait else 0
                continue
            after = [s for s in src.stmts if s.func == loop.func and s.line > loop.end]
            verified = False
            for s in after[:8]:
                if re.match(r"^if\b", s.text, re.I):
                    if any(mentions(s.text, v) for v in idents) or (counter and mentions(s.text, counter)):
                        verified = True
                if re.match(r"^(while|return)\b", s.text, re.I):
                    break
            if verified:
                continue
            names = ", ".join(sorted(idents))
            if exits_early:
                # The timeout branch leaves the function (`return`), so the code does NOT carry on as if it had
                # succeeded -- the Campfire shape needs a loop that falls through. What can still go wrong is the
                # flag it waited on staying set, which no static pass can see through a call. A lead, not a verdict.
                counts["wait_loops_return_on_timeout"] += 1
                findings.append(Finding(
                    check="B7", tier="REVIEW", mod=mod, script=src.name, line=loop.start, function=loop.func,
                    what=f"wait loop on `{names}` leaves the function when it times out",
                    evidence="INFERRED",
                    detail=(f"`while {loop.cond}` (line {loop.start}) waits on {names} and the body contains a "
                            "`return`, so a timeout does not fall through as if it had succeeded. Check that "
                            "whatever the loop was waiting on (a queued/locked flag) is reset before it returns, "
                            "or the next call waits the full timeout again." + _reinit_note(src, idents)),
                    fix="reset the flag the loop waits on (or the objects behind it) before the `return`",
                    source_path=str(src.path)))
                continue
            counts["wait_loops_unverified"] += 1
            script_level = sorted(v for v in idents if v in {n.casefold() for n, _t in src.script_vars})
            scope_note = (f" {', '.join(script_level)} is a script-level variable, so whatever it is stuck at is saved "
                          f"with the game." if script_level else "")
            findings.append(Finding(
                check="B7", tier="LIKELY", mod=mod, script=src.name, line=loop.start, function=loop.func,
                what=f"wait loop on `{names}` can time out, and the code carries on as if it succeeded",
                evidence="INFERRED",
                detail=(f"`while {loop.cond}` (line {loop.start}) waits on {names}"
                        + (f" with counter `{counter}`" if counter else "") + ". Nothing after the loop tests "
                        + f"{names}" + (f" or `{counter}`" if counter else "")
                        + " before the next statement runs, so a timeout is indistinguishable from success -- the "
                          "Campfire placement-lock shape, where a lost event leaves the flag set for the rest of the "
                          "save." + scope_note + _reinit_note(src, idents)),
                fix="after the loop, `if !flag ... return` (or reset the flag) so a timeout cannot look like a win",
                source_path=str(src.path)))


def _reinit_note(src: ScriptSource, idents: set) -> str:
    """C11 folded in: does a load handler ever re-initialise the flag this loop waits on?"""
    handlers = [s for s in src.stmts if s.func and re.match(r"On(Load|Init|PlayerLoadGame)$", s.func, re.I)]
    if not handlers:
        return "  This script has no OnLoad/OnInit handler, so nothing clears it on a reload either."
    touched = [s for s in handlers
               if any(re.search(r"(?<![\w.])%s\s*=" % re.escape(v), s.text, re.I) for v in idents)]
    if touched:
        return f"  OnLoad/OnInit does reset it (line {touched[0].line}), so a reload clears the stuck state."
    return "  No OnLoad/OnInit handler in this script resets it, so the stuck state survives a reload."


def check_timers(mod: str, scripts: dict, findings: list, counts: Counter, all_scripts: dict | None = None):
    """B10: one-shot timers never re-armed, repeating ones stacked, and none ever unregistered."""
    all_scripts = all_scripts or scripts
    for src in scripts.values():
        chain, _complete = ancestor_chain(src, all_scripts)
        regs = defaultdict(list)
        for s in src.stmts:
            for m in re.finditer(r"(?<![\w.])(RegisterFor(?:Single)?Update(?:GameTime)?)\s*\(", s.text, re.I):
                regs[m.group(1).casefold()].append(s)
        if not regs:
            continue
        counts["scripts_with_timers"] += 1
        # An OnUpdate handler in a PARENT script counts: a base class that arms a timer and lets the child handle the
        # ticks is a normal Papyrus shape, and `_Seed_AlcoholSystem` does exactly that.
        has_update_handler = any(re.match(r"OnUpdate(GameTime)?$", name, re.I)
                                 for script in [src] + chain for name, _k, _d, _s in script.functions)
        for kind, sites in regs.items():
            in_handler = [s for s in sites if s.func and re.match(r"OnUpdate(GameTime)?$", s.func, re.I)]
            if in_handler:
                continue                                       # re-armed where it should be
            if kind == "registerforupdate":
                if not re.search(r"UnregisterForUpdate\s*\(", "\n".join(src.lines), re.I):
                    findings.append(Finding(
                        check="B10", tier="REVIEW", mod=mod, script=src.name, line=sites[0].line,
                        function=sites[0].func,
                        what="a repeating timer is registered and never unregistered anywhere",
                        evidence="READ",
                        detail=("No `UnregisterForUpdate` in this script. If this is an ability or a player-attached "
                                "script rather than a quest, the timer follows the actor into every save."),
                        fix="unregister in OnUnload, or when the system stops",
                        source_path=str(src.path)))
                continue
            if has_update_handler:
                continue                                       # armed elsewhere and re-armed in the handler: fine
            counts["one_shot_timers_unarmed"] += 1
            findings.append(Finding(
                check="B10", tier="REVIEW", mod=mod, script=src.name, line=sites[0].line, function=sites[0].func,
                what="a one-shot timer is registered outside OnUpdate, and this script has no OnUpdate handler",
                evidence="READ",
                detail=(f"`{kind}` fires once. There is no OnUpdate/OnUpdateGameTime in this script, so nothing "
                        f"re-arms it: if the intent was a poller it stops after one tick. (Deliberate for a delayed "
                        f"one-off, so review rather than assume.)"),
                fix="re-register from OnUpdate if this was meant to repeat",
                source_path=str(src.path)))


STORAGE_ADD = re.compile(r"\.(X?ListAdd|SetFormValue|SetIntValue|SetStringValue|SetFltValue|SetObj|Add|Insert)\s*\(")
STORAGE_DEL = re.compile(r"\.(X?ListRemove|ListClear|Clear|Erase|Delete|Remove|RemoveFormValue|RemoveIntValue)\s*\(")


def check_storage_growth(mod: str, scripts: dict, findings: list, counts: Counter):
    """C13: StorageUtil / JContainers state that only ever grows. Save bloat with no visible symptom."""
    for src in scripts.values():
        body = "\n".join(src.lines)
        if not re.search(r"StorageUtil|JArray|JMap|JFormDB|JDB\.", body, re.I):
            continue
        counts["scripts_with_storage"] += 1
        adds = STORAGE_ADD.findall(body)
        dels = STORAGE_DEL.findall(body)
        if not adds:
            continue
        if dels:
            counts["storage_balanced"] += 1
            continue
        keys = re.findall(r'StorageUtil\.\w+\s*\([^,)]*,\s*"([^"]+)"', body)
        counts["storage_add_only"] += 1
        findings.append(Finding(
            check="C13", tier="REVIEW", mod=mod, script=src.name,
            line=next((s.line for s in src.stmts if STORAGE_ADD.search(s.text)), None), function=None,
            what=f"persisted storage state is only ever added ({len(adds)} add site(s), 0 removals)",
            evidence="READ",
            detail=("No remove/clear for " + (", ".join(sorted(set(keys))[:3]) if keys else "these keys")
                    + " anywhere in this script. Persisted per-save state that only grows is the classic slow "
                      "save bloat -- but an add-only key is correct when something else clears it, so review."),
            fix="clear or size-cap the key when its owner is done with it",
            source_path=str(src.path)))


# =========================================================================== the log join
# The log grammar, vendored from the toolkit's papyrus-triage.py (MIT, same author) so this file stands alone. Two
# facts it encodes, both measured: a Papyrus entry is MULTI-LINE (`stack:` lines belong to the entry above, so the
# unit of accounting is the entry, not the line), and severity is spelled BOTH ways in one file (`error:` and
# `ERROR:`), which a case-sensitive match loses most of.
ENTRY_RE = re.compile(r"^\[\d{2}/\d{2}/\d{4} - [^\]]+\]\s*(.*)$")
SEVERITY_RE = re.compile(r"^(error|warning)\s*:\s*(.*)$", re.I)
NORMALISERS = (
    (re.compile(r"\(\s*[0-9A-Fa-f]{8}\s*\)"), "(FORMID)"),
    (re.compile(r"\[\s*[0-9A-Fa-f]{8}\s*\]"), "[FORMID]"),
    (re.compile(r"\b[0-9A-Fa-f]{8}\b"), "FORMID"),
    (re.compile(r"::temp\d+"), "::tempN"),
    (re.compile(r"::NoneVar\d*"), "::NoneVarN"),
    (re.compile(r"\bLine \d+"), "Line N"),
    (re.compile(r"\b\d{3,}\b"), "N"),
)
# Attribution, most specific first: the quoted-".psc" form appears only in stack continuations, the unquoted forms
# are what the runtime actually emits.
ATTRIBUTORS = (
    re.compile(r'File "([^"]+)" does not exist', re.I),
    re.compile(r'"([A-Za-z0-9_]+\.psc)"'),
    re.compile(r"on script ([A-Za-z0-9_]+)", re.I),
    re.compile(r"on unlinked object ([A-Za-z0-9_]+)", re.I),
    re.compile(r"used in ([A-Za-z0-9_]+)\."),
    re.compile(r"\bbind script ([A-Za-z0-9_]+)", re.I),
    re.compile(r"Script ([A-Za-z0-9_]+) cannot be bound", re.I),
    re.compile(r"variable ([A-Za-z0-9_:]+) on script", re.I),
)


class _LogGrammar:
    """parse / attribute / normalise -- the three things the join needs, in papyrus-triage's own rules."""

    @staticmethod
    def normalise(msg: str) -> str:
        out = msg
        for pattern, repl in NORMALISERS:
            out = pattern.sub(repl, out)
        return out.strip()

    @staticmethod
    def attribute(msg: str, stack: list) -> str:
        for pattern in ATTRIBUTORS:
            m = pattern.search(msg)
            if m:
                return m.group(1)
        for line in stack:
            m = re.search(r'"([A-Za-z0-9_]+\.psc)"', line)
            if m:
                return m.group(1)
        return "-"

    @staticmethod
    def parse(path: Path):
        """(entries, total_lines, undated_lines); an entry is (severity, message, stack lines)."""
        entries: list = []
        total = undated = 0
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            total += 1
            m = ENTRY_RE.match(line)
            if not m:
                undated += 1
                if entries:
                    entries[-1][2].append(line)
                continue
            body = m.group(1)
            sm = SEVERITY_RE.match(body)
            entries.append((sm.group(1).lower(), sm.group(2), []) if sm else ("info", body, []))
        return entries, total, undated


def load_triage():
    """The vendored log grammar, module-shaped, so index_log() reads exactly as it did against papyrus-triage.py."""
    return _LogGrammar


STACK_FUNC_RE = re.compile(r"\.([A-Za-z_]\w*)\s*\(")
# The engine's own wording for an unbound property: `Property X on script Y attached to ... cannot be initialized`.
# This is the one A1 shape that needs NO inference at all -- the log says which property and which script.
UNBOUND_LOG_RE = re.compile(r"Property\s+([A-Za-z0-9_]+)\s+on script\s+([A-Za-z0-9_]+)", re.I)
# The reason the engine gave, e.g. `cannot be initialized because the script no longer contains that property`.
UNBOUND_REASON_RE = re.compile(r"cannot be (?:initialized|bound) because (.*)$", re.I)
# `File "X.esp" does not exist or is not currently loaded.` -- what GetFormFromFile logs for an absent plugin.
MISSING_FILE_RE = re.compile(r'File\s+"([^"]+)"\s+does not exist or is not currently loaded', re.I)


def index_log(path: Path, triage):
    """{'entries','lines','undated','per_script','per_script_func','shapes'} from one Papyrus log.

    The script name comes from papyrus-triage's own attributor; the FUNCTION comes from the `stack:` lines, which
    name frames as `...script.Function() - ...`. That function-level join is what turns "this script is noisy" into
    "line 133 of RemoveAllModItems()".
    """
    entries, total_lines, undated = triage.parse(path)
    per_script = Counter()
    per_script_func = Counter()
    shapes = defaultdict(Counter)
    unbound: dict = {}            # (script, prop) casefolded -> [prop AS THE LOG SPELLED IT, count, reason]
    missing: dict = {}            # plugin casefolded -> {"name", "count", "scripts": Counter}
    for sev, msg, stack in entries:
        if sev == "info":
            continue
        um = UNBOUND_LOG_RE.search(msg)
        if um:
            entry = unbound.setdefault((um.group(2).casefold(), um.group(1).casefold()), [um.group(1), 0, ""])
            entry[1] += 1
            rm = UNBOUND_REASON_RE.search(msg)
            if rm and not entry[2]:
                entry[2] = rm.group(1).strip()
        mm = MISSING_FILE_RE.search(msg)
        if mm:
            slot = missing.setdefault(mm.group(1).casefold(), {"name": mm.group(1), "count": 0, "scripts": Counter()})
            slot["count"] += 1
            attributed = triage.attribute(msg, stack)
            attributed = attributed[:-4] if attributed.casefold().endswith(".psc") else attributed
            if attributed:
                slot["scripts"][attributed.casefold()] += 1
        script = triage.attribute(msg, stack)
        script = script[:-4] if script.casefold().endswith(".psc") else script
        key = script.casefold()
        per_script[key] += 1
        shapes[key][triage.normalise(msg)] += 1
        funcs = {m.group(1).casefold() for line in stack for m in STACK_FUNC_RE.finditer(line)}
        for f in funcs:
            per_script_func[(key, f)] += 1
    return {"entries": len(entries), "lines": total_lines, "undated": undated,
            "per_script": per_script, "per_script_func": per_script_func, "shapes": shapes,
            "unbound": unbound, "missing": missing}


def log_unbound_findings(log: dict, scripts: dict, findings: list, script_mod: dict) -> int:
    """D2: properties the ENGINE logged as uninitialized, for scripts in scope.

    This is the cross-check on the whole static approach: if the log names `Property X on script Y`, the property is
    unbound in the build that ran, whatever the parser thinks. A property A1/A2 already reported is not repeated --
    the interesting rows are the ones the static pass did NOT find.
    """
    already = {(f.script.casefold(), (f.what.split("`")[1].casefold() if f.what.count("`") >= 2 else ""))
              for f in findings if f.check in ("A1", "A2")}
    added = 0
    for (script_key, prop), (prop_display, count, reason) in log["unbound"].items():
        if script_key not in scripts:
            continue                                  # a script outside this scope: not this report's business
        if (script_key, prop) in already:
            continue                                  # already reported, and the join will mark it CONFIRMED
        src = scripts[script_key]
        low = reason.casefold()
        if "no longer contains that property" in low:
            tier, kind = "REVIEW", ("a STALE BINDING: the plugin still fills this property but the compiled script no "
                                    "longer declares it. Only a warning -- nothing misfires -- but the plugin and the "
                                    ".pex were built from different sources")
            fix = "remove the property from the plugin's script entry, or add it back to the script"
        elif "not the right type" in low and "nullptr" in low:
            tier, kind = "DEFINITE", ("a BROKEN REFERENCE: the property points at a form that does not exist (the "
                                      "engine printed <nullptr form>), so the script reads None -- the record was "
                                      "dropped, or the FormID is wrong")
            fix = "create the missing record or point the property at an existing one"
        elif "incorrect type" in low or "not the right type" in low:
            tier, kind = "DEFINITE", ("a TYPE MISMATCH: the plugin's value is not the type the script declares (a "
                                      "common cause is an array or struct property the plugin cannot express)")
            fix = "make the plugin's property match the declared type, or drop it from the plugin"
        else:
            tier, kind = "DEFINITE", ("the property had no value when the record loaded. The static pass did not "
                                      "report it, which means either the property is declared in a script this run "
                                      "could not read or the record that failed is not in the plugins read")
            fix = "bind the property on the record the log names, or find the script that declares it"
        findings.append(Finding(
            check="D2", tier=tier, mod=script_mod.get(script_key, "(log only)"), script=src.name,
            line=None, function=None,
            what=f"the engine logged `Property {prop_display} on script {src.name}` as uninitialized, x{count}",
            evidence="MEASURED",
            detail=("Straight from Papyrus: " + kind + (f'. The engine said: "{reason}"' if reason else "") + "."),
            fix=fix,
            source_path=str(src.path), log_entries=count))
        added += 1
    return added


def log_missing_plugin_findings(log: dict, soft_calls: dict, scripts: dict, findings: list, script_mod: dict) -> int:
    """D3: the engine logged `File "X.esp" does not exist or is not currently loaded` -- a GetFormFromFile on an absent
    plugin. The log gives the plugin; the static pass gives the call sites that name it. An A5 finding for the same
    plugin becomes DEFINITE: it fired."""
    added = 0
    for plugin_key, slot in log.get("missing", {}).items():
        sites = soft_calls.get(plugin_key, [])
        for f in findings:
            if f.check == "A5" and f'"{slot["name"]}"'.casefold() in f.what.casefold():
                f.tier = "DEFINITE"
                f.evidence = "MEASURED"
        attributed = [scripts[k].name for k, _n in slot["scripts"].most_common(3) if k in scripts]
        first = (sites[0][0] if sites else (attributed[0] if attributed else "(log only)"))
        where = ", ".join(f"{s}:{ln}{' (guarded)' if g else ''}" for s, ln, g in sites[:5])
        # The engine logs this even when a script probes for an optional mod on purpose (it asks for a form and treats
        # None as "not installed"). It is a misfire only when a call is NOT guarded.
        unguarded = any(not g for _s, _ln, g in sites)
        findings.append(Finding(
            check="D3", tier="DEFINITE" if unguarded else "REVIEW", mod=script_mod.get(first.casefold(), "(log only)"), script=first,
            line=sites[0][1] if sites else None, function=None,
            what=f'the engine logged `File "{slot["name"]}" does not exist or is not currently loaded`, x{slot["count"]}',
            evidence="MEASURED",
            detail=("Papyrus could not find that plugin when a script asked for a record in it. "
                    + ("An unguarded call names it, so the feature silently does not work. " if unguarded else
                       "Every call that names it is guarded or none is in scope, so this is most likely log noise from "
                       "an optional integration that probes for the mod. ")
                    + (f"Calls that name it in the scripts read: {where}. " if sites else
                       "No script in this run's scope names it (the caller is in another mod, or in a script this "
                       "run could not read). ")
                    + ("Attributed by the log to: " + ", ".join(attributed) + "." if attributed else "")),
            fix="install the plugin, or stop fetching its records at run time (copy them into your own plugin)",
            source_path="", log_entries=slot["count"]))
        added += 1
    return added


def join_log(findings: list, log: dict):
    confirmed = 0
    for f in findings:
        key = f.script.casefold()
        f.log_entries = log["per_script"].get(key, 0)
        if f.function:
            f.log_function_hits = log["per_script_func"].get((key, f.function.casefold()), 0)
        if f.log_entries:
            confirmed += 1
            f.log_shapes = [s for s, _n in log["shapes"][key].most_common(3)]
    return confirmed


# =========================================================================== walking a mod
# ---------------------------------------------------------------------------------------------------------------------
# BSA reader (Skyrim LE v104 zlib, Skyrim SE v105 LZ4 frame). Scripts are what we want, so this reads the directory
# and extracts only `scripts\\*.pex` / `scripts\\source\\*.psc`. Pure standard library; read-only; the extracted
# copies go to the decompile cache, never beside the mod.
# ---------------------------------------------------------------------------------------------------------------------

def _lz4_block(src: bytes, out: bytearray) -> None:
    """Append one LZ4 block's output to `out` (which may already hold earlier blocks: dependent-block frames)."""
    i, n = 0, len(src)
    while i < n:
        token = src[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        out += src[i:i + lit]
        i += lit
        if i >= n:
            return
        off = src[i] | (src[i + 1] << 8)
        i += 2
        mlen = token & 15
        if mlen == 15:
            while True:
                b = src[i]
                i += 1
                mlen += b
                if b != 255:
                    break
        mlen += 4
        if off == 0 or off > len(out):
            raise ValueError("bad LZ4 offset")
        start = len(out) - off
        if off >= mlen:
            out += out[start:start + mlen]
        else:
            for k in range(mlen):
                out.append(out[start + k])


def _lz4_frame(data: bytes) -> bytes:
    if struct.unpack_from("<I", data, 0)[0] != 0x184D2204:
        raise ValueError("not an LZ4 frame")
    flg = data[4]
    pos = 6
    if flg & 0x08:
        pos += 8
    if flg & 0x01:
        pos += 4
    pos += 1                                     # header checksum
    out = bytearray()
    while True:
        size = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if size == 0:
            break
        raw = bool(size & 0x80000000)
        size &= 0x7FFFFFFF
        block = data[pos:pos + size]
        pos += size
        if flg & 0x10:
            pos += 4                             # block checksum
        if raw:
            out += block
        else:
            _lz4_block(block, out)
    return bytes(out)


def bsa_list(path: Path):
    """[(folder, name, size_field, offset)], archive_flags, version -- or raises ValueError."""
    with open(path, "rb") as fh:
        head = fh.read(36)
        if len(head) < 36 or head[:4] != b"BSA\0":
            raise ValueError("not a BSA (a Fallout 4 .ba2 is not read)")
        version, _off, aflags, nfold, nfile, _fl, name_len, _ft = struct.unpack_from("<IIIIIIIH", head, 4)
        if version not in (103, 104, 105):
            raise ValueError(f"BSA version {version} is not supported")
        if not (aflags & 1 and aflags & 2):
            raise ValueError("BSA without folder or file names")
        rec = 24 if version == 105 else 16
        counts_per_folder = []
        for _i in range(nfold):
            raw = fh.read(rec)
            counts_per_folder.append(struct.unpack_from("<I", raw, 8)[0])
        blocks = []
        for count in counts_per_folder:
            nlen = fh.read(1)[0]
            fname = fh.read(nlen).rstrip(b"\0").decode("latin-1")
            files = [struct.unpack("<QII", fh.read(16))[1:] for _j in range(count)]
            blocks.append((fname, files))
        names = fh.read(name_len).split(b"\0")
    out, k = [], 0
    for fname, files in blocks:
        for size, offset in files:
            out.append((fname.replace("/", "\\"), names[k].decode("latin-1"), size, offset))
            k += 1
    return out, aflags, version


def bsa_extract_scripts(path: Path, dest: Path):
    """Extract the Papyrus scripts of one BSA into `dest`. Returns (n_extracted, [problems]). Read-only on the BSA."""
    problems, n = [], 0
    try:
        entries, aflags, version = bsa_list(path)
    except (OSError, ValueError, struct.error, IndexError) as exc:
        return 0, [f"{path.name}: {exc}"]
    compressed_default = bool(aflags & 4)
    embedded = bool(aflags & 0x100) and version >= 104
    with open(path, "rb") as fh:
        for folder, name, size, offset in entries:
            low = (folder + "\\" + name).lower()
            if not (low.startswith("scripts\\") and low.endswith((".pex", ".psc"))):
                continue
            try:
                compressed = compressed_default != bool(size & 0x40000000)
                size &= 0x3FFFFFFF
                fh.seek(offset)
                raw = fh.read(size)
                if embedded:
                    raw = raw[1 + raw[0]:]
                if compressed:
                    raw = raw[4:]
                    raw = zlib.decompress(raw) if version < 105 else _lz4_frame(raw)
                if not raw:
                    problems.append(f"{path.name}: {folder}\\{name} came out empty")
                    continue
                # Judged on the TEXT first: a name with .., a drive, a colon, a leading separator or a UNC prefix would
                # write outside the scratch folder, and resolving \\host\share\x would make Windows contact that host.
                parts = re.split(r"[\\\\/]", folder + "\\" + name)
                if any(part in ("", ".", "..") or ":" in part for part in parts):
                    problems.append(f"{path.name}: {folder}\\{name}: refused, the name leaves the extraction folder")
                    continue
                target = dest.joinpath(*parts).resolve()
                if dest.resolve() not in target.parents:     # second guard: a link inside the scratch folder
                    problems.append(f"{path.name}: {folder}\\{name}: refused, the name leaves the extraction folder")
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
                n += 1
            except (OSError, ValueError, zlib.error, struct.error, IndexError) as exc:
                problems.append(f"{path.name}: {folder}\\{name}: {exc}")
    return n, problems


def bsa_scripts_for_mod(folder: Path, cache: Path):
    """({stem: .psc}, [.pex], [problems], n_archives): scripts that exist only inside the mod's BSAs.

    Loose files win over a BSA in the game, so the caller only adds what is not already loose. Extraction is cached by
    the archive's size and mtime, so a re-run reads nothing again.
    """
    sources, binaries, problems, archives = {}, [], [], 0
    for bsa in sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".bsa"):
        try:
            st = bsa.stat()
        except OSError:
            continue
        key = hashlib.sha256(f"{bsa.name.casefold()}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]
        dest = cache / "bsa" / f"{bsa.stem.casefold()}__{key}"
        marker = dest / ".done"
        if not marker.is_file():
            n, probs = bsa_extract_scripts(bsa, dest)
            problems.extend(probs)
            if n or not probs:
                dest.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(n), encoding="utf-8")
        if dest.is_dir():
            archives += 1
            for p in dest.rglob("*"):
                low = p.name.lower()
                if low.endswith(".psc"):
                    sources.setdefault(p.stem.casefold(), p)
                elif low.endswith(".pex"):
                    binaries.append(p)
    return sources, binaries, problems, archives


def scripts_in_folder(folder: Path):
    """({stem_lower: .psc path}, [.pex paths]) under a mod folder."""
    sources, binaries = {}, []
    for p in folder.rglob("*"):
        if not p.is_file():
            continue
        low = p.name.lower()
        if low.endswith(".psc"):
            sources.setdefault(p.stem.casefold(), p)
        elif low.endswith(".pex"):
            binaries.append(p)
    return sources, binaries


def plugins_in_folder(folder: Path):
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() in (".esp", ".esm", ".esl"))


def champollion_path():
    """Champollion, wherever it can be found: $CHAMPOLLION, `Champollion/` beside this script, then PATH.

    Only needed for a mod that ships `.pex` without `.psc` -- a decompiler is the one external thing this tool can
    want, and it is never guessed: a missing one is counted as a failed decompile and printed as a gap.
    """
    for candidate in (os.environ.get("CHAMPOLLION"),
                      HOME / "Champollion" / "Champollion.exe",
                      HOME.parent / "tools" / "Champollion" / "Champollion.exe"):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    hit = shutil.which("Champollion") or shutil.which("Champollion.exe")
    return Path(hit) if hit else None


def _decompile_one(exe: Path, pex: Path, staging: Path, limit: float = 30.0):
    """(psc path, "") on success, (None, why) otherwise. One script per process, with a time limit.

    Champollion v1.3.2 decompiles ordinary scripts in milliseconds but can HANG on a particular one (seen on
    BFCO_MCM.pex) and leaves a 0-byte .psc behind. Batching hid that twice: one hung script stalled all 40 of its
    batch for the whole timeout, and the empty file it left was accepted as a decompiled script, so the run reported
    "no finding" for source it never read. Here a hang is killed after `limit` seconds and an empty or header-less
    result is a FAILED decompile, never a script with no properties.
    """
    out = staging / f"{pex.stem}.psc"
    if out.exists():
        out.unlink()
    try:
        subprocess.run([str(exe), "-p", str(staging), str(pex)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=limit, check=False,
                       creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, f"Champollion hung for {limit:.0f}s on this script and produced no usable source"
    except OSError as exc:
        return None, f"Champollion failed: {exc}"
    if not out.is_file() or out.stat().st_size == 0:
        return None, "Champollion produced no .psc" if not out.is_file() else "Champollion produced an EMPTY .psc"
    if not re.search(r"^\s*scriptname\b", out.read_text(encoding="utf-8", errors="replace"), re.I | re.M):
        return None, "Champollion output has no Scriptname line"
    return out, ""


def decompile(pex_paths: list, cache: Path, batch: int = 40):
    """({stem_lower: .psc path}, [(pex, why)]) -- decompiled through Champollion into `cache`.

    Cache keyed by the .pex's own SHA-256 prefix, so a re-run after an update decompiles only what changed. A failed
    decompile is returned as a failure and counted, never treated as a script with no properties.
    """
    exe = champollion_path()
    out, failed, todo = {}, [], []
    for pex in pex_paths:
        try:
            digest = hashlib.sha256(pex.read_bytes()).hexdigest()[:16]
        except OSError as exc:
            failed.append((pex, f"unreadable: {exc}"))
            continue
        target = cache / f"{pex.stem.casefold()}__{digest}.psc"
        if target.is_file() and target.stat().st_size > 0:   # an empty cached file is a failed decompile, not a hit
            out[pex.stem.casefold()] = target
        else:
            todo.append((pex, target))
    if todo and exe is None:
        return out, [(p, "Champollion not found: set $CHAMPOLLION to Champollion.exe, put it in Champollion/ beside "
                         "this script, or ship the .psc") for p, _t in todo]
    if not todo:
        return out, failed
    cache.mkdir(parents=True, exist_ok=True)
    staging = cache / "_staging"
    staging.mkdir(parents=True, exist_ok=True)
    for pex, target in todo:
        produced, why = _decompile_one(exe, pex, staging)
        if produced is None:
            failed.append((pex, why))
            continue
        produced.replace(target)
        out[pex.stem.casefold()] = target
    return out, failed


def resolve_mod(name: str):
    """(folder, how). An existing path wins; else a name under MO2's mods/, case-insensitively."""
    direct = Path(name)
    if direct.is_dir():
        return direct, "path"
    mods = mods_dir()
    if not mods:
        return None, ("no MO2 mods folder: pass --mods-dir PATH, set SKYRIM_MO2_MODS, or put SKYRIM_MO2_MODS in a "
                      "skyrim-paths.env beside this script")
    root = Path(mods)
    if not root.is_dir():
        return None, f"MO2 mods folder does not exist: {root}"
    wanted = name.casefold()
    for child in root.iterdir():
        if child.is_dir() and child.name.casefold() == wanted:
            return child, "MO2"
    candidates = [c.name for c in root.iterdir() if c.is_dir() and wanted in c.name.casefold()]
    if len(candidates) == 1:
        return root / candidates[0], "MO2 (partial name)"
    if candidates:
        return None, ("ambiguous mod name, matches: " + ", ".join(sorted(candidates)[:8])
                      + (" ..." if len(candidates) > 8 else ""))
    return None, f"no mod folder named like {name!r} under {root}"


def enabled_profile_mods():
    """([folders], problem). Highest priority first, from the profile's modlist.txt."""
    mods, profile = mods_dir(), profile_dir()
    if not mods:
        return [], ("no MO2 mods folder: pass --mods-dir PATH, set SKYRIM_MO2_MODS, or put SKYRIM_MO2_MODS in a "
                    "skyrim-paths.env beside this script")
    if not profile:
        return [], ("no MO2 profile folder: pass --profile-dir PATH, set SKYRIM_LOADORDER_DIR, or put "
                    "SKYRIM_LOADORDER_DIR in a skyrim-paths.env beside this script")
    modlist = Path(profile) / "modlist.txt"
    if not modlist.is_file():
        return [], f"no modlist.txt in {profile}"
    folders = []
    for line in modlist.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("+"):
            continue
        folder = Path(mods) / line[1:].strip()
        if folder.is_dir():
            folders.append(folder)
    return folders, ""


# =========================================================================== the report
def load_fingerprints(path: Path) -> set:
    """Fingerprints out of a suppression file or a previous findings.json (both carry them)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"COULD NOT CHECK: cannot read {path}: {exc}")
    items = data.get("suppressed") if isinstance(data, dict) and "suppressed" in data else (
        data.get("findings", []) if isinstance(data, dict) else data)
    return {i["fingerprint"] for i in items if isinstance(i, dict) and i.get("fingerprint")}


def write_suppression(path: Path, findings: list, reason: str) -> int:
    """Add every current finding to a suppression file (merging what is already there). The file is meant to be read
    and pruned by a person: each entry keeps the words of the finding so it can be judged without running the tool."""
    existing = {}
    if path.is_file():
        try:
            for item in json.loads(path.read_text(encoding="utf-8")).get("suppressed", []):
                existing[item["fingerprint"]] = item
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    stamp = time.strftime("%Y-%m-%d")
    for f in findings:
        existing.setdefault(f.fingerprint, {
            "fingerprint": f.fingerprint, "check": f.check, "script": f.script, "what": f.what[:160],
            "reason": reason, "accepted": stamp})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"note": "Findings accepted as known. Delete an entry to see that finding again.",
                                "suppressed": list(existing.values())}, indent=1), encoding="utf-8")
    return len(existing)


def render_report(scope: dict, counts: Counter, findings: list, gaps: list, log: dict | None, out_dir: Path):
    findings.sort(key=lambda f: f.sort_key)
    tier_counts = Counter(f.tier for f in findings)
    lines = []
    add = lines.append
    add("# Mod issue finder")
    add("")
    add(f"{scope['what']}  ·  tool {TOOL_VERSION}  ·  {time.strftime('%Y-%m-%d %H:%M')}")
    add("")
    add("Read-only: nothing here changed a script, a plugin or a load order. Local report for the author -- it "
        "quotes the mod's own source, so it is not for publishing.")
    add("")
    add("## What was read (the denominator comes first)")
    add("")
    add("```")
    add(f"mods in scope              : {counts['mods']}"
        + (f"   (skipped as having no scripts or plugin: {counts['mods_skipped_no_content']})"
           if counts['mods_skipped_no_content'] else ""))
    add(f"scripts found              : {counts['scripts_found']}"
        f"   (.psc {counts['scripts_source']}, .pex without a .psc {counts['scripts_binary']})")
    add(f"  .pex needing a decompile : {counts['scripts_binary']}")
    add(f"  decompiled from .pex     : {counts['scripts_decompiled']}")
    add(f"  decompile FAILED         : {counts['scripts_decompile_failed']}"
        "   <-- not analysed, never counted as clean")
    add(f"scripts parsed             : {counts['scripts_parsed']} of {counts['scripts_found']}")
    add(f"  property declarations    : {counts['properties_declared']}")
    add(f"plugins read               : {counts['plugins']}"
        f"   (records {counts['records']}, VMAD records {counts['vmad_records']},"
        f" partly read {counts['vmad_partial']})")
    add(f"scripts attached to records: {counts['attached_scripts']}   (distinct scripts"
        f" {counts['scripts_with_attachment']})")
    add(f"script properties checked  : {counts['properties_checked']}"
        f"   (bound {counts['properties_bound']}, unbound {counts['properties_unbound']},"
        f" non-form {counts['property_non_object']})")
    add(f"  excused: filled at run time   : {counts['properties_excused_runtime_filled']}")
    add(f"  excused: optional (blank on some records, filled on others): {counts['properties_optional']}")
    add(f"  excused: unbound but unused   : {counts['properties_unused']}")
    add(f"  bound by alias (not a record) : {counts['properties_bound_by_alias']}")
    add(f"scripts with properties and NO attachment: {counts['scripts_without_attachment']}")
    add(f"  excused: A3 skipped, parent script not shipped: {counts['a3_excused_parent_not_shipped']}")
    add(f"loops seen                 : {counts['loops']}"
        f"   (no-wait {counts['loops_without_wait']}, wait-unverified {counts['wait_loops_unverified']},"
        f" return-on-timeout {counts['wait_loops_return_on_timeout']},"
        f" counter-only {counts['wait_loops_counter_only']})")
    add(f"scripts with timers        : {counts['scripts_with_timers']}"
        f"   (one-shot never re-armed {counts['one_shot_timers_unarmed']})")
    add(f"scripts with storage state : {counts['scripts_with_storage']}"
        f"   (add-only {counts['storage_add_only']}, balanced {counts['storage_balanced']})")
    if counts["stale_sources_replaced"]:
        add(f"stale .psc replaced by .pex: {counts['stale_sources_replaced']}  (the compiled script is what runs)")
    if counts["suppressed"]:
        add(f"suppressed (accepted)      : {counts['suppressed']}  (listed in the --suppress file; delete an entry to see it again)")
    if "new_since_baseline" in counts:
        add(f"vs baseline                : {counts['new_since_baseline']} new, {counts['known_in_baseline']} already known")
    add(f"GetFormFromFile calls      : {counts['getformfromfile_calls']}"
        f"   (own or base plugin {counts['getformfromfile_own']}, guarded by an availability check"
        f" {counts['getformfromfile_guarded']})")
    if log is not None:
        add(f"log entries read           : {log['entries']} ({log['lines']} lines,"
            f" {log['undated']} continuation)")
        add(f"uninitialized-property lines: {counts['log_unbound_lines']}"
            f"   ({counts['log_unbound_in_scope']} named a script in this scope and became their own finding)")
        add(f"findings confirmed firing  : {counts['log_confirmed']} of {len(findings)}")
    else:
        add("log                        : not supplied -- no finding below is confirmed firing in a real game")
    add(f"FINDINGS                   : {len(findings)}"
        f"   (DEFINITE {tier_counts['DEFINITE']}, LIKELY {tier_counts['LIKELY']},"
        f" REVIEW {tier_counts['REVIEW']})")
    add("```")
    add("")
    add("Tiers: " + " · ".join(f"**{t}** {TIER_MEANING[t]}" for t in TIERS))
    add("")
    if gaps:
        add("### Gaps in this run")
        add("")
        for g in gaps:
            add(f"- {g}")
        add("")
    add("## Findings")
    add("")
    if not findings:
        add("None. Every check in the list at the end ran and found nothing in this scope -- read that list before "
            "reading this as \"the mod is clean\".")
        add("")
    for i, f in enumerate(findings, start=1):
        add(f"### {i}. [{f.tier}] {f.check} — {f.script}"
            + (f" : {f.line}" if f.line else "") + (f"  ({f.function}())" if f.function else ""))
        add("")
        add("```")
        add(f"what      {f.what}")
        add(f"evidence  {f.evidence}" + ("" if f.check not in ("A1", "A2", "A3") else "  +  plugin bytes"))
        if f.detail:
            add(f"detail    {f.detail}")
        if f.log_entries:
            shape = f.log_shapes[0][:96] if f.log_shapes else ""
            add(f"log       CONFIRMED FIRING x{f.log_entries}"
                + (f" ({f.log_function_hits} in {f.function}())" if f.log_function_hits else "")
                + (f"  shape: {shape}" if shape else ""))
        else:
            add("log       not seen in the log" if log is not None else "log       no log supplied")
        add(f"fix idea  {f.fix}")
        add(f"open      {f.source_path}")
        add("```")
        add("")
    add("## Checks: what ran, what did not")
    add("")
    add("| check | status | note |")
    add("|---|---|---|")
    add("| A1 unbound property | ran | plugin VMAD vs the properties the script declares |")
    add("| A2 unbound property used with no None guard | ran | the Last Seed shape |")
    add("| A3 property the source never declares | ran | stale .pex / parent script |")
    add("| A5 GetFormFromFile on another plugin | ran | soft runtime dependency |")
    add("| B7 wait loop times out and carries on | ran | INFERRED, review only |")
    add("| B8 loop with no wait and no progress | ran | Papyrus does not preempt inside a function |")
    add("| B10 timer never re-armed / stacked | ran | |")
    add("| C13 storage state only grows | ran | |")
    add("| D log join | " + ("ran" if log is not None else "skipped, no --log")
        + " | marks findings whose script or function is in the log |")
    add("| D2 engine-logged uninitialized property | " + ("ran" if log is not None else "skipped, no --log")
        + " | straight from Papyrus, no inference |")
    add("| D3 engine-logged missing plugin | " + ("ran" if log is not None else "skipped, no --log")
        + " | a GetFormFromFile on a plugin that is not loaded; joined to the call sites |")
    for code, why in CHECKS_NOT_RUN:
        add(f"| {code} | not implemented | {why} |")
    add("| quest alias scripts | not implemented | the alias block is followed by per-record-type fragment data, "
        "and a wrong guess would report BOUND properties as unbound |")
    add("| scripts inside a BSA | read (since 1.1.0) | v104 zlib and v105 LZ4 archives; a loose file wins over the archive |")
    add("| scripts inside a BA2 | not read | a Fallout 4 archive format, not used by Skyrim SE |")
    add("| structured (struct) VMAD properties | not read | the parser stops there and the record is counted "
        "partly read, never as clean |")
    add("")
    add("## Result")
    add("")
    if tier_counts["DEFINITE"]:
        add(f"RESULT: {tier_counts['DEFINITE']} DEFINITE and {tier_counts['LIKELY']} LIKELY finding(s). "
            "Fix the DEFINITE ones before a release.")
    elif tier_counts["LIKELY"]:
        add(f"RESULT: {tier_counts['LIKELY']} LIKELY finding(s), no DEFINITE ones.")
    elif findings:
        add("RESULT: REVIEW findings only.")
    else:
        add("RESULT: NOTHING CHECKED -- no Papyrus script was found in scope, so no check ran."
            if not counts["scripts_parsed"] else "RESULT: OK -- no finding inside the checks that ran.")
    report = out_dir / "report.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    payload = {
        "tool": "mod-issue-finder", "version": TOOL_VERSION,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"), "scope": scope, "counts": dict(counts),
        "log": None if log is None else {"entries": log["entries"], "lines": log["lines"],
                                         "undated": log["undated"]},
        "findings": [f.as_dict() for f in findings], "gaps": gaps,
        "checks_not_run": [{"check": c, "why": w} for c, w in CHECKS_NOT_RUN],
    }
    (out_dir / "findings.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return report, out_dir / "findings.json"


# =========================================================================== main
# =========================================================================== self-test
# The calibration the tool shipped with, as assertions instead of a sentence in a skill. A finding that moves without a
# code change means the VMAD reader or one of the three de-duplication rules changed behaviour on a REAL mod -- Last
# Seed's inherited properties, Campfire's optional ones and its guards at call sites each produced HUNDREDS of false
# findings when they were wrong, and no synthetic case would have said so. The synthetic fixture is built in front of
# the run, so that part needs no game install; a mod fixture that is not installed is SKIPPED by name and the run
# reports COULD NOT CHECK (exit 2) rather than folding the skip into a green result.
SELFTEST_SYNTHETIC = {
    # D2: the engine's own wording for a property the record failed to fill. No plugin is read here, so the static pass
    # cannot report it -- which is exactly the case D2 exists for ("the static pass did not find it" is its evidence).
    "MifLogScript.psc": """scriptname MifLogScript extends Quest

Form property NeverBound auto

function WaitForFlag()
    bool flag = true
    int i = 0
    while flag && i < 50
        Utility.Wait(0.1)
        i += 1
    endWhile
    Debug.Trace("carried on")
endFunction
""",
    # B7: the Campfire shape -- it waits, it counts, and nothing after the loop tests either.
    # B8: a loop whose body neither yields nor writes its own condition.
    "MifTightLoop.psc": """scriptname MifTightLoop extends Quest

bool busy = false

function Tight()
    while busy
        ; nothing that yields, nothing that changes busy
    endWhile
endFunction
""",
    # A5/D3: an unguarded GetFormFromFile on a plugin the log says is not loaded.
    "MifSoft.psc": """scriptname MifSoft extends Quest

Form function Fetch()
    return Game.GetFormFromFile(0x800, "MifAbsent.esp")
endFunction
""",
    # NOT a finding: an availability probe is its own guard (`isXLoaded = Game.GetFormFromFile(...)`, `If Game.GetFormFromFile(...)`).
    "MifProbe.psc": """scriptname MifProbe extends Quest

bool isFooLoaded

function Detect()
    isFooLoaded = Game.GetFormFromFile(0x800, "MifProbeTarget.esp") as bool
    If Game.GetFormFromFile(0x801, "MifProbeTarget.esp")
        Debug.Trace("there")
    endIf
endFunction
""",
    # B7 with a `return` in the timeout branch: REVIEW, not LIKELY (it does not carry on as if it succeeded).
    "MifReturnLoop.psc": """scriptname MifReturnLoop extends Quest

bool waiting = true

function Waiter()
    int i = 0
    while waiting
        Utility.Wait(0.1)
        i += 1
        if i > 50
            return
        endIf
    endWhile
endFunction
""",
    # NOT a finding: a counting loop makes progress, and flagging every `while i < n` in every mod is the false
    # positive that would make B8 useless. If this one starts appearing, the progress test broke.
    "MifCountedLoop.psc": """scriptname MifCountedLoop extends Quest

int counter = 0

function Spin()
    while counter < 10
        counter += 1
    endWhile
endFunction
""",
}
SELFTEST_LOG = (
    "[12/03/2026 - 10:00:00AM] error: Property NeverBound on script MifLogScript attached to  (05001234) "
    "cannot be bound because <nullptr form> (05001299) is not the right type\n"
    "[12/03/2026 - 10:00:00AM] warning: Property StaleProp on script MifLogScript attached to  (05001234) "
    "cannot be initialized because the script no longer contains that property\n"
    "[12/03/2026 - 10:00:00AM] error: File \"MifAbsent.esp\" does not exist or is not currently loaded.\n"
    "[12/03/2026 - 10:00:01AM] error: Cannot call GetName() on a None object, aborting function call\n"
)
# (MO2 mod name, script:property pairs that MUST be DEFINITE, what this fixture is for)
SELFTEST_MODS = (
    ("Last Seed", (("_Seed_VendorStock", "ArnleifChest"),), "the bug this tool was built for"),
    ("Last Seed 2026", (), "the rewritten fork, where the same checks must find nothing DEFINITE"),
    ("Campfire 2026", (), "324 optional properties and guards at call sites -- 0 DEFINITE is what proves those rules"),
)


def _selftest_run(argv: list) -> tuple:
    """main() with its output captured: a fixture run owes one line of verdict, not a whole report."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = main(argv)
    return rc, buf.getvalue()


def _selftest_load(out_dir: Path):
    try:
        return json.loads((out_dir / "findings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _selftest_said(printed: str) -> str:
    """The run's own last words, for a FAIL line that must say what happened instead of what was wanted."""
    said = " ".join(line.strip() for line in printed.splitlines() if line.strip())
    return said[-220:] if said else "(it printed nothing)"


def _selftest_find(data, check=None, script=None, tier=None, function=None, contains=None) -> list:
    out = []
    for f in data.get("findings", []):
        if check and f.get("check") != check:
            continue
        if script and (f.get("script") or "").casefold() != script.casefold():
            continue
        if tier and f.get("tier") != tier:
            continue
        if function and (f.get("function") or "").casefold() != function.casefold():
            continue
        if contains and contains.casefold() not in (f.get("what") or "").casefold():
            continue
        out.append(f)
    return out


def _selftest_tally(data) -> str:
    tiers = Counter(f.get("tier") for f in data.get("findings", []))
    return (f"{len(data.get('findings', []))} finding(s): DEFINITE {tiers['DEFINITE']}, LIKELY {tiers['LIKELY']}, "
            f"REVIEW {tiers['REVIEW']}; scripts parsed {data.get('counts', {}).get('scripts_parsed', 0)}")


def _selftest_synthetic(work: Path, results: list) -> None:
    """D2, B7 and B8, plus the counting loop they must NOT flag. Built here, so it runs on any machine."""
    mod = work / "synthetic"
    source = mod / "Scripts" / "Source"
    source.mkdir(parents=True)
    for name, text in SELFTEST_SYNTHETIC.items():
        (source / name).write_text(text, encoding="utf-8", newline="\n")
    log = mod / "Papyrus.0.log"
    log.write_text(SELFTEST_LOG, encoding="utf-8", newline="\n")
    out = work / "synthetic-report"
    rc, printed = _selftest_run(["--mod", str(mod), "--log", str(log), "--out", str(out), "--quiet"])
    data = _selftest_load(out)
    if data is None:
        results.append(("FAIL", "synthetic fixture", "no findings.json was written -- " + _selftest_said(printed)))
        return
    parsed = data.get("counts", {}).get("scripts_parsed", 0)
    if parsed != len(SELFTEST_SYNTHETIC):
        results.append(("FAIL", "synthetic fixture", f"parsed {parsed} of {len(SELFTEST_SYNTHETIC)} fixture scripts"))
        return
    d2 = _selftest_find(data, "D2", "MifLogScript", "DEFINITE", contains="NeverBound")
    results.append(("PASS" if d2 else "FAIL", "synthetic D2",
                    "the engine's `Property X on script Y` line became a DEFINITE finding" if d2 else
                    "expected DEFINITE D2 for MifLogScript.NeverBound -- got " + _selftest_tally(data)))
    stale = _selftest_find(data, "D2", "MifLogScript", "REVIEW", contains="StaleProp")
    results.append(("PASS" if stale else "FAIL", "synthetic D2 stale",
                    "a property the script no longer declares is REVIEW, not DEFINITE" if stale else
                    "expected REVIEW D2 for StaleProp -- got " + _selftest_tally(data)))
    d3 = _selftest_find(data, "D3", tier="DEFINITE", contains="MifAbsent.esp")
    a5 = _selftest_find(data, "A5", "MifSoft", "DEFINITE")
    results.append(("PASS" if (d3 and a5) else "FAIL", "synthetic D3/A5",
                    "the missing-plugin log line made D3 and the unguarded call DEFINITE" if (d3 and a5) else
                    f"expected D3 and DEFINITE A5 -- got D3 {bool(d3)}, A5 {bool(a5)}: " + _selftest_tally(data)))
    probe = _selftest_find(data, "A5", "MifProbe")
    results.append(("PASS" if not probe else "FAIL", "synthetic probe",
                    "an availability probe is not reported as an unguarded GetFormFromFile" if not probe else
                    "a probe was flagged: " + probe[0].get("what", "")[:90]))
    b7r = _selftest_find(data, "B7", "MifReturnLoop", "REVIEW")
    results.append(("PASS" if b7r else "FAIL", "synthetic B7 return",
                    "a timeout branch that returns is REVIEW, not LIKELY" if b7r else
                    "expected REVIEW B7 in MifReturnLoop -- got " + _selftest_tally(data)))
    b7 = _selftest_find(data, "B7", "MifLogScript", "LIKELY", function="WaitForFlag")
    results.append(("PASS" if b7 else "FAIL", "synthetic B7",
                    f"the timed-out wait loop is LIKELY (line {b7[0].get('line')})" if b7 else
                    "expected a LIKELY B7 in MifLogScript.WaitForFlag -- got " + _selftest_tally(data)))
    b8 = _selftest_find(data, "B8", "MifTightLoop", "LIKELY")
    results.append(("PASS" if b8 else "FAIL", "synthetic B8",
                    f"the loop with no wait and no write is LIKELY (line {b8[0].get('line')})" if b8 else
                    "expected a LIKELY B8 in MifTightLoop -- got " + _selftest_tally(data)))
    progress = _selftest_find(data, script="MifCountedLoop")
    results.append(("PASS" if not progress else "FAIL", "synthetic progress",
                    "a counting loop is NOT flagged (B8's progress test still holds)" if not progress else
                    f"a counting loop was flagged: {progress[0].get('check')} -- "
                    f"{progress[0].get('what', '')[:90]}"))
    if rc != 1:
        results.append(("FAIL", "synthetic exit code", f"expected 1 (findings), got {rc}"))
    # Suppression and baseline: accept everything, then a re-run must show nothing; against the first run as a
    # baseline an unchanged mod has no NEW findings, and after adding a script exactly that one is new.
    sup = work / "accepted.json"
    base_out = work / "synthetic-accept"
    _selftest_run(["--mod", str(mod), "--log", str(log), "--out", str(base_out), "--quiet",
                   "--write-suppress", str(sup), "--reason", "selftest"])
    out2 = work / "synthetic-suppressed"
    _selftest_run(["--mod", str(mod), "--log", str(log), "--out", str(out2), "--quiet", "--suppress", str(sup)])
    d2data = _selftest_load(out2)
    left = len(d2data.get("findings", [])) if d2data else -1
    results.append(("PASS" if left == 0 else "FAIL", "suppression",
                    "every accepted finding was left out, and counted" if left == 0 else
                    f"expected 0 findings after accepting them all, got {left}"))
    (source / "MifNewLoop.psc").write_text(
        "scriptname MifNewLoop extends Quest\n\nbool busy2 = false\n\nfunction Tight2()\n    while busy2\n    endWhile\n"
        "endFunction\n", encoding="utf-8", newline="\n")
    out3 = work / "synthetic-new"
    _selftest_run(["--mod", str(mod), "--log", str(log), "--out", str(out3), "--quiet",
                   "--baseline", str(base_out / "findings.json"), "--only-new"])
    new = _selftest_load(out3)
    fresh = [f.get("script") for f in new.get("findings", [])] if new else None
    ok = bool(fresh) and set(s.casefold() for s in fresh) == {"mifnewloop"}
    results.append(("PASS" if ok else "FAIL", "baseline diff",
                    "only the finding the new script added is listed as new" if ok else
                    f"expected only MifNewLoop as new, got {fresh}"))


def _selftest_calibration(work: Path, results: list) -> None:
    """The three real mods. A missing one is named and makes the run COULD NOT CHECK, never quietly green."""
    for name, must_be_definite, why in SELFTEST_MODS:
        out = work / ("cal-" + re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-"))
        rc, printed = _selftest_run(["--mod", name, "--out", str(out), "--quiet"])
        if rc == 2:
            reason = next((line for line in printed.splitlines() if "COULD NOT CHECK" in line), "nothing to read")
            results.append(("SKIP", name, "not installed here, so this fixture did NOT run -- " + reason.strip()[:200]))
            continue
        data = _selftest_load(out)
        if data is None:
            results.append(("FAIL", name, "no findings.json was written -- " + _selftest_said(printed)))
            continue
        if not data.get("counts", {}).get("scripts_parsed"):
            results.append(("FAIL", name, "the run parsed 0 scripts, so its DEFINITE count measures nothing"))
            continue
        definite = [f for f in data.get("findings", []) if f.get("tier") == "DEFINITE"]
        missing = [(s, p) for s, p in must_be_definite
                   if not _selftest_find(data, tier="DEFINITE", script=s, contains=p)]
        if missing:
            results.append(("FAIL", name, "expected DEFINITE for "
                            + ", ".join(f"{s}.{p}" for s, p in missing) + " -- got " + _selftest_tally(data)))
        elif must_be_definite and definite:
            lines = [f"{p} DEFINITE at {f.get('script')}:{f.get('line')}"
                     for s, p in must_be_definite for f in _selftest_find(data, tier="DEFINITE", script=s,
                                                                          contains=p)[:1]]
            results.append(("PASS", name, "; ".join(lines) + f"; {_selftest_tally(data)}"))
        elif definite:
            results.append(("FAIL", name, f"expected 0 DEFINITE ({why}) -- got " + "; ".join(
                f"{f.get('script')}:{f.get('line')} {f.get('what', '')[:70]}" for f in definite[:3])
                + "; " + _selftest_tally(data)))
        else:
            results.append(("PASS", name, f"0 DEFINITE, as calibrated ({why}); {_selftest_tally(data)}"))


def run_self_test() -> int:
    """Every calibration claim this tool makes, checked. 0 all passed - 1 a claim moved - 2 a fixture could not run."""
    work = Path(tempfile.mkdtemp(prefix="mod-issue-finder-selftest-"))
    results: list = []
    try:
        _selftest_synthetic(work, results)
        _selftest_calibration(work, results)
    except Exception as exc:                       # a crash is a failed self-test, not a traceback for the reader
        results.append(("FAIL", "self-test", f"{type(exc).__name__}: {exc}"))
    print(f"mod issue finder self-test -- tool {TOOL_VERSION}")
    print("")
    for status, label, detail in results:
        print(f"  {status:<5} {label:<24} {detail}")
    tally = Counter(status for status, _l, _d in results)
    kept = bool(tally["FAIL"])
    print("")
    if tally["FAIL"]:
        print(f"SELFTEST: {tally['PASS']} passed, {tally['FAIL']} FAILED -- the calibration moved: a check changed "
              f"behaviour on a real mod or on the fixture. Fixture output kept in {work}")
        return 1
    if tally["SKIP"]:
        print(f"SELFTEST: {tally['PASS']} passed, {tally['SKIP']} could not check -- NOT a clean result: the mod "
              "fixture(s) named above are not installed here, so the calibration did not run.")
        shutil.rmtree(work, ignore_errors=True)
        return 2
    print(f"SELFTEST: {tally['PASS']} of {len(results)} passed")
    shutil.rmtree(work, ignore_errors=True)
    return 0 if not kept else 1


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mods-dir", help="Mod Organizer 2's mods folder, for resolving --mod by name "
                                       "(default: $SKYRIM_MO2_MODS, else a skyrim-paths.env beside this script)")
    ap.add_argument("--profile-dir", help="the MO2 profile folder holding modlist.txt, for --profile "
                                          "(default: $SKYRIM_LOADORDER_DIR, else the paths file)")
    ap.add_argument("--mod", action="append", default=[], help="mod name under MO2's mods/, or a folder path")
    ap.add_argument("--plugin", action="append", default=[], help="a plugin file to read bindings from")
    ap.add_argument("--profile", action="store_true", help="every enabled mod in the MO2 profile")
    ap.add_argument("--limit", type=int, default=0,
                    help="stop after N mods, highest priority first -- a timed survey of a huge order")
    ap.add_argument("--log", help="a Papyrus.N.log to join the findings against")
    ap.add_argument("--out", help="report folder (default: ./mod-issue-finder-reports/<stamp>/)")
    ap.add_argument("--no-stale-check", action="store_true",
                    help="do not replace a .psc that is older than its .pex (a host that compares the two by content)")
    ap.add_argument("--only", help="comma-separated checks to run (A1,A2,A3,A5,B7,B8,B10,C13)")
    ap.add_argument("--suppress", help="a suppression file: findings listed there are accepted and left out of the "
                                       "results (counted, never silently)")
    ap.add_argument("--write-suppress", metavar="FILE",
                    help="add every finding of THIS run to FILE as accepted (merges; prune it by hand). "
                         "Combine with --reason")
    ap.add_argument("--reason", default="accepted as known", help="the reason recorded by --write-suppress")
    ap.add_argument("--baseline", help="a previous findings.json: each finding is marked new or known")
    ap.add_argument("--only-new", action="store_true", help="with --baseline, list only findings not in it")
    ap.add_argument("--json", action="store_true", help="print findings.json to stdout as well")
    ap.add_argument("--quiet", action="store_true", help="only the RESULT line and the report paths")
    ap.add_argument("--self-test", action="store_true",
                    help="check the calibration (a fixture built in temp, plus Last Seed / Last Seed 2026 / "
                         "Campfire 2026 when a mods folder is configured) and write no report")
    args = ap.parse_args(argv)
    # `or` rather than plain assignment: --self-test runs every fixture through main() again, without these flags,
    # and it must inherit the folder the outer command was pointed at instead of falling back to "none configured".
    global MODS_DIR, PROFILE_DIR
    MODS_DIR, PROFILE_DIR = args.mods_dir or MODS_DIR, args.profile_dir or PROFILE_DIR

    if args.self_test:
        return run_self_test()

    known = {"A1", "A2", "A3", "A5", "B7", "B8", "B10", "C13", "D2", "D3"}
    only = None
    if args.only:
        only = {c.strip().upper() for c in args.only.split(",") if c.strip()}
        unknown = only - known
        if unknown:
            print(f"unknown check id(s): {', '.join(sorted(unknown))} -- known: {', '.join(sorted(known))}",
                  file=sys.stderr)
            return 2

    findings: list[Finding] = []
    counts: Counter = Counter()
    gaps: list[str] = []

    # ---- scope -------------------------------------------------------------------------------------
    folders: list[tuple[str, Path]] = []
    for name in args.mod:
        folder, how = resolve_mod(name)
        if folder is None:
            print(f"COULD NOT CHECK: {how} -- this is not a clean result.", file=sys.stderr)
            return 2
        folders.append((name, folder))
    if args.profile:
        profile_folders, problem = enabled_profile_mods()
        if problem:
            print(f"COULD NOT CHECK: {problem} -- this is not a clean result.", file=sys.stderr)
            return 2
        folders.extend((folder.name, folder) for folder in profile_folders)
    plugin_paths: list[Path] = []
    for given in args.plugin:
        path = Path(given)
        if not path.is_file():
            found, how = resolve_mod(given) if not path.suffix else (None, "")
            hit = None
            if found:
                hit = next((p for p in plugins_in_folder(found) if p.name.casefold() == path.name.casefold()), None)
            if hit is None:
                print(f"COULD NOT CHECK: plugin not found: {given}", file=sys.stderr)
                return 2
            path = hit
        plugin_paths.append(path)
        if not args.mod and not args.profile:
            folders.append((path.stem, path.parent))        # scripts beside the plugin
    if not folders:
        print("COULD NOT CHECK: nothing to look at -- pass --mod NAME, --profile, or --plugin FILE.",
              file=sys.stderr)
        return 2
    seen, unique = set(), []
    for name, folder in folders:
        key = str(folder).casefold()
        if key not in seen:
            seen.add(key)
            unique.append((name, folder))
    folders = unique
    counts["mods"] = len(folders)

    # Reports land beside whatever folder the command was run from, so the output belongs to the mod being checked
    # and not to this add-on's install; the decompile cache is the one thing shared, keyed by file hash.
    out_dir = Path(args.out) if args.out else (
        Path.cwd() / "mod-issue-finder-reports" / time.strftime("%Y%m%d-%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)
    # MOD_ISSUE_FINDER_CACHE moves the decompile/BSA cache (a host tool that vendors this file must not write beside it).
    cache = Path(os.environ["MOD_ISSUE_FINDER_CACHE"]) if os.environ.get("MOD_ISSUE_FINDER_CACHE") else HOME / ".cache"

    # ---- inventory, per mod, so each finding can name its mod ---------------------------------------
    per_mod_sources: dict[str, dict] = {name: {} for name, _f in folders}
    per_mod_pex: dict[str, list] = {name: [] for name, _f in folders}
    per_mod_plugins: dict[str, list] = {}
    for name, folder in folders:
        srcs, bins = scripts_in_folder(folder)
        # The game runs the .pex, not the .psc. A shipped .psc that is OLDER than the .pex beside it is a stale copy
        # (measured on Wild Instincts: the .psc still named a renamed plugin, the .pex was right, and every check read the
        # old text). Read what runs: drop the stale source and decompile the .pex instead, and say so.
        stale = []
        for pex in (() if args.no_stale_check else bins):
            src_path = srcs.get(pex.stem.casefold())
            if src_path is None:
                continue
            try:
                if pex.stat().st_mtime - Path(src_path).stat().st_mtime > 60:
                    stale.append(pex.stem)
            except OSError:
                continue
        for stem in stale:
            srcs.pop(stem.casefold(), None)
        if stale:
            counts["stale_sources_replaced"] += len(stale)
            gaps.append(f"{name}: {len(stale)} shipped .psc file(s) are OLDER than the compiled .pex beside them; the "
                        "decompiled .pex was read instead, because the .pex is what the game runs "
                        f"(e.g. {', '.join(sorted(stale)[:4])}). Rebuild or restage the sources before a release.")
        bsrc, bbin, bprobs, barch = bsa_scripts_for_mod(folder, cache)
        counts["bsa_archives_read"] += barch
        loose = set(srcs) | {p.stem.casefold() for p in bins}
        for k, v in bsrc.items():
            if k not in loose:
                srcs[k] = v
                counts["scripts_from_bsa"] += 1
        for p in bbin:
            if p.stem.casefold() not in loose:
                bins.append(p)
                counts["scripts_from_bsa"] += 1
        gaps.extend(f"BSA problem: {m}" for m in bprobs[:5])
        per_mod_sources[name].update(srcs)
        # A .pex WITH a .psc beside it needs no decompile -- counting it as a second script was how the first version
        # printed "130 of 249 parsed" for a mod where nothing was missed.
        per_mod_pex[name].extend(p for p in bins if p.stem.casefold() not in srcs)
        per_mod_plugins[name] = plugins_in_folder(folder)
    # `--limit` samples the mods that have something to read: a profile's highest-priority folders are mostly xLODGen,
    # TexGen and Synthesis OUTPUT, and a sample of those checks nothing while looking like a survey.
    if args.profile and not args.mod and not args.plugin and args.limit > 0:
        usable = [(n, f) for n, f in folders
                  if per_mod_sources[n] or per_mod_pex[n] or plugins_in_folder(f)]
        counts["mods_skipped_no_content"] = len(folders) - len(usable)
        folders = usable[:args.limit]
        keep = {n for n, _f in folders}
        per_mod_sources = {n: v for n, v in per_mod_sources.items() if n in keep}
        per_mod_pex = {n: v for n, v in per_mod_pex.items() if n in keep}
        per_mod_plugins = {n: v for n, v in per_mod_plugins.items() if n in keep}
        counts["mods"] = len(folders)

    # Denominators are counted AFTER the sample is chosen, never before: counting every mod and then reading 15 of
    # them printed "2 of 2651 parsed", which reads as 2,649 failures.
    counts["scripts_source"] = sum(len(v) for v in per_mod_sources.values())
    counts["scripts_binary"] = sum(len(v) for v in per_mod_pex.values())
    counts["scripts_binary_needing_source"] = counts["scripts_binary"]
    plugin_paths.extend(p for name, _f in folders for p in per_mod_plugins.get(name, []))

    decompiled, failed = ({}, [])
    all_pex = [p for bins in per_mod_pex.values() for p in bins]
    if all_pex:
        decompiled, failed = decompile(all_pex, cache)
        counts["scripts_decompiled"] = len(decompiled)
        counts["scripts_decompile_failed"] = len(failed)
    for pex, why in failed[:5]:
        gaps.append(f"decompile failed for {pex.name}: {why}")
    if len(failed) > 5:
        gaps.append(f"... and {len(failed) - 5} more decompile failure(s); those scripts were not analysed")
    counts["scripts_found"] = counts["scripts_source"] + counts["scripts_decompiled"] + len(failed)

    per_mod_scripts: dict[str, dict] = {}
    all_scripts: dict[str, ScriptSource] = {}
    script_mod: dict[str, str] = {}
    for name, _folder in folders:
        parsed = {}
        for key, path in per_mod_sources[name].items():
            parsed[key] = (path, False)
        needed_keys = {p.stem.casefold() for p in per_mod_pex[name]}
        for key, path in decompiled.items():
            if key not in parsed and key in needed_keys:
                parsed[key] = (path, True)
        out = {}
        for key, (path, was_decompiled) in parsed.items():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                gaps.append(f"could not read {path}: {exc}")
                continue
            src = parse_psc(path, text, decompiled=was_decompiled)
            out[src.name.casefold()] = src
            all_scripts.setdefault(src.name.casefold(), src)
            counts["scripts_parsed"] += 1
        per_mod_scripts[name] = out
        for key in out:
            script_mod[key] = name
    for src in all_scripts.values():
        counts["properties_declared"] += len(src.properties)

    assignment_index = build_assignment_index(all_scripts)

    # ---- plugins -----------------------------------------------------------------------------------
    plugin_paths = list(dict.fromkeys(p for p in plugin_paths if p.is_file()))
    want = set(all_scripts) if all_scripts else None
    attachments: dict[str, list] = defaultdict(list)
    masters_by_plugin: dict[str, set] = {}
    for plugin in plugin_paths:
        plugin_key = plugin.name.casefold()
        try:
            masters, atts, stats = read_plugin(plugin, want)
        except (OSError, struct.error, IndexError) as exc:
            gaps.append(f"could not read {plugin.name}: {exc}")
            masters_by_plugin[plugin_key] = set()
            continue
        counts["plugins"] += 1
        # FOMOD alternatives can install the same basename with different dependencies.
        declared = {m.casefold() for m in masters}
        masters_by_plugin.setdefault(plugin_key, declared).intersection_update(declared)
        counts["records"] += stats["records"]
        counts["vmad_records"] += stats["vmad"]
        counts["vmad_partial"] += stats["vmad_partial"]
        if stats["vmad_partial"]:
            gaps.append(f"{plugin.name}: {stats['vmad_partial']} VMAD record(s) only partly read (a struct "
                        f"property stopped the parser); their properties are NOT reported as unbound")
        for a in atts:
            attachments[a.script.casefold()].append(a)
            counts["attached_scripts"] += 1
    counts["scripts_with_attachment"] = len(attachments)
    if not plugin_paths and all_scripts:
        gaps.append("no plugin was read, so A1/A2/A3 did NOT run -- nothing here is checked against real property "
                    "bindings. Pass --plugin with the mod's .esp/.esm.")
    if not counts["scripts_parsed"]:
        # The failure this tool must never have: a folder with no loose scripts reports "OK". Campfire VR ships only a
        # plugin, so nothing was read and "no finding" means "nothing looked" -- say so and exit 2.
        gaps.append("NO Papyrus scripts were found in scope, so every script check (A1/A2/A3/A5/B7/B8/B10/C13) did "
                    "NOT run. Scripts inside a BSA are read; this mod has none loose and none in a BSA, so point "
                    "--mod at the folder that holds Scripts/.")

    # ---- checks ------------------------------------------------------------------------------------
    def want_check(*ids):
        return only is None or any(i in only for i in ids)

    own_plugins = {p.name.casefold() for p in plugin_paths}
    active, active_src = active_plugins()
    soft_calls: dict = {}
    # Scripts that run: attached to a record in the plugins read, or an ancestor of one (a parent runs whenever its child does).
    running_scripts = set(attachments)
    for key in list(attachments):
        child = all_scripts.get(key)
        if child is not None:
            running_scripts.update(a.name.casefold() for a in ancestor_chain(child, all_scripts)[0])
    # Hard masters per script: those of EVERY plugin that runs it (attached to its records, or to a child that extends
    # it). A script no plugin attaches gets the masters every plugin shares. A master of an optional second plugin
    # only is not one: the main plugin, and the scripts it runs, load without it.
    runners: dict[str, set] = defaultdict(set)
    for key, atts in attachments.items():
        plugins = {a.plugin.casefold() for a in atts}
        runners[key] |= plugins
        child = all_scripts.get(key)
        if child is not None:
            for anc in ancestor_chain(child, all_scripts)[0]:
                runners[anc.name.casefold()] |= plugins
    shared = set.intersection(*masters_by_plugin.values()) if masters_by_plugin else set()
    hard_masters: dict[str, frozenset] = defaultdict(lambda: frozenset(shared))
    for key, plugins in runners.items():
        sets = [masters_by_plugin[p] for p in plugins if p in masters_by_plugin]
        hard_masters[key] = frozenset(set.intersection(*sets)) if sets and len(sets) == len(plugins) else frozenset()
    counts["load_order_known"] = 1 if active is not None else 0
    if active is None and want_check("A5"):
        gaps.append(f"A5 did not consult a load order ({active_src}); an unguarded GetFormFromFile stays LIKELY "
                    "instead of DEFINITE-when-absent. Pass --profile-dir.")
    for name, _folder in folders:
        subs = per_mod_scripts[name]
        if subs and want_check("A1", "A2", "A3"):
            check_bindings(name, subs, attachments, findings, counts, all_scripts, assignment_index)
        if subs and want_check("A5"):
            check_soft_dependencies(name, subs, own_plugins, findings, counts, active, soft_calls,
                                    running_scripts if plugin_paths else None, hard_masters)
        if subs and want_check("B7", "B8"):
            check_loops(name, subs, findings, counts)
        if subs and want_check("B10"):
            check_timers(name, subs, findings, counts, all_scripts)
        if subs and want_check("C13"):
            check_storage_growth(name, subs, findings, counts)

    if (all_scripts and plugin_paths and counts["properties_checked"] == 0
            and want_check("A1", "A2", "A3")):
        # "0 checked" must never read as "0 problems": either no script here declares a form property, or none of the
        # scripts read is attached to a record in the plugins read.
        gaps.append("no script property was compared against a plugin binding (0 checked): either none of the scripts "
                    "in scope declares a form property, or none of them is attached to a record in the plugins read. "
                    "A1/A2/A3 cleared nothing.")

    # ---- log join ----------------------------------------------------------------------------------
    log = None
    if args.log:
        triage = load_triage()
        log_path = Path(args.log)
        if not log_path.is_file():
            print(f"COULD NOT CHECK: log not found: {log_path}", file=sys.stderr)
            return 2
        log = index_log(log_path, triage)
        counts["log_unbound_lines"] = sum(entry[1] for entry in log["unbound"].values())
        counts["log_unbound_in_scope"] = log_unbound_findings(log, all_scripts, findings, script_mod)
        counts["log_missing_plugins"] = log_missing_plugin_findings(log, soft_calls, all_scripts, findings, script_mod)
        counts["log_confirmed"] = join_log(findings, log)

    if only:
        findings = [f for f in findings if f.check in only]

    if args.write_suppress:
        total = write_suppression(Path(args.write_suppress), findings, args.reason)
        print(f"suppression file: {total} accepted finding(s) in {args.write_suppress}")
    if args.suppress:
        accepted = load_fingerprints(Path(args.suppress))
        kept = [f for f in findings if f.fingerprint not in accepted]
        counts["suppressed"] = len(findings) - len(kept)
        findings = kept
    if args.baseline:
        known = load_fingerprints(Path(args.baseline))
        for f in findings:
            f.is_new = f.fingerprint not in known
        counts["new_since_baseline"] = sum(1 for f in findings if f.is_new)
        counts["known_in_baseline"] = len(findings) - counts["new_since_baseline"]
        if args.only_new:
            findings = [f for f in findings if f.is_new]

    scope = {"what": ", ".join(n for n, _f in folders),
             "mods": [str(f) for _n, f in folders],
             "plugins": [p.name for p in plugin_paths],
             "log": str(args.log) if args.log else None}
    report, json_path = render_report(scope, counts, findings, gaps, log, out_dir)

    tier_counts = Counter(f.tier for f in findings)
    if args.json:
        print(json_path.read_text(encoding="utf-8"))
    if not args.quiet:
        print(f"mod issue finder -- {scope['what']}")
        print(f"  scripts parsed    : {counts['scripts_parsed']} of {counts['scripts_found']}"
              f"   (decompiled {counts['scripts_decompiled']}, failed {counts['scripts_decompile_failed']})")
        print(f"  plugins read      : {counts['plugins']}   (VMAD records {counts['vmad_records']},"
              f" partly read {counts['vmad_partial']})")
        print(f"  properties checked: {counts['properties_checked']}"
              f"   (bound {counts['properties_bound']}, unbound {counts['properties_unbound']},"
              f" excused {counts['properties_excused_runtime_filled']})")
        print(f"  findings          : {len(findings)}"
              f"   (DEFINITE {tier_counts['DEFINITE']}, LIKELY {tier_counts['LIKELY']},"
              f" REVIEW {tier_counts['REVIEW']})")
        print(f"  report            : {report}")
        print(f"  json              : {json_path}")
        for f in findings[:10]:
            print(f"    {f.tier:<8} {f.check:<4} {f.script}"
                  + (f":{f.line}" if f.line else "") + f"  -- {f.what[:88]}"
                  + ("  [IN LOG]" if f.log_entries else ""))
        if len(findings) > 10:
            print(f"    ... and {len(findings) - 10} more in the report")
    if not counts["scripts_parsed"]:
        print("RESULT: NOTHING CHECKED -- no Papyrus script was found, so no check ran. This is not a clean result; "
              "see the gaps list in the report.")
        return 2
    print("RESULT: " + ("OK -- no finding" if not findings else f"{len(findings)} finding(s)"))
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
