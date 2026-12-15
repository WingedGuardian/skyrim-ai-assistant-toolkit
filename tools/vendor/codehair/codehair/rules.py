"""The rule catalogue.

Every rule names, in `fails_when`, what concretely makes it go red. A rule with no honest answer
there is decoration, and the mutation gate (bench/mutation.py) refuses to cover it.

`tier` is the delivery tier the rule belongs to (ROADMAP.md). Tier 0 rules are implemented here.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    severity: str
    evidence: str
    tier: int
    fails_when: str
    where: str


def _r(id, title, severity, evidence, tier, fails_when, where):
    return Rule(id, title, severity, evidence, tier, fails_when, where)


RULES = {rule.id: rule for rule in (
    # ---------------------------------------------------------------- package layout
    _r("CH-PKG-001", "Unsafe path in package", "blocker", "MEASURED", 0,
       "an entry is absolute, uses a backslash separator, or contains a `..` segment",
       "every entry name, as stored in the zip or as walked on disk"),
    _r("CH-PKG-002", "Path collides ignoring case", "major", "MEASURED", 0,
       "two entries differ only by letter case, so one silently replaces the other on Windows",
       "every entry name, lower-cased"),
    _r("CH-PKG-003", "Native source or a nested archive shipped", "blocker", "MEASURED", 0,
       "in the release profile: a .sln/.vcxproj/.cpp/.h/.c sits inside the package outside "
       "Scripts/Source, or any profile: a .zip does. profile=installed records the source tree as "
       "a note, because there it is its own mod folder",
       "entry suffixes"),
    _r("CH-PKG-004", "Junk or editor-backup file", "minor", "MEASURED", 0,
       "an OS metadata file (.DS_Store, Thumbs.db, desktop.ini) or an editor/backup suffix "
       "(.log, .bak, .tmp, .old, .orig, .psd, .lnk, .url, .swp) is in the package",
       "every entry's base name and suffix"),
    _r("CH-PKG-005", "FOMOD source not in the package", "blocker", "MEASURED", 0,
       "a <file source=\"...\"> in <root>/fomod/ModuleConfig.xml resolves to no entry, so the "
       "installer copies nothing for that option. A ModuleConfig anywhere else in the tree is a "
       "build input: it is not checked, and a could-not-check note says so",
       "fomod/ModuleConfig.xml, sources resolved relative to the fomod/ folder"),
    _r("CH-PKG-006", "FOMOD destination escapes Data", "blocker", "MEASURED", 0,
       "an <install destination=\"...\"> holds `..` or is absolute, so the installer can "
       "write outside the game's Data folder",
       "fomod/ModuleConfig.xml, destination attributes"),
    _r("CH-PKG-007", "Package holds no files", "blocker", "MEASURED", 0,
       "the package (folder or zip) contains zero file entries",
       "the entry list"),
    _r("CH-PKG-008", "FOMOD XML does not parse", "blocker", "MEASURED", 0,
       "ModuleConfig.xml or Info.xml is not well-formed XML, so no mod manager can read it",
       "xml.etree parse of each fomod XML"),
    _r("CH-PKG-017", "FOMOD breaks the installer schema (Vortex refuses it)", "blocker", "MEASURED", 0,
       "<root>/fomod/ModuleConfig.xml is well-formed but does not follow the ModConfig 5.0 content models: an "
       "element out of order (<conditionFlags> before <description>), a <plugin> with neither <files> nor "
       "<conditionFlags>, an empty <files/>, a missing required attribute or a value outside an enumeration. "
       "Vortex validates against the schema and fails the whole install (`Sch_InvalidElementContentExpecting`); "
       "Mod Organizer 2 is forgiving, so this is invisible on an MO2 test",
       "fomod/ModuleConfig.xml element tree against the ModConfig 5.0 content models"),
    _r("CH-PKG-018", "FOMOD reads a flag that nothing sets", "major", "MEASURED", 0,
       "a <flagDependency flag=\"x\" value=\"y\"> in ModuleConfig.xml names a flag/value pair that no "
       "<conditionFlags><flag> sets, so the option, step or file pattern behind it can never be true in any "
       "mod manager",
       "fomod/ModuleConfig.xml flagDependency and flag elements"),
    _r("CH-PKG-009", "No readme or no license at the package root", "minor", "MEASURED", 0,
       "in the release profile only: no entry at the package root is named readme* and none is "
       "named license*/licence*/copying*. profile=installed records a note instead, because an "
       "install keeps those on the mod page",
       "base names of the package root entries"),
    _r("CH-PKG-011", "Private plugin inside the package", "blocker", "MEASURED", 0,
       "a file named in the config's `private_plugins` list is inside the package, at any depth",
       "config private_plugins against every entry base name"),
    _r("CH-PKG-012", "Build artefact shipped", "minor", "MEASURED", 0,
       "a .pdb/.obj/.lib/.ilk/.exp/.pch/.ncb/.suo/.idb sits inside the package. Harmless in game "
       "but bloat, and a .pdb leaks symbols",
       "entry suffixes of the binary build-artefact set"),
    _r("CH-PKG-013", "Archive Skyrim SE cannot load", "major", "MEASURED", 0,
       "a .bsa does not start with the BSA magic, is BSA version 103 (Oblivion) or 104 (Oldrim / "
       "Skyrim LE) instead of 105, or is over 2 GiB",
       "the first 12 bytes and the size of every .bsa"),
    _r("CH-PKG-014", "Archive name matches no plugin", "minor", "MEASURED", 0,
       "a .bsa is not named `<plugin>.bsa`, `<plugin> - <anything>.bsa` or `<plugin>_<anything>.bsa` "
       "after any plugin in the package, so the game does not load it by itself",
       "every .bsa name against the plugin names in the package"),
    _r("CH-PKG-015", "Path Windows cannot create", "major", "MEASURED", 0,
       "a path uses a reserved device name (CON, NUL, COM1...), ends in a dot or space, or holds one "
       "of < > : \" | ? * or a control character (major); a path over 200 characters is minor",
       "every entry name"),
    _r("CH-PKG-016", "Zip entry that is encrypted or in an unusual compression", "major", "MEASURED", 0,
       "a zip entry has the encryption flag (major), or uses a method other than stored/deflate "
       "(minor: Windows Explorer and some installers cannot extract it)",
       "the flag bits and compression method of every zip entry"),

    # ---------------------------------------------------------------- plugins
    _r("CH-PLG-001", "Plugin cannot be parsed", "blocker", "MEASURED", 0,
       "the TES4 header is missing, a record runs past its group, or a GRUP has an impossible "
       "size: the game would not load this file either",
       "the bytes of every .esp/.esm/.esl"),
    _r("CH-PLG-002", "Master is neither official, shipped, nor declared", "major", "MEASURED", 0,
       "a plugin lists a master that is not official content (base game, SkyrimVR, or a Creation "
       "Club `cc*` file matched by `official_master_patterns`), is not inside the package, and is "
       "not in the config's `declared_masters`. With `installed_masters_root` set and the master "
       "present in another installed package, the finding is info instead of major",
       "each plugin's MAST subrecords"),
    _r("CH-PLG-003", "Light plugin record cannot fit in 12 bits", "major", "MEASURED", 0,
       "an ESL-flagged plugin defines a record whose FormID uses bits 12-23: the runtime encodes a "
       "light plugin's object id in 12 bits, so the id cannot be represented",
       "record FormIDs of every ESL-flagged plugin, aggregated per plugin"),
    _r("CH-PLG-005", "Light plugin object id below 0x800", "info", "MEASURED", 0,
       "an ESL-flagged plugin defines records with object ids below 0x800. Legal in the 12-bit "
       "space -- measured on shipped ESLs (0x1c, 0x27, 0x2f9) -- but the Creation Kit allocates "
       "from 0x800, so it is non-standard rather than broken",
       "record FormIDs of every ESL-flagged plugin, aggregated per plugin"),
    _r("CH-PLG-004", "Plugin parsed only partly", "major", "MEASURED", 0,
       "the parser reports a compressed record that does not inflate, a duplicate FormID, a "
       "dangling XXXX, or a master index past the master list",
       "Plugin.problems from the independent parser"),
    _r("CH-PLG-006", "Plugin header version below 1.7", "major", "MEASURED", 0,
       "a plugin's HEDR version is below 1.7 (Skyrim SE plugins carry 1.7; 0.94 is Oldrim and 0.85 "
       "is what a tool writes when it never set one), or the header has no HEDR at all",
       "the HEDR version float of every .esp/.esm/.esl"),
    _r("CH-PLG-007", "Light plugin Next Object ID above 0xFFF", "minor", "MEASURED", 0,
       "a light plugin (ESL flag, or a file named .esl) has a header Next Object ID above 0xFFF. "
       "The game loads it, but the next record added in the Creation Kit or xEdit gets an id a "
       "light plugin cannot hold, which is where xEdit and TexGen stop (\"invalid ObjectID for a "
       "light module\")",
       "the HEDR Next Object ID of every light plugin, with the highest own id for the advice"),
    _r("CH-PLG-008", "Plugin could be a light plugin", "info", "MEASURED", 0,
       "a plugin that is not light defines no records of its own, or all its own ids are in "
       "800-FFF, or it has at most 2048 own records (it then needs its FormIDs compacted). Not "
       "reported for a VR target. The finding names what to check before renumbering: dependents, "
       "saves, SkyPatcher/SPID lines, hard-coded ids",
       "the own record FormIDs of every plugin that is not light"),
    _r("CH-PLG-009", "Next Object ID not above the highest own id", "minor", "MEASURED", 0,
       "a plugin's header Next Object ID is at or below the highest object id it defines, so the "
       "next record added in the Creation Kit or xEdit gets an id that is already in use",
       "the HEDR Next Object ID against the plugin's own record ids"),
    _r("CH-PLG-010", "ESM-flagged plugin with a master that is not an ESM", "major", "MEASURED", 0,
       "a plugin flagged ESM lists a master that is in the package and is neither flagged ESM nor "
       "light: the game loads the ESM first, so its master is missing",
       "the ESM flag of each plugin against the flags of its masters in the package"),
    _r("CH-PLG-011", "Deleted placed reference", "minor", "MEASURED", 0,
       "a REFR/ACHR/ACRE or projectile/hazard reference record carries the deleted flag (0x20). "
       "xEdit's cleaning advice is to disable it instead",
       "the record flags of every placed reference, aggregated per plugin"),
    _r("CH-PLG-012", "Localized plugin with no string tables", "major", "MEASURED", 0,
       "a plugin with the localized flag (0x80) ships no Strings/<plugin>_<language>.STRINGS, "
       ".DLSTRINGS or .ILSTRINGS. A Note instead when the package holds an archive that was not "
       "opened",
       "the localized flag against the Strings files in the package"),

    # ---------------------------------------------------------------- scripts
    _r("CH-SCR-001", "Script source with no compiled script", "major", "READ", 0,
       "a .psc under Scripts/Source/ (the mod's own script) has no matching loose .pex and the "
       "package ships no BSA/BA2 that could hold it -> major. The same for a .psc anywhere else "
       "is minor: a source dump legitimately holds vanilla sources and CK leftovers. With an "
       "archive present, a could-not-check note instead",
       "Scripts/*.pex against every .psc, and the .psc's folder"),
    _r("CH-SCR-002", "Compiled script without its source", "info", "READ", 0,
       "a .pex has no matching .psc, so nobody can review or recompile it",
       "Scripts/*.pex against Scripts/Source/*.psc"),
    _r("CH-SCR-003", "Not a Papyrus compiled script", "major", "MEASURED", 0,
       "a .pex does not start with the Papyrus magic (raw or zlib-compressed), so the engine "
       "rejects it",
       "the first five bytes, decompressed when the compressed magic is present"),
    _r("CH-SCR-004", "Compiled script does not match its source", "major", "MEASURED", 0,
       "a .pex, decompiled with Champollion, declares different properties, functions or events than the "
       ".psc shipped beside it: the game runs the .pex, so the source players read is not what runs. "
       "A Note (not a pass) when Champollion is missing or a script cannot be decompiled",
       "every .pex that has a .psc in the package"),

    # ---------------------------------------------------------------- Papyrus / plugin bindings
    # Run by the vendored mod-issue-finder (codehair/vendor). DEFINITE -> major, LIKELY -> minor,
    # REVIEW -> info; severity is the finder's grade, the figure below is the usual one.
    _r("CH-PAP-001", "Script property the plugin never fills", "minor", "MEASURED", 0,
       "a script declares an object property and no record in the shipped plugins binds a value to it",
       "script properties against every plugin's VMAD"),
    _r("CH-PAP-002", "Unbound property used with no None check", "major", "MEASURED", 0,
       "a property no record fills is used (a method is called on it) with no None guard in front of it: "
       "the Last Seed ArnleifChest bug",
       "A1 plus a read of the script body"),
    _r("CH-PAP-003", "Plugin binds a property the script does not declare", "info", "MEASURED", 0,
       "a record's script entry fills a property that the compiled script no longer has (plugin and "
       "script built from different sources)",
       "VMAD properties against the script's declared properties, parents included"),
    _r("CH-PAP-004", "GetFormFromFile on another plugin", "minor", "READ", 0,
       "a script fetches a record from a plugin that is not this one and not a base master, with no "
       "availability check. Major when --load-order-dir shows that plugin is not active",
       "every GetFormFromFile call, guards at the call site included"),
    _r("CH-PAP-005", "Wait loop that times out and carries on", "minor", "INFERRED", 0,
       "a loop waits on a flag with a timeout counter and nothing after it tests the flag: the Campfire "
       "placement-lock bug. Info when the timeout branch returns",
       "while loops in every script"),
    _r("CH-PAP-006", "Loop with no wait and no progress", "minor", "INFERRED", 0,
       "a while loop whose body neither yields nor changes its own condition starves Papyrus",
       "while loops in every script"),
    _r("CH-PAP-007", "Timer registered once and never re-armed, or never unregistered", "info", "INFERRED", 0,
       "RegisterForSingleUpdate with no re-register in OnUpdate, or RegisterForUpdate never unregistered",
       "register/unregister calls per script"),
    _r("CH-PAP-008", "Storage state that is only ever added to", "info", "INFERRED", 0,
       "a StorageUtil / JContainers key is added to and never removed or cleared (save bloat)",
       "storage calls per script"),
    _r("CH-PAP-009", "Property the engine logged as uninitialized", "major", "MEASURED", 0,
       "needs --papyrus-log: the log names `Property X on script Y ... cannot be initialized`. Major for a "
       "broken reference or type mismatch, info for a stale binding",
       "the log, joined to the scripts in the package"),
    _r("CH-PAP-010", "Plugin the engine logged as not loaded", "major", "MEASURED", 0,
       "needs --papyrus-log: the log has `File \"X.esp\" does not exist or is not currently loaded` and a "
       "script in the package asks for that plugin unguarded. Info when every call is guarded",
       "the log, joined to the GetFormFromFile calls in the package"),

    # ---------------------------------------------------------------- secrets
    _r("CH-SEC-001", "Credential in a package file", "blocker", "MEASURED", 0,
       "a file holds a token in a vendor format (GitHub, AWS, Google, Slack, OpenAI/Anthropic, Stripe, Discord, "
       "a JWT, a private-key block), or a text file assigns a long high-entropy value to a name containing "
       "api_key, secret, token, password, bearer or nexus_key. Never pre-existing and never printed in full: a "
       "published key is leaked and must be rotated",
       "every file under 16 MB except images, meshes, audio and archives; binaries by their ASCII strings"),
    _r("CH-SEC-002", "File that holds credentials by its name", "blocker", "MEASURED", 0,
       "a file is named .env, *.pem, *.key, *.pfx, id_rsa, credentials.json, secrets.*, .npmrc, .netrc, "
       "*apikey* or nexus*key*. allow_secrets lists the exceptions",
       "entry names"),
    _r("CH-SEC-003", "Personal Windows path inside a file", "minor", "MEASURED", 0,
       "a file contains X:\\Users\\<name> where <name> is not a placeholder (user, you, public, ...). A DLL's "
       "PDB path and a log excerpt are the usual carriers",
       "the same files as CH-SEC-001"),

    # ---------------------------------------------------------------- meshes
    _r("CH-NIF-001", "VR-breaking skeleton node name in a mesh", "major", "READ", 0,
       "a .nif contains the ASCII name PreWEAPON or PreSHIELD; on VR the skeleton validator "
       "fails on these nodes. Severity is major when --target vr, info otherwise",
       "a byte search over every .nif"),
    _r("CH-NIF-002", "File does not start with a NIF header", "major", "MEASURED", 0,
       "a .nif does not begin with 'NetImmerse File Format' or 'Gamebryo File Format'",
       "the first bytes of every .nif"),
    _r("CH-NIF-003", "Mesh is not in Skyrim SE format", "minor", "MEASURED", 0,
       "a NIF of version 20.2.0.7 has a user version other than 12 or a BS version other than 100. "
       "BS 83 (Skyrim LE / Oldrim) is minor: SE loads many of them but mesh tools convert them. "
       "Another game's format (Fallout 3/NV 34, Fallout 4 130, others) is major. One finding per "
       "format, listing every file",
       "the binary NIF header of every .nif"),

    # ---------------------------------------------------------------- claims
    _r("CH-CLM-001", "Version claim differs from the expected version", "major", "MEASURED", 0,
       "fomod/Info.xml carries a <Version> and --expect-version names a different one. Never "
       "pre-existing: the expected version is a run argument, so a release bump that skips the "
       "file is a new finding even when the file is byte-identical",
       "the Version element against the CLI argument"),
    _r("CH-CLM-002", "Expected version but the package claims none", "minor", "READ", 0,
       "--expect-version is given and no fomod <Version> element exists to compare it with",
       "the Version element against the CLI argument"),

    # ---------------------------------------------------------------- baseline
    _r("CH-BL-002", "Record in the baseline is missing from this plugin", "major", "MEASURED", 0,
       "a baseline manifest fingerprints this plugin and a record it listed is absent now. Not "
       "reported when the record reappears with the same low 24 FormID bits and type: that is a "
       "master addition renumbering the plugin, not a deletion (an edited one is a change). The "
       "pairing is per record, so a release that renumbers and also deletes reports only the "
       "deletion",
       "the manifest's per-record fingerprints against the package's plugin records"),
    _r("CH-BL-001", "File in the baseline is missing from this package", "major", "MEASURED", 0,
       "a --baseline manifest lists a file this package does not contain, so players who "
       "installed the previous release keep a file the new one dropped",
       "baseline manifest paths against the package's entries"),
    _r("CH-BL-003", "Master list changed since the baseline", "major", "MEASURED", 0,
       "a plugin in both versions lost a master or has one before an existing one (major: every "
       "FormID index moves, saves break), or gained one at the end (minor: a new requirement)",
       "the manifest's master list against the package's plugin"),
    _r("CH-BL-004", "ESM or light flag changed since the baseline", "major", "MEASURED", 0,
       "a plugin in both versions toggled its ESM or ESL flag, which moves its load order slot and "
       "changes how its FormIDs are stored. A Note when the baseline stores no flags (written "
       "before CodeHair 0.8.0)",
       "the manifest's flag bits against the package's plugin"),
)}


def by_tier(tier=0):
    return [r for r in RULES.values() if r.tier == tier]


def render_markdown() -> str:
    """docs/RULES.md, generated so the prose cannot drift from the code."""
    lines = [
        "# CodeHair rules",
        "",
        "Generated from `codehair/rules.py` by `python -m codehair rules --markdown`. Do not edit by hand:",
        "`tests/test_tier0.py` fails when this file and the catalogue disagree.",
        "",
        "Severity is what a finding costs: **blocker** stops a release, **major** needs an answer,",
        "**minor** is worth fixing, **info** is for the record. Evidence is how it was established:",
        "**MEASURED** (bytes read), **READ** (a file's stated contents), **INFERRED**, **ASSUMED**.",
        "",
        "| Rule | Severity | Evidence | Tier | Finding | Goes red when |",
        "|---|---|---|---|---|---|",
    ]
    for rule in sorted(RULES.values(), key=lambda r: r.id):
        lines.append("| `{}` | {} | {} | {} | {} | {} |".format(
            rule.id, rule.severity, rule.evidence, rule.tier, rule.title, rule.fails_when))
    return "\n".join(lines) + "\n"
