"""Baseline rules: what players already have, and what this release drops.

The manifest carries a fingerprint per plugin record (`FormID:TYPE` -> body hash), so a diff can
say *which record* changed without the previous package's bytes. That is what makes record-level
scope possible offline: a release that edits one weapon in a 2,000-record plugin gates on that
weapon's findings and files the other 1,999 as pre-existing.

Encoding is measured, not guessed (`bench/measure_manifest.py`): ~30 bytes per record as a flat
`key:hash` string with a 48-bit hash, against ~40 as a JSON object with a 64-bit one. A 180,000
record master lands at 5.4 MiB either way, which is why `manifest --no-records` exists and why it
degrades out loud instead of quietly dropping the record rules.
"""
from __future__ import annotations

import collections
import os

from .. import MANIFEST_SCHEMA, esp
from ..model import Finding, Note
from . import rule

PLUGIN_EXT = esp.PLUGIN_EXT

# 48 bits. We compare a record against ITSELF across two versions, so the relevant collision is
# 2^-48 per record, not the birthday bound over the whole plugin.
RECORD_HASH_CHARS = 12


class ManifestError(ValueError):
    """The baseline manifest is not one this tool can trust."""


def fingerprints(package, path):
    """({record key: body hash}, [master names]) for one plugin, or (None, None) if unparseable."""
    try:
        plugin = esp.parse(package.read(path))
    except esp.PluginError:
        return None, None  # CH-PLG-001 reports it; an unparseable plugin has no records to track
    return of_plugin(plugin)


def of_plugin(plugin):
    """The fingerprints of an already-parsed plugin, so a scoped run parses each plugin once."""
    # A duplicate FormID collapses to its last record; CH-PLG-004 already reports the duplicates,
    # and a record set that is ambiguous is not something to build a scope on.
    return ({esp.record_key(r): r.sha1[:RECORD_HASH_CHARS] for r in plugin.records},
            list(plugin.masters))


def encode(records):
    """Deterministic flat form, so two manifests of the same package are byte-identical."""
    return ["{}:{}".format(key, digest) for key, digest in sorted(records.items())]


def decode(items):
    out = {}
    for item in items:
        key, _, digest = item.rpartition(":")
        out[key] = digest
    return out


def flags_of(package, path):
    """The ESM and light flag bits of a plugin: what decides its load order slot."""
    try:
        return esp.parse(package.read(path)).flags & (esp.ESM | esp.ESL)
    except esp.PluginError:
        return None


def build_manifest(package, version=None, records=True):
    files, plugins = {}, {}
    for entry in package.entries:
        files[entry.path] = {"sha256": entry.sha256, "size": entry.size}
        if not records:
            continue
        if os.path.splitext(entry.path.lower())[1] in PLUGIN_EXT:
            found, masters = fingerprints(package, entry.path)
            if found is not None:
                # The master list is what lets a diff know whether a FormID index COULD have moved.
                plugin_flags = flags_of(package, entry.path)
                plugins[entry.path] = {"masters": masters, "flags": plugin_flags,
                                       "records": encode(found)}
    return {
        "schema": MANIFEST_SCHEMA,
        "version": version,
        "package": package.label,
        "files": files,
        "plugins": plugins,
    }


def load_manifest(data):
    if not isinstance(data, dict):
        raise ManifestError("manifest must be a JSON object")
    if data.get("schema") != MANIFEST_SCHEMA:
        raise ManifestError("schema is {!r}, expected {!r} (0.2.0 wrote /1 manifests without "
                            "record fingerprints; regenerate it)".format(
                                data.get("schema"), MANIFEST_SCHEMA))
    files = data.get("files")
    if not isinstance(files, dict):
        raise ManifestError("`files` must be an object of path -> {sha256, size}")
    for path, meta in files.items():
        if not isinstance(meta, dict) or "sha256" not in meta:
            raise ManifestError("entry {!r} has no sha256".format(path))
    plugins = data.get("plugins", {})
    if not isinstance(plugins, dict):
        raise ManifestError("`plugins` must be an object of path -> {records}")
    for path, meta in plugins.items():
        if not isinstance(meta, dict) or not isinstance(meta.get("records"), list):
            raise ManifestError("plugin {!r} has no `records` list".format(path))
        masters = meta.get("masters")
        if not isinstance(masters, list) or not all(isinstance(m, str) for m in masters):
            raise ManifestError("plugin {!r} has no `masters` list".format(path))
        for item in meta["records"]:
            if not isinstance(item, str) or ":" not in item:
                raise ManifestError("plugin {!r} has a malformed record entry {!r}".format(path, item))
    return data


def _parts(key):
    """(low 24 FormID bits, master index, type) for a "FormID:TYPE" key."""
    formid, _, typ = key.partition(":")
    fid = int(formid, 16)
    return fid & 0x00FFFFFF, fid >> 24, typ


def _record_changes(before, current, before_masters, current_masters):
    """What changed between two record maps, reading a master shift as a renumbering.

    Inserting or removing a master moves a record's top FormID byte; the low 24 bits and the type
    stay put. Pairing on exactly that, rather than comparing the removed and added body multisets
    wholesale, is what lets a release that adds a master AND content report only the content: the
    all-or-nothing comparison turned every shift into a wall of deletions the moment one real record
    was added or deleted alongside it.

    A paired record whose body also changed is reported as a change, not a deletion -- editing a
    record in the same release that adds a master is not a reason to tell the author their content
    vanished. Two records with identical bodies at *different* object ids are not paired: that reads
    as a delete plus an add, because a save pointing at the old FormID loses the reference either way.
    """
    removed = sorted(set(before) - set(current))
    new = sorted(set(current) - set(before))
    changed = {k for k in before if k in current and before[k] != current[k]}

    delta = len(current_masters) - len(before_masters)
    if not delta:
        # No master was added or removed, so no FormID index can legitimately have moved. Pairing
        # here would let an unrelated record at the same object id swallow a genuine deletion --
        # an override removed and an own record added share a low 24-bit id and nothing else.
        return {"changed": sorted(changed), "new": new, "removed": removed}

    # Index a new record may carry if it is the same record renumbered: an own record (old index ==
    # old master count) must move by exactly the master delta; an override moves by the delta when
    # the master was inserted before it, or stays put when inserted after.
    pool = {}
    for key in new:
        low, index, typ = _parts(key)
        pool.setdefault((low, typ), {}).setdefault(index, []).append(key)
    leftover, moved = [], 0
    for key in removed:
        low, index, typ = _parts(key)
        own = index == len(before_masters)
        allowed = [index + delta] if own else [index, index + delta]
        slots = pool.get((low, typ), {})
        twin = None
        for candidate in allowed:
            if slots.get(candidate):
                twin = slots[candidate].pop()
                break
        if twin is None:
            leftover.append(key)
            continue
        moved += 1
        if before[key] != current[twin]:
            changed.add(twin)
    entry = {
        "changed": sorted(changed),
        "new": sorted(k for slots in pool.values() for bucket in slots.values() for k in bucket),
        "removed": leftover,
    }
    if moved:
        entry["renumbered"] = True
    return entry


def diff(manifest, package, parsed=None):
    """File-level and record-level change set against a manifest.

    File level: {'missing', 'changed', 'new', 'unchanged'}.
    Record level: 'records' maps a plugin that is in both versions to the keys that changed, were
    added or were removed; 'record_baseline' lists every plugin the manifest has fingerprints for,
    so a scope can tell "no record changed" apart from "no data to compare".
    """
    old = manifest.get("files", {})
    now = {e.path: e for e in package.entries}

    gone = [p for p in old if p not in now]
    added = [p for p in now if p not in old]
    changed = [p for p in old if p in now and old[p].get("sha256") != now[p].sha256]
    unchanged = len([p for p in old if p in now]) - len(changed)

    # NTFS is case-insensitive, so `Readme.txt` -> `readme.txt` is the same file to Windows. Pairing
    # the leftovers on lowercase keeps a case-only rename from reading as a removal every release --
    # which, once a baseline gates, would fail the release over a filename's capitalisation.
    # Pair only when the lowercase spelling is unambiguous on each side: on a case-sensitive
    # filesystem `A.txt` and `a.txt` are two files and must not be silently merged.
    dupes = {k for k, n in collections.Counter(p.lower() for p in old).items() if n > 1}
    dupes |= {k for k, n in collections.Counter(e.path.lower() for e in package.entries).items() if n > 1}
    added_by_lower = {p.lower(): p for p in added if p.lower() not in dupes}
    renamed = {}
    for path in gone:
        twin = added_by_lower.get(path.lower())
        if twin is not None:
            renamed[path] = twin
    for was, is_now in renamed.items():
        if old[was].get("sha256") == now[is_now].sha256:
            unchanged += 1
        else:
            changed.append(is_now)

    records, record_baseline = {}, []
    for path, was in (manifest.get("plugins") or {}).items():
        if path not in now:
            continue
        record_baseline.append(path)
        if parsed and path in parsed:
            current, current_masters = of_plugin(parsed[path])
        else:
            current, current_masters = fingerprints(package, path)
        if current is None:
            continue  # unparseable: CH-PLG-001 reports it, and there is nothing to diff
        entry = _record_changes(decode(was.get("records") or []), current,
                                was.get("masters") or [], current_masters)
        if entry.get("renumbered") or any(entry[key] for key in ("changed", "new", "removed")):
            records[path] = entry

    return {
        "missing": sorted(p for p in gone if p not in renamed),
        "changed": sorted(changed),
        "new": sorted(p for p in added if p not in set(renamed.values())),
        "unchanged": unchanged,
        "records": records,
        "record_baseline": sorted(record_baseline),
    }


def cached_diff(ctx):
    """One parse of one package per run: the plugin checks and the scope share the same objects.

    Measured on Wyrmstooth (103,224 records), isolated: the diff alone takes 0.69 s re-parsing and
    0.13 s when handed the parsed plugin (the parse is 0.57 s of that). End to end the difference
    hides in run-to-run noise, because hashing the package's files dominates a verify.
    """
    def build():
        from .plugins import _plugins  # local: keeps the module graph flat
        parsed = {entry.path: plugin for entry, plugin, error in _plugins(ctx) if plugin is not None}
        return diff(ctx.baseline, ctx.package, parsed)

    return ctx.cache("baseline-diff", build)


@rule("CH-BL-001")
def baseline_files_present(ctx):
    if not ctx.baseline:
        return []
    out = []
    for path in cached_diff(ctx)["missing"]:
        out.append(Finding("CH-BL-001", "major",
                           "File in the baseline is missing from this package: {}".format(path),
                           "Players who installed the previous release keep this file. If the "
                           "removal is intended, record it in the new manifest deliberately.",
                           path, "MEASURED"))
    return out


@rule("CH-BL-002")
def baseline_records_present(ctx):
    if not ctx.baseline:
        return []
    data = cached_diff(ctx)
    out = []
    if not data["record_baseline"] and any(
            os.path.splitext(p.lower())[1] in PLUGIN_EXT for p in ctx.baseline.get("files") or {}):
        out.append(Note("CH-BL-002", "the baseline carries no record fingerprints (it was written "
                                     "with --no-records), so deleted records and record-level scope "
                                     "did not run"))
    for path, entry in sorted(data["records"].items()):
        removed = entry.get("removed") or []
        if not removed:
            continue
        out.append(Finding("CH-BL-002", "major",
                           "{} record(s) in the baseline are gone from {}".format(len(removed), path),
                           "First: {}. A save or another plugin may still reference these FormIDs. "
                           "If the removal is intended, record it in the new manifest "
                           "deliberately.".format(", ".join(removed[:5])),
                           path, "MEASURED", records=tuple(removed)))
    return out


def _current_plugins(ctx):
    from .plugins import _plugins  # local: keeps the module graph flat
    return {entry.path: plugin for entry, plugin, error in _plugins(ctx) if plugin is not None}


@rule("CH-BL-003")
def baseline_masters(ctx):
    """A plugin's master list is how a save finds its records: moving one moves every FormID's index."""
    if not ctx.baseline:
        return []
    current = _current_plugins(ctx)
    out = []
    for path, was in sorted((ctx.baseline.get("plugins") or {}).items()):
        plugin = current.get(path)
        old = was.get("masters")
        if plugin is None or old is None:
            continue
        new = plugin.masters
        old_low, new_low = [m.lower() for m in old], [m.lower() for m in new]
        if old_low == new_low:
            continue
        removed = [m for m in old if m.lower() not in new_low]
        added = [m for m in new if m.lower() not in old_low]
        if removed or new_low[:len(old_low)] != old_low:
            out.append(Finding("CH-BL-003", "major",
                               "Master list changed in a way that moves FormID indexes: {}".format(path),
                               "Before: {}. Now: {}. A master removed, or put before an existing one, "
                               "changes the index in every FormID of this plugin, so saves made with "
                               "the previous release no longer point at the right records.".format(
                                   ", ".join(old), ", ".join(new)), path, "MEASURED"))
        elif added:
            out.append(Finding("CH-BL-003", "minor",
                               "New master since the baseline: {}".format(", ".join(added)),
                               "{} now needs {}. Saves stay valid, but players without it cannot load "
                               "the plugin: state it as a requirement.".format(path, ", ".join(added)),
                               path, "MEASURED"))
    return out


@rule("CH-BL-004")
def baseline_flags(ctx):
    """The ESM or light flag changes which load order slot a plugin takes: saves lose their place."""
    if not ctx.baseline:
        return []
    current = _current_plugins(ctx)
    out, unknown = [], False
    for path, was in sorted((ctx.baseline.get("plugins") or {}).items()):
        plugin = current.get(path)
        if plugin is None:
            continue
        if was.get("flags") is None:
            unknown = True
            continue
        changed = (plugin.flags ^ was["flags"]) & (esp.ESM | esp.ESL)
        if changed:
            what = ", ".join(name for bit, name in ((esp.ESL, "light (ESL)"), (esp.ESM, "master (ESM)"))
                             if changed & bit)
            out.append(Finding("CH-BL-004", "major",
                               "Plugin flag changed since the baseline: {}".format(what),
                               "{} changed its {} flag. The flag decides the load order slot and, for "
                               "a light plugin, how FormIDs are stored, so an existing save no longer "
                               "finds this plugin's records. Treat it as a new plugin: new game, or "
                               "a save-safe conversion.".format(path, what), path, "MEASURED"))
    if unknown:
        out.append(Note("CH-BL-004", "the baseline was written before CodeHair 0.8.0 and stores no "
                                     "plugin flags, so a changed ESL/ESM flag could not be checked"))
    return out
