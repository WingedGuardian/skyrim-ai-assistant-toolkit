# the Papyrus review: lessons for an agent that wants to get good at this

Read this after [PAPYRUS-REVIEW.md](PAPYRUS-REVIEW.md) and the `codehair` skill. They say how to run the review; this file says how to **think** with it, what
went wrong when people (and agents) used it, and how to add what you learn. Everything here was measured on real
mods; the mod and the number are given so you can check.

## 1. What it is for

Two real bugs started this tool, and both were found by hand in under an hour by cross-reading **three layers**:

| | Last Seed 5.3 | Campfire 1.12.1 |
|---|---|---|
| Log symptom | `Cannot call GetItemCount() on a None object`, 3 lines per 24 game hours | `Timed out waiting for placement system lock`, repeating |
| Real cause | script property `ArnleifChest` never bound in the plugin, used with no None check | a saved "queued" flag only a later event clears; the wait loop only times out and never resets it |
| Layers | script source + plugin VMAD + log | script source + a second script + log |

A tool can do that cross-reading for every script in a load order. It finds **suspects**; the log and the game
turn a suspect into a fact. Never state in-game behaviour from a static hit alone.

## 2. The loop to follow

1. **Run it** with `--profile-dir` (so A5 knows the load order) and `--log` if you have a `Papyrus.0.log`.
   Always pass `--out` to a scratch or diag folder, never into the game or the mod.
2. **Read the denominator first**: scripts parsed, VMAD records, properties checked, and the *gaps* block. A run that
   parsed 0 scripts, or failed to decompile some, is not clean. Exit code `2` = could not check.
3. **Triage by tier**: DEFINITE first, then anything marked IN LOG, then LIKELY, then REVIEW.
4. **Open the named file and line.** One look settles most LIKELY findings. Check the *parent script* too: a
   property can be declared by a script the child extends.
5. **Decide what the finding is**: a real bug, an inherited upstream bug, deliberate, or a false positive. Write the
   verdict down (section 6).
6. **Fix at the source** (the mod's own plugin or script), rebuild, re-run. Never edit the report or the tool to
   make a finding go away.
7. **Accept the ones you decided to keep**: `--write-suppress accepted.json --reason "why"`, later runs use
   `--suppress accepted.json`. Between two releases use `--baseline <old findings.json> --only-new`.

## 3. Triage playbook, per check

**A1 / A2 unbound property** (the plugin gives it no value; A2 = and the code uses it with no None check)
- Real when the property is one the script needs at run time and nothing assigns it (`ArnleifChest`).
- Not a bug when the code only ever reads it after assigning it, or the property is meant to be blank on some records
  (the tool already treats "blank on some, bound on others" as optional).
- Inherited properties: a VMAD entry lists the parent's properties too. The tool walks the `extends` chain; if the
  parent is not shipped it cannot tell, and says so.

**A5 `GetFormFromFile` on another plugin**
- DEFINITE only when the plugin is **not in the active load order** (needs `--profile-dir`) and the call is
  unguarded and the script is attached to something. Otherwise LIKELY: it works here and breaks on an install without it.
- Guarded calls (`Game.GetModByName`, an `isXLoaded` flag, a guard at the call site) are excused and counted. Most
  calls in an integration-heavy mod are guarded; do not report those.
- The project rule: a record a mod needs belongs in the mod's own plugin. Soft dependencies are for optional
  integrations only.

**B7 wait loop that times out**
- LIKELY = the loop leaves by timeout and the code carries on as if it succeeded (Campfire's shape).
- REVIEW = the timeout branch `return`s. Then check the flag the loop waited on is reset first.
- B8 (no wait and no progress) is a tight loop that starves Papyrus; a counting loop is **not** flagged.

**D2 the engine logged an unbound property** (no inference needed; grade by the engine's *reason*)
- `<nullptr form> ... is not the right type` = **broken reference**: the property points at a record that does not
  exist. DEFINITE. (Wild Instincts: `_GP_HunterbornAnim_KnifePosition` bound to 0x901, record never created, so
  `DoAnim` logged `GetValue() on a None object`.)
- `incorrect type` = **type mismatch**: the plugin's value is not what the script declares (often an array property
  the plugin entry has no values for). DEFINITE.
- `the script no longer contains that property` = **stale binding**: the plugin fills a property the compiled script
  dropped. A warning, nothing misfires. REVIEW. Plugin and `.pex` were built from different sources.

**D3 the engine logged `File "X.esp" does not exist or is not currently loaded`**
- Joined to the scripts that name that plugin. DEFINITE when a call to it is unguarded; REVIEW when every call is
  guarded (an optional integration probing for a mod, which is log noise, not a bug).

## 4. Pitfalls that already cost time (do not repeat them)

- **A `.psc` that is older than the `.pex` beside it is stale.** The game runs the `.pex`. The tool now decompiles
  the `.pex` instead and reports "N shipped .psc are OLDER". Measured: Wild Instincts shipped 743 stale `.psc`;
  they still named a renamed plugin, so two false A5 findings appeared until the `.pex` was read.
- **Champollion can hang or write a 0-byte `.psc`.** Each script is decompiled on its own with a 30 s limit; an
  empty or header-less result is a *failed* decompile, never "no findings". A mod where nothing could be read ends
  as NOTHING CHECKED.
- **Scripts can live inside a BSA** (original Hunting in Skyrim keeps all 636 there). The tool reads v104/v105
  archives; a loose file wins over the archive, as in the game. A BA2 is not read (not a Skyrim SE format).
- **Inherited is not regressed.** When you check a fork or a rename, run the tool on the original too. Of 43
  DEFINITE findings in Wild Instincts, 31 were already in the original mod. Report them as inherited; only the
  difference is something *you* broke.
- **ESL (light) plugins**: a runtime FormID is `FExxxNNN`, the load-order index changes. Compare by plugin + local ID.
- **Writing the tool itself:** a regex escape (`\b`) pushed through a non-raw heredoc became a literal backspace and
  silently rejected every valid decompile for a whole session. Write patches from a file with raw strings, and
  `grep -c $'\x08' codehair papyrus` after editing. A self-test that only checks *presence* of findings would
  not have caught it; the real-mod calibration did.
- **Same-tool readback proves nothing.** Verify a fix with a second tool (e.g. parse the rebuilt plugin's bytes, or
  ask the running game through DevBench), not by re-running the tool that reported it.
- **0 checked is not 0 problems.** If `properties checked` is 0 the tool says so; repeat that, do not call it clean.

## 5. Calibration: why the numbers are trusted

`--self-test` builds a synthetic mod (D2 in three reasons, D3, A5, B7 with and without `return`, B8, a counting loop
that must NOT be flagged, suppression, baseline diff) and, when `--mods-dir` / `$SKYRIM_MO2_MODS` is set, checks
three real mods: Last Seed 5.3 must flag `ArnleifChest` DEFINITE; the rewritten Last Seed 2026 and Campfire 2026
must have **0 DEFINITE**. Run it after every change to a check. If a number moves, a check changed behaviour:
find out why before shipping. It reports `SKIP` (exit 2) for a fixture that is not installed, never a quiet pass.

## 6. Keep a field log (this is how you learn)

Append to `FIELD-NOTES.md` (create it beside this file) one entry per finding you investigated, newest last:

```
## 2026-12-04  Wild Instincts  A5 "Hunterborn - Animations.esp"  WI_HB_MAIN:228
verdict: FALSE POSITIVE  | cause: shipped .psc older than .pex  | check that settled it: decompiled .pex says WI_Anim.esp
lesson: prefer the .pex when the .psc is older (now automatic)
```

Verdicts: `REAL` (fixed or to fix) · `INHERITED` (upstream had it) · `DELIBERATE` (add to the suppress file with the
reason) · `FALSE POSITIVE` (and what made it false; if it can be generalised, change the tool and add a fixture).
Before investigating a new finding, search `FIELD-NOTES.md` for the same check and script shape.

## 7. Adding or changing a check

1. Write the real-world case first: the mod, the file, the line, what the log said.
2. Make the check say how sure it is: DEFINITE only for something provable from the files or the engine's own log
   line; LIKELY for the right shape without its usual escape clause; REVIEW for a pattern.
3. Add a synthetic fixture for the positive **and** the negative case, then run on the three calibration mods.
4. Update the check table in `docs/PAPYRUS-REVIEW.md`, the `codehair` skill, and the "not checked" list. Bump the version; never fold a
   change into a version that was already released.
5. Never make the tool write to a mod, the game folder or a load order. It is read-only on purpose.
