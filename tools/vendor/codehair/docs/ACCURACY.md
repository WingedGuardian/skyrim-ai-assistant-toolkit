# Accuracy: what may be claimed, and only after measuring

**Current status: UNMEASURED.** No release has been labelled yet, so this project has no
precision or recall figure it is entitled to quote. The mutation gate proves each rule *can*
fail; that is not a statement about how often it is right on real packages.

## The measurement

`bench/run_bench.py` takes a JSONL file of labelled releases:

```json
{"release": "0.9.2", "package": "C:/releases/0.9.2",
 "findings": [{"rule": "CH-PLG-002", "file": "TestMod.esp"}]}
```

`findings` is what a reviewer confirmed for that release. For each (rule, file):

| | detected | not detected |
|---|---|---|
| **labelled** | TP | FN (a miss) |
| **not labelled** | FP (noise) | — |

- **Precision** = TP / (TP + FP) — of what it flagged, how much was real.
- **Recall** = TP / (TP + FN) — of what was real, how much it found.

Both are printed per rule with the counts they came from. A rule with no labels is `UNMEASURED`,
which is not 100%.

## What is claimable today

| Claim | Status |
|---|---|
| Every Tier 0 rule fires for a mutation designed to trip it (36/36) | **measured** by `bench/mutation.py` |
| A clean package produces zero findings | **measured** on the synthetic fixture and its tests |
| Precision/recall on real releases | **unmeasured** — no labelled corpus |
| "Finds most real problems" | **not claimable** at any tier without the corpus |

## Targets, and what they are worth

These are design targets, not results:

| Finding class | Target precision | Why the ceiling exists |
|---|---|---|
| Packaging / manifest / FOMOD / missing masters / ESL range | ≥ 99% | byte-decidable; a false positive is a bug, not a limitation |
| Independent-parser structural findings | ≥ 95%, with explicit INCONCLUSIVE | the parser reports what it could not walk instead of guessing |
| Same-tool-free asset checks (NIF magic, `PreWEAPON`) | ≥ 95% | string/header facts |
| LLM judgement (semantics, timing, VR divergence) — **not in Tier 0** | 60–85% | genuinely probabilistic; must stay SUSPECTED and never block |

A rule that cannot reach its target with a denominator behind it is either re-scoped to SUSPECTED
or removed. It is not "tuned" until the number looks better.

## How the corpus gets built (Tier 4)

1. 30–50 past releases, with the package bytes kept — published bytes, not the working tree.
2. For each, the findings a human ruled on, including ones the engine never raised (those are the
   FN column, and the most valuable rows).
3. Re-run the bench on every rule change; a drop in precision fails the change even when the
   mutation gate is green.
4. Record the corpus's own limits: one machine, one author's mods, one game version. Say so
   whenever the number is quoted.
