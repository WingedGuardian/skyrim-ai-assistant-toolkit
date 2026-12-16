"""Package-layout rules: paths, scaffolding, junk, FOMOD wiring, claims about the package itself."""
from __future__ import annotations

import os
import re

from ..model import Finding, Note
from . import fomod, rule

# Source: a review/redistribution problem, so it blocks. Artefacts: bloat, so minor.
SOURCE_EXT = {".sln", ".vcxproj", ".vcxproj.user", ".filters", ".cpp", ".cxx", ".cc", ".c", ".hpp", ".h"}
BUILD_EXT = {".obj", ".lib", ".pdb", ".ilk", ".exp", ".pch", ".ncb", ".suo", ".idb"}
JUNK_NAMES = {".ds_store", "thumbs.db", "ehthumbs.db", "desktop.ini", ".directory", "icon\r"}
JUNK_EXT = {".log", ".bak", ".tmp", ".old", ".orig", ".psd", ".swp", ".lnk", ".url", ".rej"}

ABSOLUTE_RE = re.compile(r"^(?:[A-Za-z]:|/|\\\\)")


def _root_entries(ctx):
    return [e for e in ctx.entries() if "/" not in e.path]


@rule("CH-PKG-001")
def unsafe_paths(ctx):
    out = []
    for e in ctx.entries():
        p = e.path
        why = None
        if ABSOLUTE_RE.match(p):
            why = "absolute path"
        elif "\\" in p:
            why = "backslash path separator (ambiguous on extraction)"
        elif ".." in p.split("/"):
            why = "parent-directory (`..`) segment"
        if why:
            out.append(Finding("CH-PKG-001", "blocker",
                               "Unsafe entry path: {}".format(p), why, p, "MEASURED"))
    return out


@rule("CH-PKG-002")
def case_collisions(ctx):
    groups = {}
    for e in ctx.entries():
        groups.setdefault(e.path.lower(), []).append(e.path)
    out = []
    for lower, paths in sorted(groups.items()):
        if len(paths) > 1:
            out.append(Finding("CH-PKG-002", "major",
                               "Two entries differ only by case: {}".format(" / ".join(sorted(paths))),
                               "On Windows one silently replaces the other. Keep a single spelling.",
                               paths[0], "MEASURED"))
    return out


@rule("CH-PKG-003")
def scaffolding(ctx):
    allowed = ctx.cfg.get("allowed_source_dirs") or []
    sources, nested = [], []
    for e in ctx.entries():
        low = e.path.lower()
        if any(low.startswith(d + "/") for d in allowed):
            continue
        ext = os.path.splitext(low)[1]
        if ext in SOURCE_EXT:
            sources.append(e)
        elif ext == ".zip" and "/" in low:
            nested.append(e)

    out = [Finding("CH-PKG-003", "blocker",
                   "Archive inside the package: {}".format(e.path),
                   "A nested zip is a source bundle or a stale build; players will install it "
                   "as an inert file.", e.path, "MEASURED")
           for e in nested]
    if not sources:
        return out
    # An install is not a release: source trees arrive as their own mod folder ("... source"),
    # and a modlist scan counted 5,223 of them in 9 packages. Recorded, never silently dropped.
    if ctx.profile == "installed":
        out.append(Note("CH-PKG-003", "{} source file(s) not reported: profile=installed (source "
                                       "trees are a release question, not an install one)".format(
                                           len(sources))))
        return out
    out.extend(Finding("CH-PKG-003", "blocker",
                       "Native source shipped: {}".format(e.path),
                       "The main package carries what goes into Data/ plus player docs; source "
                       "belongs in its own download.", e.path, "MEASURED")
               for e in sources)
    return out


@rule("CH-PKG-012")
def build_artefacts(ctx):
    """A rule emits only its own id: an id emitted from another rule's check has no check of its
    own, which the registry test reports and the mutation gate cannot cover."""
    allowed = ctx.cfg.get("allowed_source_dirs") or []
    out = []
    for e in ctx.entries():
        low = e.path.lower()
        if any(low.startswith(d + "/") for d in allowed):
            continue
        if os.path.splitext(low)[1] in BUILD_EXT:
            out.append(Finding("CH-PKG-012", "minor",
                               "Build artefact shipped: {}".format(e.path),
                               "Not loaded by the game; bloat, and a .pdb leaks symbols.",
                               e.path, "MEASURED"))
    return out


@rule("CH-PKG-004")
def junk_files(ctx):
    """Aggregated per kind: a texture pack carried 57 Thumbs.db, and 57 identical findings are
    noise, not 57 decisions."""
    groups = {}
    for e in ctx.entries():
        name = e.path.rsplit("/", 1)[-1].lower()
        ext = os.path.splitext(name)[1]
        if name in JUNK_NAMES:
            groups.setdefault(name, []).append(e.path)
        elif ext in JUNK_EXT:
            groups.setdefault(ext, []).append(e.path)
    return [Finding("CH-PKG-004", "minor",
                    "{} junk file(s): {}".format(len(paths), kind),
                    "First: {}. Not mod content; usually zipped mid-edit or a Windows folder "
                    "artefact.".format(paths[0]), paths[0], "MEASURED", files=tuple(paths))
            for kind, paths in sorted(groups.items())]


@rule("CH-PKG-007")
def empty_package(ctx):
    if ctx.entries():
        return []
    return [Finding("CH-PKG-007", "blocker", "The package holds no files",
                    "Nothing would be installed.", "", "MEASURED")]


# ---------------------------------------------------------------- FOMOD
# The installer policy lives in checks/fomod.py: one owner for the three checks below and for the
# version claim in content.py. A second copy of this rule is how the nested-Info bug happened.


@rule("CH-PKG-008")
def fomod_xml_parses(ctx):
    out = []
    for name in (fomod.MODULE_CONFIG, fomod.INFO):
        entry = fomod.installer(ctx, name)
        if entry is None:
            continue
        root, error = fomod.parse(ctx, entry)
        if error:
            out.append(Finding("CH-PKG-008", "blocker",
                               "FOMOD XML does not parse: {}".format(entry.path), error,
                               entry.path, "MEASURED"))
    return out


def _fomod_sources(ctx):
    """[(installer entry, [(declared source, resolved path)])] for the package's installer."""
    def build():
        entry = fomod.installer(ctx, fomod.MODULE_CONFIG)
        if entry is None:
            return []
        root, error = fomod.parse(ctx, entry)
        if error:
            return []
        sources = []
        for el in root.iter():
            if el.tag.lower() == "file" and el.get("source"):
                src = el.get("source").replace("\\", "/").strip("/")
                # FOMOD paths are relative to the package ROOT (the folder holding fomod/), not to fomod/ itself.
                sources.append((src, src))
        return [(entry, sources)]

    return ctx.cache("fomod-sources", build)


@rule("CH-PKG-005")
def fomod_sources_exist(ctx):
    names = ctx.package.names_lower
    out = []
    # Only the root fomod/ is an installer, so a nested ModuleConfig is deliberately not checked.
    # Deliberately is not silently: say so, or a package that fails to install looks verified.
    nested = fomod.nested_configs(ctx)
    if nested:
        out.append(Note("CH-PKG-005", "{} ModuleConfig.xml file(s) sit outside fomod/ and were not "
                                       "checked ({}); only <root>/fomod/ is treated as an installer, "
                                       "so the FOMOD source, destination and XML checks did not run "
                                       "on them".format(len(nested), ", ".join(e.path for e in nested[:3]))))
    for entry, sources in _fomod_sources(ctx):
        for declared, resolved in sources:
            if resolved.lower() not in names:
                out.append(Finding("CH-PKG-005", "blocker",
                                   "FOMOD source is not in the package: {}".format(declared),
                                   "Resolved to {!r}; the installer would copy nothing for that "
                                   "option.".format(resolved), entry.path, "MEASURED"))
    return out


@rule("CH-PKG-006")
def fomod_destinations(ctx):
    entry = fomod.installer(ctx, fomod.MODULE_CONFIG)
    if entry is None:
        return []
    root, error = fomod.parse(ctx, entry)
    if error:
        return []
    out = []
    # `destination` sits on <file> and <folder> as well as <install>; a check that only read
    # <install> would pass every real FOMOD while looking implemented.
    for el in root.iter():
        dest = (el.get("destination") or "").strip()
        if not dest:
            continue
        norm = dest.replace("\\", "/")
        if ABSOLUTE_RE.match(norm) or ".." in norm.split("/"):
            out.append(Finding("CH-PKG-006", "blocker",
                               "FOMOD destination escapes the Data folder: {}".format(dest),
                               "<{}> in {}. The installer could write outside the game's "
                               "Data folder.".format(el.tag, entry.path), entry.path, "MEASURED"))
    return out


@rule("CH-PKG-017")
def fomod_schema(ctx):
    entry = fomod.installer(ctx, fomod.MODULE_CONFIG)
    if entry is None:
        return []
    root, error = fomod.parse(ctx, entry)
    if error:
        return []  # CH-PKG-008 reports it
    return [Finding("CH-PKG-017", "blocker", "FOMOD breaks the installer schema: " + message,
                    "At {}. Vortex validates ModuleConfig.xml against the ModConfig 5.0 schema and "
                    "fails the install; Mod Organizer 2 does not, so this passes an MO2 test.".format(path),
                    entry.path, "MEASURED") for path, message in fomod.schema_errors(root)]


@rule("CH-PKG-018")
def fomod_flags_never_set(ctx):
    entry = fomod.installer(ctx, fomod.MODULE_CONFIG)
    if entry is None:
        return []
    root, error = fomod.parse(ctx, entry)
    if error:
        return []
    return [Finding("CH-PKG-018", "major",
                    "FOMOD reads a flag nothing sets: {} = {}".format(flag, value),
                    "A <flagDependency> needs {!r} = {!r} but no <flag> sets that pair, so what it guards "
                    "can never appear.".format(flag, value), entry.path, "MEASURED")
            for flag, value in fomod.flag_issues(root)]


@rule("CH-PKG-011")
def private_plugins(ctx):
    private = set(ctx.cfg.get("private_plugins") or [])
    if not private:
        return []
    out = []
    for e in ctx.entries():
        if e.path.rsplit("/", 1)[-1].lower() in private:
            out.append(Finding("CH-PKG-011", "blocker",
                               "Private plugin inside the package: {}".format(e.path),
                               "Named in the config's private_plugins list; publishing it is a "
                               "leak, not a packaging style question.", e.path, "MEASURED"))
    return out


@rule("CH-PKG-009")
def readme_and_license(ctx):
    # An install is not a release: no readme at the root is normal (it lives on the mod page).
    # Recorded as a note rather than silently skipped, so "clean" never means "the rule ran".
    if ctx.profile == "installed":
        return [Note("CH-PKG-009", "release-hygiene rule not applied: profile=installed (a modlist "
                                   "folder, not a package being published)")]
    names = [e.path.rsplit("/", 1)[-1].lower() for e in _root_entries(ctx)]
    missing = []
    if not any(n.startswith("readme") for n in names):
        missing.append("readme")
    if not any(n.startswith(("license", "licence", "copying")) for n in names):
        missing.append("license")
    if not missing:
        return []
    # One finding for the package, not one per missing file: this is hygiene, and doubling the
    # noise on a hundred mods makes the report unreadable.
    return [Finding("CH-PKG-009", "minor",
                    "No {} at the package root".format(" and no ".join(missing)),
                    "Players install a folder with no instructions or terms.", "", "MEASURED")]


# ---------------------------------------------------------------- archives and Windows names

BSA_LE_VERSION = 104
BSA_SE_VERSION = 105
BSA_MAX_BYTES = 2 * 1024 ** 3
RESERVED_NAMES = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} | {
    "lpt%d" % i for i in range(1, 10)}
ILLEGAL_CHARS = set('<>:"|?*')
LONG_PATH = 200


@rule("CH-PKG-013")
def bsa_header(ctx):
    """Check BSA magic, target format, and archive size."""
    is_le = ctx.cfg.get("target") == "le"
    expected = BSA_LE_VERSION if is_le else BSA_SE_VERSION
    edition = "Skyrim LE" if is_le else "Skyrim SE"
    out = []
    for e in ctx.entries():
        if not e.path.lower().endswith(".bsa"):
            continue
        head = ctx.package.head(e.path, 12)
        problem = None
        if len(head) < 12 or head[:4] != b"BSA\0":
            problem = "does not start with a BSA header (first bytes {!r})".format(head[:4])
        else:
            version = int.from_bytes(head[4:8], "little")
            if version != expected:
                description = {103: "Oblivion", 104: "Oldrim / Skyrim LE", 105: "Skyrim SE"}.get(
                    version, "unrecognized format")
                problem = "is BSA version {} ({}); {} reads version {}".format(
                    version, description, edition, expected)
        if problem is None and e.size > BSA_MAX_BYTES:
            problem = "is {:.2f} GiB; the game cannot load a BSA over 2 GiB".format(e.size / 1024 ** 3)
        if problem:
            out.append(Finding("CH-PKG-013", "major", "Archive {} cannot load: {}".format(edition, e.path),
                               "{} {}.".format(e.path, problem), e.path, "MEASURED"))
    return out


@rule("CH-PKG-014")
def bsa_name(ctx):
    """The game loads a BSA by plugin name: `<plugin>.bsa` or `<plugin> - <anything>.bsa`."""
    stems = {os.path.splitext(os.path.basename(e.path))[0].lower()
             for e in ctx.entries() if os.path.splitext(e.path.lower())[1] in (".esp", ".esm", ".esl")}
    out = []
    if not stems:
        return out
    for e in ctx.entries():
        if not e.path.lower().endswith(".bsa"):
            continue
        base = os.path.splitext(os.path.basename(e.path))[0].lower()
        if any(base == s or base.startswith(s + " - ") or base.startswith(s + "_") for s in stems):
            continue
        out.append(Finding("CH-PKG-014", "minor", "Archive name matches no plugin: {}".format(e.path),
                           "{} is loaded automatically only when it is named after a plugin that is "
                           "enabled ({}). Otherwise it needs an sResourceArchiveList entry in an INI, "
                           "or its files never load.".format(e.path, ", ".join(sorted(stems)[:3])),
                           e.path, "MEASURED"))
    return out


@rule("CH-PKG-015")
def windows_names(ctx):
    """A path Windows cannot create stops the extraction, or fails on a long install path."""
    out = []
    for e in ctx.entries():
        problem = None
        for part in e.path.split("/"):
            stem = part.split(".")[0].lower()
            if stem in RESERVED_NAMES:
                problem = "uses the reserved Windows device name {!r}".format(part)
            elif part.endswith((".", " ")):
                problem = "has a name ending in a dot or space ({!r}), which Windows strips".format(part)
            elif any(c in ILLEGAL_CHARS or ord(c) < 32 for c in part):
                problem = "has a character Windows does not allow in a file name ({!r})".format(part)
            if problem:
                break
        if problem:
            out.append(Finding("CH-PKG-015", "major", "Path Windows cannot create: {}".format(e.path),
                               "{} {}.".format(e.path, problem), e.path, "MEASURED"))
        elif len(e.path) > LONG_PATH:
            out.append(Finding("CH-PKG-015", "minor",
                               "Very long path ({} characters): {}".format(len(e.path), e.path),
                               "Windows stops at 260 characters in total, and a mod manager adds its own "
                               "mods folder and the mod's name in front of this path.",
                               e.path, "MEASURED"))
    return out


@rule("CH-PKG-016")
def zip_entries(ctx):
    """A zip entry nobody can extract without a password, or in a method Windows Explorer lacks."""
    out = []
    for name, (flags, method) in sorted(ctx.package.zip_meta.items()):
        if flags & 0x1:
            out.append(Finding("CH-PKG-016", "major", "Encrypted zip entry: {}".format(name),
                               "A player cannot install {} without the password.".format(name),
                               name, "MEASURED"))
        elif method not in (0, 8):
            names = {9: "Deflate64", 12: "BZIP2", 14: "LZMA", 93: "Zstandard", 95: "XZ", 98: "PPMd"}
            out.append(Finding("CH-PKG-016", "minor",
                               "Zip entry in an unusual compression ({}): {}".format(
                                   names.get(method, method), name),
                               "7-Zip and mod managers extract it; Windows Explorer and some "
                               "installers cannot. A 7z archive or ordinary deflate is the safe "
                               "choice.", name, "MEASURED"))
    return out
