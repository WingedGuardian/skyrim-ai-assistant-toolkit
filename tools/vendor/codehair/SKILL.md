---
name: codehair
description: Read-only release gate for a Skyrim mod package (folder or zip) about to be published. 53 rules in one run - secrets (API keys, tokens, private keys, credential files, personal paths) - packaging (unsafe paths, FOMOD sources/destinations, junk, private plugins), plugins (undeclared masters, ESL ranges), scripts (a .pex that does not match its .psc), meshes, version claims, a baseline diff against the last published release, plus the Papyrus/plugin-binding review (mod-issue-finder, vendored) - unbound properties used with no None check, wait loops, soft GetFormFromFile, and what the Papyrus log says the engine itself reported. Use before publishing any mod version, after building a release zip, and when auditing a package you did not write.
---

# CodeHair: the release gate

Point it at the folder or zip you are about to publish. It reports what is **provably** wrong, with a rule id, a
severity (blocker / major / minor / info) and an evidence word (MEASURED / READ / INFERRED / ASSUMED). It never fixes
anything and never claims what happens in game. Full manual: `README.md`; every rule and what makes it fail:
`docs/RULES.md`; contracts: `ARCHITECTURE.md`. Stdlib Python 3.10+, nothing to install.

## Run it (this machine)

```bash
export CHAMPOLLION="C:/Skyrim-Claude Code Modder's Toolkit/tools/Champollion/Champollion.exe"
bash ".claude/skills/codehair/codehair.sh" verify "E:/WorkSpace/Claude outputs/<Mod>-release/<Mod> 1.2.1.zip" \
     --baseline "<previous release record>/SHIPPED-MANIFEST.json" --expect-version 1.2.1 \
     --papyrus-log "C:/Users/<you>/Documents/My Games/Skyrim Special Edition/Logs/Script/Papyrus.0.log" \
     --load-order-dir "C:/Modlists/Tabula/profiles/tabula rasa!" --config codehair.json \
     --json report.json --markdown report.md
```

- Write the report to a scratch or diag folder, never into the game, a mod folder or `mods/`.
- `--baseline` is the previous release's manifest: made with `python -m codehair manifest <folder-or-zip> -o SHIPPED-MANIFEST.json --version X`
  on the **published bytes**. With it, only what this release changed gates; the rest is PRE-EXISTING (still listed).
  Without it the whole package is in scope and the report says so. Store the manifest in the release record
  (`mod-release-review` Phase 6).
- A mod's own requirements go in `codehair.json` (`declared_masters`, e.g. `["Campfire.esm"]`) or the rule
  `CH-PLG-002` reports them as undeclared. `private_plugins` lists plugins that must never ship.
- The default gate is `--fail-on major`: a DEFINITE Papyrus finding (or any provable major) stops a release; `--fail-on blocker` loosens it. `--strict` turns any
  "could not check" into exit 3. `--no-papyrus` skips the slow family. `--target vr` for a VR package.
- Exit codes: `0` clean at the gate, `1` a finding at or above `--fail-on`, `2` unusable input or config, `3` strict and something could not run. **3 and a Note are not a pass.**

## The Papyrus review on its own: `codehair papyrus`

The engine behind `CH-PAP-001..010`, with all of its options: a mod, a plugin, or every enabled mod in an MO2 profile.

```bash
codehair papyrus --mod "C:/Modlists/Tabula/mods/Last Seed"                       # a folder
codehair papyrus --mods-dir "C:/Modlists/Tabula/mods" --mod "Last Seed"          # a mod by name
codehair papyrus --profile-dir "C:/Modlists/Tabula/profiles/tabula rasa!" --profile --limit 40 \
                 --log "C:/Users/<you>/Documents/My Games/Skyrim Special Edition/Logs/Script/Papyrus.0.log"
codehair papyrus --mod X --write-suppress accepted.json --reason "tested in game"   # accept what you vouch for
codehair papyrus --mod X --suppress accepted.json --baseline last/findings.json --only-new   # only what is new
codehair papyrus --self-test --mods-dir "C:/Modlists/Tabula/mods"                  # the calibration (13 checks)
```

Reports go to `./codehair-papyrus-reports/<stamp>/` (`report.md`, `findings.json`). `codehair papyrus --help` lists every
option. `verify` takes `--suppress FILE` (the same file) and `--only CH-PAP,CH-PLG-006` to run a subset of rules.
Read `docs/PAPYRUS-LESSONS.md` before triaging a finding.

## Secrets: run `scan` before every commit, push or release (standing process, KNOWLEDGEBASE.local.md)

```bash
bash ".claude/skills/codehair/codehair.sh" scan "E:/WorkSpace/<project>" --json "<scratch>/scan.json"
```

`CH-SEC-001` (a credential in a file) and `CH-SEC-002` (a credential file such as `.env`, `*.pem`, `*apikey*`) are
blockers and are never filed as pre-existing; `CH-SEC-003` (a `C:/Users/<name>` path, often a DLL's PDB path) is minor.
`verify` runs the same rules. The report never contains the secret: file, line, kind, first four characters. Never
paste one into chat or a commit either. A hit means: remove it, **rotate the key**, and search history
(`git log -p -S<first chars>`; `scan` skips `.git` and says so). `allow_secrets` in `codehair.json` is for a reviewed
exception only.

## Reading the report

1. The header: files, plugins, compiled scripts, and "N rules ran, M could not check". Read the **NOT CHECKED** block
   every time: Champollion missing, no Papyrus log (`CH-PAP-009/010`), no script property compared (`CH-PAP-001`).
2. BLOCKER first, then MAJOR. For the Papyrus family (`CH-PAP-*`) the grades are DEFINITE=major, LIKELY=minor,
   REVIEW=info; open the named file and line. How to triage each one is in `docs/PAPYRUS-LESSONS.md` (in this skill folder).
3. Verify before calling it a bug, then fix at the source and re-run. A finding on a file that did not change since the
   baseline is PRE-EXISTING: tell the author, do not hold the release for it (`mod-release-review` Phase 2).

## Known results on this machine (2026-12-04)

- Campfire 2026 1.2.1 and Last Seed 2026 1.4.4 zips: PASS (Last Seed needs `declared_masters: ["Campfire.esm"]`).
- Wild Instincts folder (0.5.0): FAIL at the default gate, 50 major (17 unbound-property uses, 22 soft `GetFormFromFile`, 7+3 engine-log, 1 stale source). `CH-SCR-004` caught `WI_HB_MCM.pex` whose shipped `.psc` lacks `OnInit`/`OnGameReload`
  (stale source in the staged mod); `CH-PAP-009/010` repeat the engine's log errors.
- A false BLOCKER on root-level FOMOD files (`README.txt`) was fixed in 0.4.0: FOMOD source paths are relative to the
  package root, not `fomod/`.

## How it relates to the other tools

- **The Papyrus review lives only here.** The standalone `mod-issue-finder` is retired (its repo is archived):
  `codehair verify` runs it on one package as `CH-PAP-001..010`, and `codehair papyrus` runs it on its own, see
  below. The engine is `codehair/vendor/mod_issue_finder.py`; the field log is `docs/PAPYRUS-FIELD-NOTES.md`.
- `mod-release-review` is the process; CodeHair is its mechanical half (Phase 0 baseline, Phase 3 rows for
  packaging, masters, scripts, claims). The author's in-game testing and the judgement calls stay with the process.

## Keep it honest (run after any change to the tool)

```bash
cd ".claude/skills/codehair" && python -B -m unittest discover -s tests      # 110 tests
python -B -m bench.mutation                                                   # every rule must go red for its own mutation: 55 of 55
```

A new rule needs a mutation case and a test; a rule nobody has seen go red is decoration. Never write into a package
being verified. Edit `CHANGELOG.md` and bump `codehair/__init__.py` for every change; do not fold a change into a
version that was already released. Record what you learn in `docs/PAPYRUS-FIELD-NOTES.md`
(Papyrus findings) or `KNOWLEDGEBASE.local.md` (everything else).
