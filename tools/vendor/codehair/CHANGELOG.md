# Changelog

## 0.10.1 — no personal path in the docs

`SKILL.md` examples use `C:/Users/<you>/` instead of a real user folder. No code change.

## 0.10.0 — the FOMOD installer schema (Vortex and MO2)

Two rules for the one file every mod manager reads before it installs anything, `fomod/ModuleConfig.xml`. Found by a
real failure: Missives 2026 0.5.7 installed in Mod Organizer 2 and died in Vortex with
`Sch_InvalidElementContentExpecting (Line 15/21/27/83)`, because Vortex validates the file against the ModConfig 5.0
schema and MO2 does not. `CH-PKG-008` (well-formed XML) passed it.

- **`CH-PKG-017`** (blocker): the element tree breaks the ModConfig 5.0 content models: `<conditionFlags>` before
  `<description>`, a `<plugin>` with neither `<files>` nor `<conditionFlags>`, a missing required attribute
  (`name`, `source`, `flag`...), a value outside an enumeration (`type`, `state`, `operator`, `order`), an element where
  none is allowed. The models are a stdlib transcription of the published `ModConfig5.0.xsd` (no lxml dependency) and
  were checked against lxml + the real schema on 36 real FOMODs: 36 of 36 agree, and the two bugs that run found
  (an empty `<files/>` is legal; `<conditionalFileInstalls>`) are fixed and tested. Findings name the path
  (`installSteps/installStep 'X'/.../plugin 'Y'`), since ElementTree keeps no line numbers.
- **`CH-PKG-018`** (major): a `<flagDependency>` on a flag/value pair that no `<conditionFlags>` sets, so the option or
  file pattern behind it can never appear in any manager.
- The test fixture's `ModuleConfig.xml` is now schema-valid (it lacked `moduleName` and `typeDescriptor`).
- 55 rules, mutation gate 55/55; 110 tests.

## 0.9.0 — one tool: the standalone mod-issue-finder moves in

CodeHair is now the only tool. The standalone `mod-issue-finder` is retired (its repo is archived); everything it did
is here.

- **New command `codehair papyrus`**: the Papyrus review on its own, with all of the engine's options: a mod (`--mod`,
  by name with `--mods-dir`), a plugin (`--plugin`), every enabled mod in an MO2 profile (`--profile`, `--limit N`,
  highest priority first), a real Papyrus log (`--log`), accepted findings (`--suppress`, `--write-suppress`,
  `--reason`), a diff against an earlier run (`--baseline`, `--only-new`), `--only` checks and `--self-test` (the
  13-check calibration, including Last Seed's `ArnleifChest`). Reports go to `./codehair-papyrus-reports/<stamp>/`.
  `--champollion PATH` is found like everywhere else in CodeHair.
- **`verify --suppress FILE`** (and `papyrus_suppress` in `codehair.json`): the same suppression file, applied to
  `CH-PAP-001..010`. **`verify --only PREFIXES`**: run a subset of rules (`--only CH-PAP,CH-PLG-006`); a baseline still
  compares bytes with it.
- **Docs moved in**: `docs/PAPYRUS-REVIEW.md` (the standalone's README), `docs/PAPYRUS-LESSONS.md` (how to triage each
  finding) and `docs/PAPYRUS-FIELD-NOTES.md` (what it found on real mods), with the commands rewritten. `SKILL.md` is
  now in the repo too.
- The vendored engine is unchanged (1.1.2, byte-identical to the standalone's last release).
- 53 rules, mutation gate 53/53; 108 tests.

## 0.8.0 — the standard QA checks

Eleven rules, the checks xEdit, the mod managers and the release review do by hand, now run in one pass.

- **`CH-PLG-009`** (minor): Next Object ID at or below the highest own id, any plugin: the next record added in the
  Creation Kit or xEdit would reuse an id. **`CH-PLG-010`** (major): an ESM-flagged plugin whose master in the package
  is not an ESM (the ESM loads first, so the master is missing). **`CH-PLG-011`** (minor): deleted placed references
  (flag 0x20), aggregated per plugin. **`CH-PLG-012`** (major): a localized plugin with no Strings tables (a Note when
  the package holds an archive that was not opened).
- **`CH-PKG-013`** (major): a BSA that is not version 105 (104 is Oldrim, 103 Oblivion), has no BSA magic, or is over
  2 GiB. **`CH-PKG-014`** (minor): a BSA named after no plugin in the package, so the game does not load it by itself.
  **`CH-PKG-015`**: a path Windows cannot create (major) or longer than 200 characters (minor). **`CH-PKG-016`**: an
  encrypted zip entry (major) or one in a compression Windows Explorer lacks (minor).
- **`CH-NIF-003`**: a mesh not in Skyrim SE format (NIF user version 12 / BS version 100). Oldrim (BS 83) is minor,
  because SE loads many of them; another game's format is major. One finding per format, listing every file: the first
  version reported 130 separate findings on one road mod and called them major, found by running it on a real mod.
- **`CH-BL-003`**: against a baseline, a master removed or put before an existing one moves every FormID index and
  breaks saves (major); a master added at the end is a new requirement (minor). **`CH-BL-004`**: the ESM or light flag
  toggled since the baseline (major). The manifest now stores each plugin's flags; a baseline written before 0.8.0
  gives a Note instead.
- The inventory reads a BSA's header without reading the archive, and keeps going past a zip entry Python cannot
  read (encrypted, Deflate64) instead of failing the whole run.
- 53 rules, all covered by the mutation gate; 102 tests. Run on the Northern Vanaheimr Roads folder of the wild list:
  `Landscape Fixes.esp` is a light plugin with valid ids 800-822 but Next Object ID 14DCF (CH-PLG-007, set it to 823),
  and 130 Oldrim meshes (CH-NIF-003, minor); the main plugin (11,000 own records) is correctly not an ESL candidate.

## 0.7.0 — plugin headers and light plugins

- **New rule `CH-PLG-006`** (major): a plugin whose header version is below 1.7. A Skyrim SE plugin carries 1.7; 0.94
  is Oldrim and 0.85 is what a tool writes when it never set one (ITB Wildlife shipped 0.85 for three releases after
  a Spriggit round trip). Also reports a header with no HEDR.
- **New rule `CH-PLG-007`** (minor): a light plugin whose header Next Object ID is above `0xFFF`. The game loads it,
  but the next record added in the Creation Kit or xEdit gets an id a light plugin cannot hold, which is where xEdit
  and TexGen stop ("invalid ObjectID ... for a light module"). The finding gives the Next Object ID to set.
- **New rule `CH-PLG-008`** (info): a plugin that is not light but would fit: no records of its own (flag only), all
  own ids already in 800-FFF (flag only), or at most 2048 own records (compact, then flag). It names what to check
  before renumbering (dependents, also in the package, saves, SkyPatcher/SPID/KID lines, hard-coded ids). Not run for
  `--target vr`.
- **A file named `.esl` is light** for `CH-PLG-003/005/007` even without the ESL flag, as the game treats it.
- The clean fixture's plugins are now light (a clean package must stay at zero findings, and a non-light plugin is
  now a candidate). Tests cover all three rules; run on the real ITB 0.85 plugin and the real NVR Bruma ESL with two
  own ids above 0xFFF, CH-PLG-006 and CH-PLG-003 + CH-PLG-007 go red and the fixed file is clean.
- 42 rules, all covered by the mutation gate; 88 tests.

## 0.6.0 — secrets and personal data

- **New rules `CH-SEC-001..003`**: a credential in a file (vendor token formats anywhere, including binary strings; a
  high-entropy value assigned to an api_key/secret/token/password name in text), a file that holds credentials by its
  name, and a personal Windows path. The two credential rules are blockers, are never filed as pre-existing under a
  baseline, and never print the secret (first four characters and length only).
- **New command `codehair scan <folder|zip>`** runs only the CH-SEC family, with no baseline or plugin work, for an
  app's source tree or a mod folder before it is committed or shipped.
- Config key `allow_secrets` (path globs); `Context` option `only` (rule id prefixes) limits a run.
- 39 rules, all covered by the mutation gate; 76 tests. Fixtures assemble their fake keys at run time.

## 0.5.0 — the default gate is major

- **Breaking: `--fail-on` now defaults to `major`** (was `blocker`). A provable defect (DEFINITE Papyrus finding,
  version claim that does not match, a file the baseline had that the package dropped, ...) now stops a release without
  a flag. A release that must pass with majors open says so: `--fail-on blocker`.
- Vendored `mod-issue-finder` 1.1.2: an availability probe (`isFooLoaded = Game.GetFormFromFile(...)`,
  `If Game.GetFormFromFile(...)`) counts as its own guard, so "is X installed" blocks stop being reported as unguarded
  soft dependencies.

## 0.4.0 — the Papyrus review joins the gate

- **Ten new rules, `CH-PAP-001..010`**, run by the vendored `mod-issue-finder` (1.1.1): unbound properties (and the
  ones used with no None check), a plugin binding a property the script lacks, soft `GetFormFromFile`, wait loops,
  timers, storage growth, and two rules that read what the engine itself logged (`--papyrus-log`). DEFINITE maps to
  major, LIKELY to minor, REVIEW to info; findings are grouped per script and message.
- **`CH-SCR-004` is real**: each `.pex` is decompiled with Champollion and its properties, functions and events are
  compared with the `.psc` beside it. Event and Function are one kind (Champollion prints handlers as functions) and
  the compiler-made `OnBeginState`/`OnEndState` are ignored. No Champollion is a Note, never a pass.
- **Fixed: FOMOD sources were resolved against `fomod/` instead of the package root**, so a root-level `README.txt` or
  `LICENSE.txt` was reported as a missing source (a false BLOCKER on real releases). The test fixture had been built to
  match the bug; both are corrected and a regression test pins it.
- New options: `--papyrus-log`, `--champollion`, `--load-order-dir`, `--no-papyrus`; config keys `champollion`,
  `papyrus_log`, `load_order_dir`, `papyrus`.
- Zips are extracted for this family only for plugins, scripts and archives, entry by entry, to a scratch folder.
- 36 rules, all covered by the mutation gate; 64 tests.

## 0.3.0 — record-level scope

**Breaking: `codehair.manifest/1` → `codehair.manifest/2`.** The manifest now carries a body
fingerprint per plugin record, so a diff can name the record that changed without keeping the
previous release's bytes. A `/1` manifest is refused with a message saying to regenerate it, rather
than loaded as a baseline with record data silently missing.

A finding that names records (currently `CH-PLG-003` and `CH-PLG-005`) is judged by *those records*
when its plugin's bytes changed: edit one weapon in a 2,000-record plugin and that weapon's finding
gates while the other 1,999 stay pre-existing. Findings that are about the plugin as a whole — the
master list, the header — stay file-scoped, because there is no record to attribute them to.

- `Finding` gains `record` and `records`; aggregated plugin findings carry every record, for the
  same reason junk groups carry every file.
- `diff` gains `records` (changed/new/removed keys per plugin) and `record_baseline` (plugins the
  manifest can compare). A record-attributed finding on a plugin with no fingerprints stays in
  scope: "nothing to compare" must not read as "nothing changed".
- One parse per run: the file-level check and the scope share a cached diff.
- `codehair.report/2` is unchanged in shape; the new fields are additive.
- New rule **CH-BL-002** (major): a record in the baseline is missing from the plugin. This is the
  finding the diff already knew about and no rule reported. A master addition renumbers a plugin's
  own records without changing their bodies; those are paired per record by (low 24 FormID bits,
  type) and reported as `renumbered`, so a release that adds a master *and* content reports only the
  content, one that adds a master *and* deletes a record reports exactly that record, and one that
  edits a record while adding a master reports a change rather than a deletion.
- Cut on review: `is_light` in the manifest (nothing read it) and `Finding.record` (every plugin
  rule aggregates, so only `records` was ever set).
- The manifest now carries each plugin's master list, and the renumber pairing requires a real
  master-count change plus the index movement that change implies. Without that, a deleted
  override and an unrelated record added at the same low 24-bit id were paired and the deletion
  vanished.
- **`verify --lines`** (new, needs Spriggit on PATH): serializes a plugin with `spriggit` and
  attaches the YAML line of the finding's record. Spriggit 0.41.0 writes one YAML per record and
  one top-level key per subrecord, so the line is a real pointer; reporting is `file:line`. The
  subrecord *diff* (which field changed) is the next step and needs a baseline serialization.
- `manifest --no-records` for a smaller baseline; `CH-BL-002` then reports a note instead of
  running, so the degradation is visible rather than silent.
- Manifest cost, measured with `bench/measure_manifest.py` on the largest installed plugins: ~30
  bytes per record as flat `key:hash` with a 48-bit hash (against ~40 as a JSON object with 64-bit),
  and parse time is unchanged by the fingerprints (the parser already hashes each body). A 180,000
  record master costs 5.4 MiB; `manifest` now prints the file/plugin/record/KiB it wrote.

## 0.2.0 — diff scoping, and a report schema that says so

**Breaking: `codehair.report/1` → `codehair.report/2`.**

With `--baseline`, findings on files this release did not change are now PRE-EXISTING: reported,
listed separately, and not gating. That changes what `findings` means — it is no longer "everything
the run found" — so the schema number moves rather than quietly changing the meaning of a field.

- `result.scope` is `package` (no baseline, whole package examined) or `diff` (baseline-scoped).
- `result.counts` describes `findings` exactly; it excludes pre-existing findings, which live under
  `pre_existing.findings` with `pre_existing.count` alongside.
- A consumer that summed `findings` under `/1` still gets a right answer, but only for an unscoped
  run; under a baseline it must read `pre_existing` to see the whole picture.

Scoping details:

- any changed member of an aggregated finding puts the whole group in scope;
- a path the package no longer contains stays in scope, so `CH-BL-001` is never silenced;
- `CH-CLM-001` is never pre-existing: its evidence is `--expect-version`, a run argument, so a
  version bump that skips `Info.xml` is new even when the file is byte-identical;
- `--json -` and `--markdown -` write to stdout instead of creating a file named `-`.

Fixed:

- `CH-CLM-001` read any `Info.xml` in the tree; a build-tree copy at 0.1 was reported as a mismatch
  against 1.0.0. All four FOMOD checks now ask one policy module (`codehair/checks/fomod.py`).
- `--fail-on none` printed `RESULT: PASS - 1 blocker`; it now prints `NOT GATED`.
- a case-only rename on NTFS (`Readme.txt` → `readme.txt`) read as a removal; the diff pairs the
  leftovers on lowercase when the spelling is unambiguous.
- `README` said 23 rules and `docs/ACCURACY.md` said 23/23; both say 25.

## 0.1.0 — Tier 0

25 deterministic file-fact rules, the `verify`/`manifest`/`rules`/`explain` CLI, terminal/Markdown/
JSON reports, baseline manifests, the mutation gate, and `bench/sweep.py` for a whole modlist.
