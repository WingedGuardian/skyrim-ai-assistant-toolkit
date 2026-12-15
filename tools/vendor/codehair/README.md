# CodeHair

A verification gate for Skyrim mod packages. Point it at the folder or zip you are about to
publish; it says what is *provably* wrong, with a rule id, a severity and an evidence tier. It
never fixes anything and never guesses about game behaviour.

It reads a package and writes a report; it never touches the game install. Since 0.4.0 it also runs the
Papyrus/plugin-binding review (the former standalone `mod-issue-finder`, now only here), so one command covers the
package *and* the scripts inside it. Since 0.9.0, `codehair papyrus` runs that review on its own: a mod, a plugin or
a whole MO2 profile (see [docs/PAPYRUS-REVIEW.md](docs/PAPYRUS-REVIEW.md)).

```
python -m codehair verify TestMod/ --baseline SHIPPED-MANIFEST.json --expect-version 1.2.0
```

```
CodeHair 0.6.0 - verification report
package   : C:/releases/TestMod
            11 files (48.2 KiB), 2 plugin(s), 1 compiled script(s), 1 mesh(es)
baseline  : SHIPPED-MANIFEST.json
changes   : 1 changed, 3 new, 0 removed, 7 unchanged
checks    : 55 rules ran, 2 could not check

BLOCKER (1)
  CH-PLG-002  Master neither vanilla, shipped, nor declared: Requiem.esp  TestMod.esp  [MEASURED]
      options/optional.esp needs it. On a fresh install the plugin fails to load; on the
      author's install it works, which is why in-game testing cannot catch this class.

NOT CHECKED (pass --strict to fail the run on these)
  CH-SCR-004  decompiling .pex to compare with its .psc needs Champollion, which Tier 0 does not wire in (Tier 1)

RESULT: FAIL - 1 blocker  (fail on: blocker, exit 1)
```

## Diff scoping

With `--baseline SHIPPED-MANIFEST.json` the report is split in two: findings this release did not
introduce are listed as **PRE-EXISTING** and do not gate it. Without a baseline the whole package
is in scope, and the report says so.

Scope is applied at two levels. Files that are byte-identical to the baseline are pre-existing
wholesale. Plugins go further: the manifest stores a body fingerprint per record, so editing one
weapon in a 2,000-record plugin gates on that weapon and files the other 1,999 as pre-existing.
Findings that are about the plugin as a whole — its master list, its header — stay file-scoped.
Subrecord and line level is the next step (see `ROADMAP.md`).

## Quickstart

```
cd CodeHair

python -m codehair verify <folder-or-zip>          # report to the terminal
python -m codehair verify <folder> --profile installed --mods-root C:/Modlists/X/mods
python bench/sweep.py C:/Modlists/X/mods --json sweep.json          # a whole modlist, grouped by rule
python -m codehair verify <folder> --json r.json    # machine report (codehair.report/2)
python -m codehair verify <folder> --json -         # ...or straight to stdout
python -m codehair verify <folder> --markdown r.md  # PR-comment form
python -m codehair verify <folder> --lines          # point a record finding at its Spriggit YAML line
python -m codehair manifest <folder> -o SHIPPED-MANIFEST.json --version 1.2.0
python -m codehair manifest <folder> -o SHIPPED-MANIFEST.json --no-records   # smaller; no record scope
python -m codehair rules                            # the catalogue
python -m codehair explain CH-PLG-002               # one rule in full

python -m bench.mutation                            # every rule must be able to go red
python -m unittest discover -s tests -v             # Tier 0 behaviour tests
python bench/run_bench.py bench/labels.jsonl        # accuracy, once releases are labelled
```

`codehair.sh` and `codehair.cmd` are the same thing from any working directory. Stdlib Python
3.10+, no dependencies, nothing to install.

## Exit codes

| Exit | Means |
|---|---|
| 0 | Nothing at or above `--fail-on` (default `major`) |
| 1 | A finding at or above `--fail-on` |
| 2 | Bad usage, an unusable config, or a package this tool cannot read |
| 3 | Nothing failed, but a rule could not run and `--strict` was given |

Exit 3 is not a pass. It is the honest answer when part of the review never happened, and
`--strict` is how a release gate asks for it.

## What Tier 0 checks (55 rules)

Package: unsafe paths, case-only collisions, shipped native source, build artefacts, junk files,
FOMOD sources that resolve to nothing, FOMOD destinations that escape `Data/`, an empty package,
unparseable FOMOD XML, no readme/license, private plugins that must never ship.

Plugins (independent parser, not xEdit): unparseable file, a master that is neither official
(base game, SkyrimVR, Creation Club `cc*`), shipped, nor declared, an ESL record too wide for the
12-bit object id, an ESL record below `0x800` (info — legal, non-standard), a structurally partial
parse, a header version below 1.7 (an SE plugin carries 1.7), a light plugin whose header Next Object
ID is above `0xFFF` (loads fine, breaks the first time it is edited: xEdit stops on the next record
added), and — as info — a plugin that is not light but would fit in the light range, with what to
check before renumbering it. A file named `.esl` is checked as light even without the flag. Also: a
Next Object ID at or below the highest own id (the next record would reuse an id), an ESM whose master
is not an ESM, deleted placed references, a localized plugin with no string tables.

Archives and names: a BSA that is not version 105 or is over 2 GiB, a BSA named after no plugin, a path
Windows cannot create (reserved names, trailing dot or space, illegal characters) or longer than 200
characters, an encrypted zip entry or one in an unusual compression. Meshes: a NIF that is not in Skyrim SE
format (Oldrim is minor, another game major, one finding per format). Against a baseline: a master
removed or reordered (saves break) or added, and the ESM or light flag toggled.

Scripts and meshes: source with no compiled script, compiled script with no source, a `.pex`
that is not Papyrus, a mesh carrying `PreWEAPON`/`PreSHIELD`, a `.nif` with no NIF header.

Claims and baseline: version claim vs `--expect-version`, an expected version with no claim, a
file the baseline had that this package dropped.

The catalogue with severities, evidence and *what makes each rule go red* is
[docs/RULES.md](docs/RULES.md) (generated from `codehair/rules.py`).

## Secrets and personal data (CH-SEC-001..003)

An API key inside a published mod or app cannot be taken back, so this family is part of every `verify` and also has
its own command for a source tree you are about to commit:

```
python -m codehair scan MyApp/            # a folder, a zip, a mod, an app's source; CH-SEC only, no baseline needed
```

- `CH-SEC-001` **blocker**: a token in a vendor format (GitHub, AWS, Google, Slack, OpenAI/Anthropic, Stripe, Discord,
  a JWT, a private-key block) anywhere, including the strings of a DLL or `.pex`; or, in a text file, a long
  high-entropy value assigned to a name like `api_key`, `secret`, `token`, `password`, `bearer`, `nexus_key`.
  Placeholders (`YOUR_KEY_HERE`, `test`, `${VAR}`) and low-entropy values do not count.
- `CH-SEC-002` **blocker**: a file that is a credential store by its name (`.env`, `*.pem`, `id_rsa`, `credentials.json`,
  `*apikey*`, `nexus*key*`, `.npmrc`, `.netrc`).
- `CH-SEC-003` minor: a personal Windows path (`C:/Users/<your account>/...` in either slash style), the usual PDB-path leak in a DLL.

The report never prints a secret: it gives the file, the line, the kind, and the first four characters and the length.
These findings are **never "pre-existing"** under `--baseline`: a key in an unchanged file is still in every download.
If one fires, remove it **and rotate the key**; assume anything that reached a public package or repo is leaked.
`allow_secrets` (path globs) in `codehair.json` lists a deliberate exception. The `.git` folder is not scanned (a note
says so); history needs `git log -p -S<first characters of the key>`.

## Papyrus and plugin bindings (CH-PAP-001..010, CH-SCR-004)

```
python -m codehair verify MyMod.zip --champollion "C:/tools/Champollion/Champollion.exe" \
       --papyrus-log "C:/Users/you/Documents/My Games/Skyrim Special Edition/Logs/Script/Papyrus.0.log" \
       --load-order-dir "C:/Modlists/MyList/profiles/My Profile"
```

The vendored finder reads every plugin's VMAD against the Papyrus source (loose, or inside a BSA, or decompiled from
the `.pex` with Champollion) and reports the quiet bugs: a property the plugin never fills and the code uses with no
None check (`CH-PAP-002`), a wait loop that times out and carries on (`CH-PAP-005`), a `GetFormFromFile` on a plugin
the mod does not ship (`CH-PAP-004`), and, with a Papyrus log, what the *engine itself* reported (`CH-PAP-009/010`).
Its grades map to severities: DEFINITE is **major**, LIKELY **minor**, REVIEW **info**, so the default gate
(`--fail-on major`) stops a release on a provable one and never on a suspicion; `--fail-on blocker` loosens it.
Findings are grouped per script and message, with every line listed.

`CH-SCR-004` decompiles each `.pex` and compares the properties, functions and events it declares with the `.psc`
shipped beside it. The game runs the `.pex`, so a stale source is a defect even when the mod works.

A zip is never extracted whole: only plugins, scripts and archives are written to a scratch folder, each entry
passes the same unsafe-path test as `CH-PKG-001`, and the folder is removed at exit. Without Champollion, a
package that ships only `.pex` is reported as *could not check*, never as clean. `--no-papyrus` skips the family.

The standalone `mod-issue-finder` is retired (github.com/CageTV/mod-issue-finder is archived): profile surveys, the
log-first workflow, suppression files and `--baseline` are `codehair papyrus`, and `verify` takes `--suppress` and
`--only`. The engine in `codehair/vendor/` is run as a subprocess.

## Config: `codehair.json`

Only the facts a rule cannot guess:

```json
{
  "profile": "release",
  "target": "vr",
  "known_masters": ["Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm", "SkyrimVR.esm"],
  "official_master_patterns": ["cc*", "_resourcepack.esl"],
  "declared_masters": ["Requiem.esp"],
  "installed_masters_root": "C:/Modlists/Tabula/mods",
  "private_plugins": ["DevSandbox.esp"],
  "champollion": "C:/tools/Champollion/Champollion.exe",
  "papyrus_log": null,
  "load_order_dir": null,
  "papyrus": true,
  "allow_secrets": [],
  "allowed_source_dirs": ["scripts/source"],
  "ignore": ["textures/*.psd"],
  "fail_on": "major"
}
```

An unknown key is an error, so a typo cannot silently leave a check unconfigured.

`profile: installed` (or `--profile installed`) drops release-hygiene rules — today the readme/
license check, which is meaningless for a modlist folder — and records a *could not check* note
instead, so a clean report never means a rule silently stopped running.

`installed_masters_root` (or `--mods-root`) is for scanning an **installed modlist**: a master
found in another installed package becomes info (*"a player only has it if the page states it"*)
instead of major. Leave it unset for a release gate, where a master nobody ships is a real blocker.

## What this is not

- **Not a verdict on the game.** Author-tested behaviour outranks any file read. Tier 0 findings
  are file facts; nothing here is a claim about what happens in Skyrim.
- **Not complete.** 55 rules is a floor, not a ceiling: read the *Could not check* section every
  run. A clean exit 0 means "none of these 55 rules objected", never "this mod is correct".
- **Not an accuracy claim.** No release has been labelled yet, so precision and recall are
  **unmeasured** — see [docs/ACCURACY.md](docs/ACCURACY.md).

## Layout

```
codehair/            the engine (stdlib only)
  model.py           Finding / Note / Run
  rules.py           the catalogue: id, severity, evidence, what makes it fail
  config.py          codehair.json
  inventory.py       a folder or zip as entries + reads (never extracts)
  esp.py             independent read-only TES5 parser (adapted from the toolkit)
  checks/            packaging, plugins, content, baseline, papyrus (CH-PAP-*, CH-SCR-004), secrets (CH-SEC-*)
  vendor/            mod_issue_finder.py, the Papyrus finder, run as a subprocess
  report.py          terminal / Markdown / JSON
  cli.py             verify, manifest, rules, explain
bench/               Tier 4: fixtures, mutation gate, accuracy benchmark
tests/               Tier 0 behaviour tests (unittest, no dependencies)
docs/                RULES.md (generated), ACCURACY.md
surface/             Tier 2: the PR surface (scaffold, not proven)
service/             Tier 3: the hosted service (design only)
```

Tiers, effort and exit criteria: [ROADMAP.md](ROADMAP.md). Module contracts:
[ARCHITECTURE.md](ARCHITECTURE.md).
