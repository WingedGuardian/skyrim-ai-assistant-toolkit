"""Plugin rules: does the file load, and does it depend on something the player has?"""
from __future__ import annotations

import os
from fnmatch import fnmatch
from functools import lru_cache

from .. import esp
from ..model import Finding, Note
from . import rule

PLUGIN_EXT = esp.PLUGIN_EXT

# A Skyrim SE plugin carries header version 1.7 (0.94 is Oldrim). Float32 1.7 is 1.70000005.
MIN_HEADER_VERSION = 1.69
# A light plugin has 12 bits of object id: 0x000-0xFFF. The Creation Kit allocates from 0x800.
LIGHT_FIRST, LIGHT_LAST = 0x800, 0xFFF
LIGHT_CAPACITY = LIGHT_LAST - LIGHT_FIRST + 1


def _is_light(entry, plugin):
    """The game treats a file named .esl as light whether or not its header says so."""
    return plugin.is_light or entry.path.lower().endswith(".esl")


def _plugins(ctx):
    """[(entry, Plugin|None, error|None)] for every plugin entry, parsed once."""

    def build():
        out = []
        for e in ctx.entries():
            if os.path.splitext(e.path.lower())[1] not in PLUGIN_EXT:
                continue
            try:
                out.append((e, esp.parse(ctx.package.read(e.path)), None))
            except esp.PluginError as exc:
                out.append((e, None, str(exc)))
        return out

    return ctx.cache("plugins", build)


@rule("CH-PLG-001")
def plugins_parse(ctx):
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error:
            out.append(Finding("CH-PLG-001", "blocker",
                               "Plugin cannot be parsed: {}".format(entry.path), error,
                               entry.path, "MEASURED"))
    return out


def _installed_masters(ctx):
    """Base names of every plugin under the configured mods folder, walked once per root."""

    def build():
        root = ctx.cfg.get("installed_masters_root")
        if not root or not os.path.isdir(root):
            return frozenset()
        return _plugin_names_under(os.path.abspath(root))

    return ctx.cache("installed-masters", build)


@lru_cache(maxsize=4)
def _plugin_names_under(root):
    found = set()
    for base, dirs, files in os.walk(root):
        for name in files:
            if os.path.splitext(name.lower())[1] in PLUGIN_EXT:
                found.add(name.lower())
    return frozenset(found)


def _is_official(master, cfg):
    low = master.lower()
    if low in set(cfg.get("known_masters") or []):
        return True
    return any(fnmatch(low, pattern) for pattern in (cfg.get("official_master_patterns") or []))


@rule("CH-PLG-002")
def masters_available(ctx):
    declared = set(ctx.cfg.get("declared_masters") or [])
    shipped = ctx.package.basenames_lower
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error:
            continue
        installed = _installed_masters(ctx)
        for master in plugin.masters:
            low = master.lower()
            if _is_official(master, ctx.cfg) or low in shipped or low in declared:
                continue
            if low in installed:
                out.append(Finding("CH-PLG-002", "info",
                                   "Master provided by another installed mod: {}".format(master),
                                   "{} does not ship it. On this machine it is installed; a player "
                                   "only has it if the mod page states it as a requirement.".format(
                                       entry.path), entry.path, "MEASURED"))
                continue
            out.append(Finding("CH-PLG-002", "major",
                               "Master neither vanilla, shipped, nor declared: {}".format(master),
                               "{} needs it. On a fresh install the plugin fails to load; on the "
                               "author's install it works, which is why in-game testing cannot "
                               "catch this class.".format(entry.path),
                               entry.path, "MEASURED"))
    return out


@rule("CH-PLG-003")
def light_plugin_formids(ctx):
    """A light plugin's object id is 12 bits at runtime. Bits 12-23 set is unrepresentable.

    Aggregated per plugin: one ESL had 2,409 records, and 2,409 identical findings bury the one
    that matters.
    """
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error or not _is_light(entry, plugin):
            continue
        wide = [r for r in plugin.new_records() if r.formid & 0x00FFF000]
        if wide:
            out.append(Finding("CH-PLG-003", "major",
                               "{} light-plugin record(s) do not fit in 12 bits".format(len(wide)),
                               "First: {} {:08X} {}. The runtime encodes a light plugin's object id "
                               "in 12 bits, so these ids cannot be represented.".format(
                                   wide[0].type, wide[0].formid, wide[0].edid or "(no EDID)"),
                               entry.path, "MEASURED",
                               records=tuple(esp.record_key(r) for r in wide)))
    return out


@rule("CH-PLG-005")
def light_plugin_low_ids(ctx):
    """Object ids below 0x800 are legal (measured on shipped ESLs) but non-standard."""
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error or not _is_light(entry, plugin):
            continue
        low = [r for r in plugin.new_records()
               if not (r.formid & 0x00FFF000) and (r.formid & 0xFFF) < 0x800]
        if low:
            smallest = min(r.formid for r in low)
            out.append(Finding("CH-PLG-005", "info",
                               "{} light-plugin record(s) use object ids below 0x800".format(len(low)),
                               "Smallest: {:08X}. Legal in the 12-bit space, but the Creation Kit "
                               "allocates from 0x800, so a tool that assumes that floor may "
                               "mishandle these.".format(smallest),
                               entry.path, "MEASURED",
                               records=tuple(esp.record_key(r) for r in low)))
    return out


@rule("CH-PLG-004")
def plugin_problems(ctx):
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error or not plugin.problems:
            continue
        detail = "\n".join(plugin.problems[:8])
        if len(plugin.problems) > 8:
            detail += "\n(+{} more)".format(len(plugin.problems) - 8)
        out.append(Finding("CH-PLG-004", "major",
                           "Plugin parsed only partly: {} problem(s)".format(len(plugin.problems)),
                           detail, entry.path, "MEASURED"))
    return out


@rule("CH-PLG-006")
def header_version(ctx):
    """Require HEDR and apply the SE-family minimum when appropriate."""
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error:
            continue
        version = plugin.header_version
        if version is None:
            out.append(Finding("CH-PLG-006", "major", "Plugin header has no HEDR version",
                               "{} has a TES4 record without a HEDR subrecord, so it declares no "
                               "version at all.".format(entry.path), entry.path, "MEASURED"))
        elif ctx.cfg.get("target") != "le" and version < MIN_HEADER_VERSION:
            out.append(Finding("CH-PLG-006", "major",
                               "Plugin header version is {:.2f}, below 1.7".format(version),
                               "{} declares header version {:.2f}. Skyrim SE plugins carry 1.7 "
                               "(0.94 is an Oldrim plugin, 0.85 is what a tool writes when it never "
                               "set one). Set Stats.Version to 1.7 in the Spriggit YAML and rebuild, "
                               "or edit the File Header in xEdit.".format(entry.path, version),
                               entry.path, "MEASURED"))
    return out


@rule("CH-PLG-007")
def light_plugin_next_id(ctx):
    """A light plugin whose Next Object ID is above 0xFFF breaks the first time it is edited.

    The records it has now are fine and the game loads it. But the Creation Kit and xEdit hand out
    ids from the header's Next Object ID, so the next record added gets an id a light plugin cannot
    hold ("invalid ObjectID ... for a light module"), which is where xEdit and TexGen stop.
    """
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error or not _is_light(entry, plugin):
            continue
        nid = plugin.next_object_id
        if nid is None or (nid & 0x00FFFFFF) <= LIGHT_LAST:
            continue
        own = [r.formid & 0x00FFFFFF for r in plugin.new_records()]
        top = max(own) if own else None
        if top is not None and top <= LIGHT_LAST:
            advice = "The highest own id is {:03X}, so Next Object ID can be set to {:03X}{}.".format(
                top, top + 1, "" if top < LIGHT_LAST else " (the plugin is then full)")
        elif top is None:
            advice = "The plugin has no records of its own, so Next Object ID can be set to 800."
        else:
            advice = "Own ids above FFF exist too (CH-PLG-003): fix those first."
        out.append(Finding("CH-PLG-007", "minor",
                           "Light plugin Next Object ID {:X} is above 0xFFF".format(nid & 0x00FFFFFF),
                           "{} is a light plugin, so a new record needs an id up to FFF. The next "
                           "record added in the Creation Kit or xEdit gets {:X}, which does not fit. "
                           "{}".format(entry.path, nid & 0x00FFFFFF, advice),
                           entry.path, "MEASURED"))
    return out


@rule("CH-PLG-008")
def light_candidates(ctx):
    """A plugin that is not light but would fit in the light range: one more plugin slot freed.

    Info only. Whether it SHOULD be light depends on what refers to its FormIDs, which the package
    cannot show, so the finding states what was measured and what to check first.
    """
    if ctx.is_vr:
        return []                    # Skyrim VR has no light plugins without extra support
    plugins = _plugins(ctx)
    depends = {}
    for entry, plugin, error in plugins:
        if error:
            continue
        for master in plugin.masters:
            depends.setdefault(master.lower(), []).append(entry.path)
    out = []
    for entry, plugin, error in plugins:
        if error or plugin.problems or _is_light(entry, plugin):
            continue
        own = [r.formid & 0x00FFFFFF for r in plugin.new_records()]
        if len(own) > LIGHT_CAPACITY:
            continue
        used_by = depends.get(os.path.basename(entry.path).lower(), [])
        caution = ("Renumbering changes FormIDs, so check first what refers to them by number: "
                   "other plugins that list this one as a master{}, saves already using it, "
                   "SkyPatcher/SPID/KID lines, and scripts with a hard-coded id.".format(
                       " (in this package: {})".format(", ".join(used_by)) if used_by else ""))
        if not own:
            title = "Could be a light plugin: it defines no records of its own"
            detail = ("{} only overrides records, so flagging it light needs no renumbering at all. "
                      "{}".format(entry.path, caution))
        elif all(LIGHT_FIRST <= i <= LIGHT_LAST for i in own):
            title = "Could be a light plugin as it is: all {} own ids are in 800-FFF".format(len(own))
            detail = ("{} defines {} record(s), ids {:03X}-{:03X}. Setting the light (ESL) flag is "
                      "enough, no renumbering. {}".format(entry.path, len(own), min(own), max(own),
                                                           caution))
        else:
            title = "Could be a light plugin after compacting its {} own records".format(len(own))
            detail = ("{} defines {} record(s) with ids {:X}-{:X}; a light plugin holds {}. It needs "
                      "its FormIDs compacted into 800-FFF, then the light flag (xEdit: Compact "
                      "FormIDs for ESL). {}".format(entry.path, len(own), min(own), max(own),
                                                    LIGHT_CAPACITY, caution))
        out.append(Finding("CH-PLG-008", "info", title, detail, entry.path, "MEASURED"))
    return out


@rule("CH-PLG-009")
def next_id_collides(ctx):
    """Next Object ID must be above the highest id the plugin already uses.

    The Creation Kit and xEdit hand the next new record the header's Next Object ID. At or below
    an id in use, that record is a second record with the same FormID.
    """
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error:
            continue
        nid = plugin.next_object_id
        own = [r.formid & 0x00FFFFFF for r in plugin.new_records()]
        if nid is None or not own:
            continue
        top = max(own)
        if (nid & 0x00FFFFFF) <= top:
            out.append(Finding("CH-PLG-009", "minor",
                               "Next Object ID {:X} is not above the highest own id {:X}".format(
                                   nid & 0x00FFFFFF, top),
                               "{} will give its next new record an id that is already in use. Set "
                               "Next Object ID to {:X} (or higher).".format(entry.path, top + 1),
                               entry.path, "MEASURED"))
    return out


@rule("CH-PLG-010")
def master_flag_order(ctx):
    """An ESM loads before every ESP, so an ESM cannot depend on a plugin that is not an ESM."""
    plugins = {os.path.basename(e.path).lower(): p for e, p, err in _plugins(ctx) if p is not None}
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error or not plugin.is_master_file:
            continue
        bad = [m for m in plugin.masters
               if m.lower() in plugins and not plugins[m.lower()].is_master_file
               and not plugins[m.lower()].is_light]
        if bad:
            out.append(Finding("CH-PLG-010", "major",
                               "ESM-flagged plugin has a master that is not an ESM: {}".format(
                                   ", ".join(bad)),
                               "{} is flagged ESM, so the game loads it before the ESPs. Its master "
                               "{} is not flagged ESM and loads after it, so the master is missing "
                               "when this plugin loads.".format(entry.path, ", ".join(bad)),
                               entry.path, "MEASURED"))
    return out


REFERENCE_TYPES = ("REFR", "ACHR", "ACRE", "PGRE", "PMIS", "PHZD", "PARW", "PBAR", "PBEA",
                   "PCON", "PFLA")
DELETED = 0x20


@rule("CH-PLG-011")
def deleted_references(ctx):
    """A deleted placed reference is a Creation Kit leftover xEdit's QA tells you to disable instead.

    Aggregated per plugin: one patch can delete hundreds, and the point is that it did.
    """
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error:
            continue
        gone = [r for r in plugin.records if r.type in REFERENCE_TYPES and r.flags & DELETED]
        if gone:
            out.append(Finding("CH-PLG-011", "minor",
                               "{} deleted placed reference(s)".format(len(gone)),
                               "First: {} {:08X}. A reference deleted by an override can crash "
                               "when something still points at it; xEdit's cleaning advice is to "
                               "disable it (and move it below the ground) rather than delete "
                               "it.".format(gone[0].type, gone[0].formid),
                               entry.path, "MEASURED",
                               records=tuple(esp.record_key(r) for r in gone)))
    return out


STRING_EXT = (".strings", ".dlstrings", ".ilstrings")


@rule("CH-PLG-012")
def localized_strings(ctx):
    """A plugin flagged localized keeps its text in Strings/<plugin>_<language>.* files."""
    paths = [e.path.lower() for e in ctx.entries()]
    has_archive = any(p.endswith((".bsa", ".ba2")) for p in paths)
    out = []
    for entry, plugin, error in _plugins(ctx):
        if error or not plugin.flags & esp.LOCALIZED:
            continue
        stem = os.path.splitext(os.path.basename(entry.path))[0].lower()
        found = any(p.endswith(STRING_EXT) and "strings/" in ("/" + p)
                    and os.path.basename(p).startswith(stem + "_") for p in paths)
        if found:
            continue
        if has_archive:
            out.append(Note("CH-PLG-012", "{} is flagged localized and no loose Strings file ships; the "
                                          "package has an archive, which was not opened".format(entry.path)))
            continue
        out.append(Finding("CH-PLG-012", "major",
                           "Localized plugin with no string tables: {}".format(entry.path),
                           "{} has the localized flag, so its names and text are looked up in "
                           "Strings/{}_<language>.STRINGS/.DLSTRINGS/.ILSTRINGS. None ships, so the "
                           "game shows blank text. Clear the flag, or ship the tables.".format(
                               entry.path, stem), entry.path, "MEASURED"))
    return out
