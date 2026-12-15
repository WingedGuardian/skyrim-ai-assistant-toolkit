# bench/ — the two gates that keep the rules honest

## 1. Mutation gate

```
python -m bench.mutation        # from CodeHair/
```

For every Tier 0 rule: copy the clean fixture, break exactly the thing that rule exists to catch,
and require the rule id to appear. A rule with no case is reported `UNCOVERED`; a rule whose
mutation stays green is reported as decoration. Either exits 1.

The clean baseline runs first. If it is not green, every result below it proves nothing, and the
gate says so.

`fixtures.py` builds packages from bytes: a synthetic TES5 plugin (`HEDR`/`MAST`/`WEAP`), a
Papyrus `.pex` magic stub, a NIF header, FOMOD XML. No game files, no install, reviewable in a diff.

A case-only path collision and a `..` path cannot exist on an NTFS folder — the two names are one
file — so those two mutations build a zip instead. That is the same reason the rule matters.

## 2. Accuracy bench

```
python bench/run_bench.py bench/labels.jsonl
```

Per-rule TP/FP/FN with precision and recall, each printed with its denominator. No labels → exit
3 with `COULD-NOT-CHECK`. `labels.example.jsonl` holds two rows marked `sample_data` so the format
is obvious; they are not results.

Definitions and the labelling plan: `docs/ACCURACY.md`.

## Adding a rule

1. Add it to `codehair/rules.py` with `fails_when` written as a concrete trigger.
2. Register a check in `codehair/checks/`.
3. Add a mutation case to `bench/mutation.py` — the gate fails until you do.
4. Regenerate `docs/RULES.md`: `python -m codehair rules --markdown -o docs/RULES.md`.
5. `python -m unittest discover -s tests -v`.
