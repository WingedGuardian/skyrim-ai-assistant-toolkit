"""Content rules: scripts, meshes, and version claims."""
from __future__ import annotations

import os
import zlib

from ..model import Finding, Note
from . import fomod, rule

# Measured on real Skyrim .pex files: FA 57 C0 DE (0xFA57C0DE) at offset 0, then 03 02.
# This is the Papyrus magic. "DEBUG" is a section marker inside the file, not its header.
PEX_MAGIC = b"\xfa\x57\xc0\xde"
NIF_MAGIC = (b"NetImmerse File Format", b"Gamebryo File Format")


# ---------------------------------------------------------------- scripts

def _script_index(ctx):
    def build():
        pex, psc = {}, {}
        for e in ctx.entries():
            low = e.path.lower()
            if low.endswith(".pex"):
                rel = low.split("scripts/", 1)[1] if "scripts/" in low else low.rsplit("/", 1)[-1]
                pex[rel] = e
            elif low.endswith(".psc"):
                rel = low.split("scripts/source/", 1)[1] if "scripts/source/" in low else low.rsplit("/", 1)[-1]
                psc[rel] = e
        return pex, psc

    return ctx.cache("scripts", build)


def _source_for(pex_rel, psc):
    want = pex_rel[:-4] + ".psc"
    if want in psc:
        return psc[want]
    base = want.rsplit("/", 1)[-1]
    for rel, entry in psc.items():
        if rel.rsplit("/", 1)[-1] == base:
            return entry
    return None


@rule("CH-SCR-001")
def source_without_compiled(ctx):
    pex, psc = _script_index(ctx)
    orphans = []
    for rel, entry in sorted(psc.items()):
        want = rel[:-4] + ".pex"
        if want in pex:
            continue
        base = want.rsplit("/", 1)[-1]
        if any(r.rsplit("/", 1)[-1] == base for r in pex):
            continue
        orphans.append(entry)
    if not orphans:
        return []
    # A package may ship only sources because the compiled scripts are inside its archive. Tier 0
    # cannot read BSA/BA2, so claiming "this source never runs" would be a guess, not a finding.
    archives = [e for e in ctx.entries() if e.path.lower().endswith((".bsa", ".ba2"))]
    if archives:
        return [Note("CH-SCR-001",
                     "{} source file(s) have no loose .pex, but the package ships {} that Tier 0 "
                     "cannot read -- the compiled script may be inside it".format(
                         len(orphans), ", ".join(e.path for e in archives[:3])))]
    # A source in the canonical Scripts/Source/ is the mod's own script: a missing .pex means it
    # never runs. A source anywhere else is a source dump -- measured on real packages, those hold
    # Creation Kit fragment leftovers and vanilla scripts (DA08...) whose .pex is in the game's BSA.
    out = []
    for entry in orphans:
        canonical = "scripts/source/" in entry.path.lower()
        out.append(Finding(
            "CH-SCR-001", "major" if canonical else "minor",
            "Script source with no compiled script: {}".format(entry.path.rsplit("/", 1)[-1]),
            "Only the .pex is loaded. This source never runs." if canonical else
            "No compiled counterpart in the package. In a source dump this is usually a vanilla "
            "script kept for reference (its .pex is in the game's BSA) or a Creation Kit leftover, "
            "not a defect of the mod.",
            entry.path, "READ"))
    return out


@rule("CH-SCR-002")
def compiled_without_source(ctx):
    pex, psc = _script_index(ctx)
    out = []
    for rel, entry in sorted(pex.items()):
        if _source_for(rel, psc) is None:
            out.append(Finding("CH-SCR-002", "info",
                               "Compiled script without its source: {}".format(rel),
                               "Nobody can review or recompile it.", entry.path, "READ"))
    return out


def _is_papyrus_pex(data):
    if data[:4] == PEX_MAGIC:
        return True
    try:  # tolerate a zlib-wrapped variant rather than calling it garbage
        return zlib.decompress(data)[:4] == PEX_MAGIC
    except zlib.error:
        return False


@rule("CH-SCR-003")
def pex_magic(ctx):
    out = []
    for e in ctx.entries():
        if not e.path.lower().endswith(".pex"):
            continue
        data = ctx.package.read(e.path)
        if not _is_papyrus_pex(data):
            out.append(Finding("CH-SCR-003", "major",
                               "Not a Papyrus compiled script: {}".format(e.path),
                               "First bytes {!r}; the engine rejects the file.".format(data[:8]),
                               e.path, "MEASURED"))
    return out


# ---------------------------------------------------------------- meshes

@rule("CH-NIF-001")
def vr_skeleton_nodes(ctx):
    severity = "major" if ctx.is_vr else "info"
    out = []
    for e in ctx.entries():
        if not e.path.lower().endswith(".nif"):
            continue
        data = ctx.package.read(e.path)
        hit = [name for name in (b"PreWEAPON", b"PreSHIELD") if name in data]
        if hit:
            out.append(Finding("CH-NIF-001", severity,
                               "VR-breaking skeleton node name in {}".format(e.path),
                               "Contains {}.".format(", ".join(h.decode() for h in hit)),
                               e.path, "READ"))
    return out


@rule("CH-NIF-002")
def nif_header(ctx):
    out = []
    for e in ctx.entries():
        if not e.path.lower().endswith(".nif"):
            continue
        head = ctx.package.read(e.path)[:32]
        if not any(head.startswith(m) for m in NIF_MAGIC):
            out.append(Finding("CH-NIF-002", "major",
                               "File does not start with a NIF header: {}".format(e.path),
                               "First bytes {!r}.".format(head[:12]), e.path, "MEASURED"))
    return out


@rule("CH-NIF-003")
def nif_format(ctx):
    """Meshes not in Skyrim SE format (NIF user version 12 / BS version 100).

    Oldrim meshes (BS 83) are minor: Skyrim SE loads many of them, so a mod that ships them can
    work, but they are what mesh tools exist to convert. Another game's format (Fallout 3/NV 34,
    Fallout 4 130, anything else) is major. One finding per kind, not one per file: a mod can ship
    hundreds.
    """
    kinds = {}
    for e in ctx.entries():
        if not e.path.lower().endswith(".nif"):
            continue
        head = ctx.package.head(e.path, 160)
        line = head.find(b"\n")
        if line < 0 or not any(head.startswith(m) for m in NIF_MAGIC):
            continue                                    # CH-NIF-002 reports it
        body = head[line + 1:]
        if len(body) < 17 or int.from_bytes(body[:4], "little") != 0x14020007:
            continue                                    # another NIF version: not judged here
        user = int.from_bytes(body[5:9], "little")
        bs = int.from_bytes(body[13:17], "little") if user >= 3 else 0
        if user == 12 and bs == 100:
            continue
        kinds.setdefault((user, bs), []).append(e.path)
    out = []
    for (user, bs), paths in sorted(kinds.items()):
        oldrim = (user, bs) == (12, 83)
        label = {(12, 83): "Skyrim LE / Oldrim", (11, 34): "Fallout 3 / New Vegas",
                 (12, 130): "Fallout 4"}.get((user, bs))
        what = "{} (user {} / BS {})".format(label, user, bs) if label else "user {} / BS {}".format(user, bs)
        advice = ("Skyrim SE loads many Oldrim meshes, so these may work, but converting them (Cathedral "
                  "Assets Optimizer) is the supported way and the usual fix when one misbehaves."
                  if oldrim else
                  "Skyrim SE meshes are user 12 / BS 100; this format is not one the game reads as is.")
        out.append(Finding("CH-NIF-003", "minor" if oldrim else "major",
                           "{} mesh(es) are not Skyrim SE format: {}".format(len(paths), what),
                           "{}. First: {}{}. {}".format(
                               what, ", ".join(paths[:3]), " (+{} more)".format(len(paths) - 3)
                               if len(paths) > 3 else "", advice),
                           paths[0], "MEASURED", files=tuple(paths)))
    return out


# ---------------------------------------------------------------- claims

def _version_claims(ctx):
    """[(source path, version string)] from the INSTALLER's Info.xml only.

    An Info.xml in a build tree is not the package's claim: one nested copy at version 0.1 was
    reported as a mismatch against 1.0.0 (audit, 2026-12-04). The installer policy is fomod.py's.
    """
    def build():
        entry = fomod.installer(ctx, fomod.INFO)
        if entry is None:
            return []
        root, error = fomod.parse(ctx, entry)
        if error:
            return []  # CH-PKG-008 reports it
        return [(entry.path, el.text.strip()) for el in root.iter()
                if el.tag.lower() in ("version", "modversion") and (el.text or "").strip()]

    return ctx.cache("versions", build)


@rule("CH-CLM-001")
def version_matches_expectation(ctx):
    expect = ctx.opt("expect_version")
    if not expect:
        return []
    out = []
    for source, claim in _version_claims(ctx):
        if claim != expect:
            out.append(Finding("CH-CLM-001", "major",
                               "Version claim {} differs from the expected {}".format(claim, expect),
                               "The package says {}; the release is announced as {}.".format(claim, expect),
                               source, "MEASURED"))
    return out


@rule("CH-CLM-002")
def version_claim_missing(ctx):
    expect = ctx.opt("expect_version")
    if not expect or _version_claims(ctx):
        return []
    return [Finding("CH-CLM-002", "minor",
                    "Expected version {} but the package claims none".format(expect),
                    "No fomod <Version> to compare; the check had nothing to read.",
                    "", "READ")]
