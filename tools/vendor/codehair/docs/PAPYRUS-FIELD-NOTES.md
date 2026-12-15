# Field notes: findings investigated, with the verdict

Newest last. Format and verdicts are in `LESSONS.md` section 6. Search here before investigating a new finding.

## 2026-12-03  Last Seed 5.3  A2 `ArnleifChest` unbound, used with no None check  _Seed_VendorStock:121
verdict: REAL (fixed in Last Seed 2026 1.4.4) | the calibration case: must stay DEFINITE in `--self-test`.

## 2026-12-03  Campfire 1.12.1  B7 placement lock wait loop  _Camp_ObjectPlacementThreadManager:147
verdict: REAL (fixed in Campfire 2026 1.2.1) | the carry-on shape; the fixed fork must show 0 DEFINITE.
lesson: a timeout branch that `return`s (line 951) is a different shape and is REVIEW.

## 2026-12-04  Wild Instincts  D2 `_GP_HunterbornAnim_KnifePosition` bound to 0x901  WI_GP_HB_AnimFunctions
verdict: REAL, fixed (WI commit d06a6465: GlobalShort 0x901 created in WI_Anim.esp) | engine log said `<nullptr form> (FE049901) is not the right type`; `DoAnim` line 441 logged `GetValue() on a None object`.
cause: the rename/merge copied the quest binding but not the global. The ORIGINAL Hunterborn - Animations has the global, and Hunterborn 2026's animation patch builds on that plugin, so the originals are fine.
lesson: for a renamed or merged plugin, diff the set of records the quest binds against the set the new plugin contains.

## 2026-12-04  Wild Instincts  A5 `GetFormFromFile(..., "Hunterborn - Animations.esp")`  WI_HB_MAIN:228, WI_GP_HB_AnimCooking:27
verdict: FALSE POSITIVE | the shipped `.psc` was older than the `.pex`; the `.pex` already says WI_Anim.esp.
lesson: the tool now reads the `.pex` when the `.psc` is older (743 stale sources in that mod folder; restage before release).

## 2026-12-04  Wild Instincts  D2 ForcedMaleRaceList, ForcedRandomGenderRaceList (PetOptions); SpellStavesList, SpellTomesSpecialList, SpellStavesLootItemsList, SpellTomesSpecialFormListsList (addspellstolistssetup)
verdict: INHERITED, to fix in the ORIGINAL too | the plugin entry for these array properties has no values (`ScriptProperty` with no list) in the pristine BeastMaster YAML as well; engine says `incorrect type`.
todo: fix in `Instincts - The BeastMaster` first, then merge into WI; check that nothing reads those arrays unguarded (`.Length`, `.find`).

## 2026-12-04  Wild Instincts  D2 (REVIEW) HISTrophyRecoveryMessage, UILevelUp, playerRef (WI_histrophycraftsscript); _GP_HunterbornAnim_RotatePlayer
verdict: INHERITED-STALE | the plugin fills properties the compiled script dropped. Warning only.

## 2026-12-04  Wild Instincts  A5 `Real Wildlife Skyrim 0.1.esp` x35 and 31 of the 43 early DEFINITE findings
verdict: INHERITED from original Hunting in Skyrim (checked: original HiS has 31 DEFINITE with its scripts read from the BSA). Not a WI regression. Decide per mod whether the original is worth patching.

## Weekend plan (set 2026-12-04)
Run the finder over every mod we author (and the originals they came from), record each verdict here, fix `REAL` ones at the source, `--write-suppress` the `DELIBERATE` ones, and keep one `findings.json` per release as the `--baseline` for the next.
