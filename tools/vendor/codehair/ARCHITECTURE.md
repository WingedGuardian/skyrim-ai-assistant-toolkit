# Architecture

```
                    package (folder | zip)
                             |
                    inventory.Package          entries(path,size,sha256) + reads; never extracts
                             |
        config + baseline ---+--- options (expect_version, target)
                             |
                       checks.Context          one object, cached reads per run
                             |
              run_all()  ->  Findings + Notes + rules_run
                             |
                     model.Run
                    /    |     \
          report.text  report.markdown  report.as_json   --> surface (Tier 2), service (Tier 3)
                    \
                 bench/ (fixtures, mutation gate, accuracy)
```

## Contracts

**`Finding(rule, severity, title, detail, file, evidence, scope, files, records, line)`** —
something a check proved. `severity` ∈ blocker/major/minor/info; `evidence` ∈
MEASURED/READ/INFERRED/ASSUMED; `scope` ∈ in-diff/pre-existing. `files` carries every member of an
aggregated finding (a junk group) and `records` every record of an aggregated plugin finding, so
scope sees the member that changed instead of judging the group by its first. A finding without a
rule id is a bug: every one is traceable to `rules.py`.

**`Note(rule, why)`** — a check that could not run. Never counted as a finding, always printed.
`--strict` turns any note into exit 3. This is the mechanism that keeps a partial review from
looking like a clean one.

**`Run`** — findings, notes, rules_run, package summary, baseline, diff. The reporters are pure
functions of it; adding a surface never touches a check.

**`codehair.report/2`** (JSON) and **`codehair.manifest/2`** (baseline) are versioned.
`manifest/2` fingerprints every plugin record as a flat `FormID:TYPE:hash` string (~30 bytes per
record; `bench/measure_manifest.py` measures it), which is what lets a diff name a changed record
without the previous release's bytes; a `/1` manifest is refused, not silently loaded without them. A schema
change is a breaking change for every surface and is named in `CHANGELOG.md`.

`/2` is the diff-scope split: `result.scope` is `package` or `diff`, `findings` holds only the
findings this change is responsible for, `result.counts` describes exactly that list, and
everything on an unchanged file is under `pre_existing.findings`. A `/1` consumer that summed
`findings` still gets a correct answer *for a scoped run* only if it reads `pre_existing` too --
which is why this is a major bump and not a new field.

## Checks that need files on disk

`checks/papyrus.py` is the one place that writes anything: `workdir(ctx)` returns the package folder in place, or a
scratch folder holding only the plugins, scripts and archives of a zip (every entry passes the CH-PKG-001 path test,
the folder is removed at exit). The finder runs as a **subprocess** (`vendor/mod_issue_finder.py`) so its globals,
printing and exits never reach this process; its `findings.json` is mapped to `Finding`s. A decompiler failure,
a missing Champollion, a timeout or a gap the finder names becomes a Note, never a clean pass.

## Where a check may look

A check reads the package through `Context.entries()` (which applies `ignore`) and
`Context.cache(key, build)` for anything expensive (parsed plugins, parsed XML, script index).
A check that needs the game install is out of scope at every tier: CodeHair answers questions
about files, not about a running game.

## Extension points, by tier

| Tier | Adds | Touches |
|---|---|---|
| 1 | `scope.py` (shipped): file- and record-level baseline scope; next `diff.py`: subrecord level | `report` gains a pre-existing section, `result.scope` and a records line; `CH-SCR-004` still a Note |
| 1 | `spriggit.py` (shipped): line pointers, `verify --lines`; next: baseline serialization so the subrecord that *changed* can be named | `Finding.line`, `report` prints `file:line` |
| 1 | `checks/papyrus.py` (shipped in 0.4.0): Champollion wrapper, `.pex` vs `.psc` by declarations (`CH-SCR-004`), and the vendored Papyrus finder as `CH-PAP-001..010`. Next: a decompiled-text diff against the baseline | a Note only when Champollion is missing |
| 1 | `bsa.py`: read BSA/BA2 to answer loose-vs-archived | new rule `CH-PKG-010` |
| 2 | `surface/`: Action, comment renderer, fingerprints | `report.render_markdown` gains fingerprints |
| 3 | `service/`: queue + storage + auth | nothing in `codehair/` except a job entry point |
| 4 | `bench/`: labels, precision/recall, regression | `bench/run_bench.py`, CI |

## Design rules that are not negotiable

1. **A crash is a Note, not a pass.** `run_all` catches per-rule exceptions and refuses to call
   the run clean under `--strict`.
2. **No same-tool verification.** The plugin parser is independent of xEdit/Spriggit on purpose;
   a second opinion from the tool that wrote the file proves nothing.
3. **Never extract an archive to inspect it.** Unsafe-path checking would otherwise be the
   vulnerability it reports.
4. **Every rule must be mutatable.** `bench/mutation.py` fails the gate for a rule with no case.
5. **No accuracy number without a denominator.** `bench/run_bench.py` prints TP/FP/FN and refuses
   to invent a percentage for an unlabelled rule.
