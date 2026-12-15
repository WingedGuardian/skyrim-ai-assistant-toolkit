# Roadmap: Tier 0 to Tier 4

The tiers are delivery slices, not rewrites. Tier 0's engine, rule catalogue and report schema stay
the contract every later tier consumes; nothing above Tier 1 may change a rule's meaning.

| Tier | Deliverable | Built? | Exit criteria | Effort |
|---|---|---|---|---|
| **0** | `verify` CLI over a folder/zip, 25 rules, baseline manifest, terminal + JSON + Markdown, mutation gate, tests | **yes** | clean fixture green, every rule proven to fail, tests pass | done |
| **1** | Diff scoping: baseline as the scope, per-format diffs (Spriggit YAML for plugins, Champollion for `.pex`), changed-only findings, answer ledger | no | a release reviewed twice finds the same set; unchanged files produce no findings; `.pex` genuinely compared with `.psc` | 2–3 weeks |
| **2** | PR surface: composite Action / GitHub App, inline comments, dedupe and re-review on push, resolve lifecycle | scaffold | the same findings appear once per commit, never duplicated on a push; a resolved finding does not return unless the line changed | 1–2 weeks |
| **3** | Hosted service: queue, artifact storage (packages are large), auth, per-repo config, cost caps | design only | two repos verified concurrently with isolated storage; a failed job is retried idempotently | 4–8 weeks |
| **4** | Accuracy as a number: labelled corpus, per-rule precision/recall with denominators, CI mutation gate, regression on rules | engine yes, corpus empty | 30–50 labelled releases; precision/recall printed per rule; a weakened rule fails CI | 1–2 weeks + continuous |

## Tier 0 — done, and what "done" means here

- 25 rules; **25 of 25 go red for their own mutation** (`python -m bench.mutation`). A rule that
  cannot be made to fail is decoration, and the gate says so by name.
- The clean fixture produces zero findings; the one thing Tier 0 cannot do (compare `.pex` with
  `.psc`) is reported as *could not check*, never as a pass.
- Tests: `python -m unittest discover -s tests -v`.

## Tier 1 — diff scoping (the accuracy tier)

The single highest-value piece and the one that decides whether this is usable.

1. **Baseline is the scope.** `SHIPPED-MANIFEST.json` from the last published release. No
   baseline → the whole package is in scope, and the report must say so loudly. *Done at file
   level* (`codehair/scope.py`): unchanged files become PRE-EXISTING and do not gate.
2. **Per-format diff.** Plugins: *record level done* — the manifest stores a body hash per
   `FormID:TYPE`, so a changed record is named without the previous bytes. *Line pointers done:*
   `verify --lines` serializes a plugin with Spriggit and resolves a finding's record to its YAML
   file and line (one file per record, one top-level key per subrecord; measured on Spriggit
   0.41.0). *Next:* the subrecord **diff** — which field inside the record changed — which needs
   the previous release serialized too, so the manifest has to carry a per-subrecord digest.
   Compiled scripts: Champollion both sides, compare decompiled text. Text files: plain diff.
   Binaries with no text form (NIF, DLL): hash-only, reviewed through their tool.
3. **Changed-only findings.** A finding must name the changed line/record/subrecord it is about.
   Everything else is PRE-EXISTING, listed separately, and does not block. *File and record level
   done; the subrecord/line half needs the per-format diff in 2.*
4. **Answer ledger.** Every finding gets one recorded answer (leave / fix / test / investigate) and
   a left finding does not return until that code changes again.

Exit criteria: reviewing the same release twice yields the same finding set; a one-line change
produces findings only on that line's blast radius.

## Tier 2 — the PR surface

Diff-scoped output is what makes inline comments possible at all. Requirements:

- one comment per (rule, file, line) with a stable fingerprint, so a push updates instead of
  duplicating;
- the summary comment carries the denominators (rules run, could not check, counts);
- SUSPECTED findings never block; DEFINITE ones do;
- a resolved thread stays resolved until the fingerprint changes.

`surface/action.yml` is a scaffold: it runs the CLI and uploads the reports. It has not been run
on a real PR and makes no claim to be a working bot yet.

## Tier 3 — hosted

Only worth building if Tier 1/2 are trusted. Needs a queue (packages take minutes), object
storage for releases, per-repo config and secrets, and a cost ceiling per review. The engine is
already a pure function of (package, config, baseline) → JSON, so the service adds no rule logic.

## Tier 4 — accuracy, measured

See [docs/ACCURACY.md](docs/ACCURACY.md). Summary of the discipline:

- every rule prints precision **and** recall with its denominator;
- a rule with no labels is `UNMEASURED`, never 100%;
- one blended "accuracy" number is not reported;
- a mutation gate plus a labelled regression set run in CI, so a rule that stops biting fails the
  build instead of quietly passing everything.
