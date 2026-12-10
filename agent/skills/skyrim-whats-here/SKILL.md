---
name: skyrim-whats-here
description: Identify what the player points at, inspect nearby geometry and texture provenance, or observe recurring effects in a running Skyrim session through DevBench and optional ToolkitProbe.
---

# What's here

Use `python tools/whats-here.py --help` for the installed CLI. It combines native DevBench observations with optional ToolkitProbe detail. The game must already be running; this diagnostic request does not authorize a launch, load, console action or gameplay change.

Route the question to a bounded observation:

- “What is this / its form ID?”: `look`, then `ref` for the identified candidate if needed. A bounds candidate is not a confirmed collision hit. If gaze is unavailable, say so; never substitute the first nearby reference. On SE/AE `look` defaults to the crosshair (VR defaults to the HMD); the separate What Am I Looking At mod (Nexus 199906) can add an `externalPick`, and SE/AE support is experimental (no live runs yet).
- “Missing texture right here”: `look --textures`, then `near --textures` if the owner is ambiguous. Compare the matching shapes and bounds, not reference origins. A large composite can own geometry close to the player.
- “Something keeps happening to me”: `effects` for the current state, then `watch --seconds 180` for intermittent events. Summarize recorded sources, capture coverage, queue omissions and cursor loss. Ring retention evictions alone do not mean this consumer missed events. Do not turn same-frame correlation into proof of causation.

Watch backlog is event/read assisted: active drain cycles stop at 41 responses or five seconds and resume normal polling without shortening the capture. Terminal settlement remains bounded; report unfinished work rather than claiming completeness. Include maximum delivery delay, maximum native drain time, budget stops and active-cycle cutoffs. Label queue high-water mark as global pending capacity experienced. `visualSampling=per-actor-capture-drain` means coalesced observations that can miss between-drain transitions; callback time is not delivery time.

`effects --inventory` adds a native inventory snapshot; `watch --inventory` takes snapshots before and after capture, outside its poll/drain/cleanup. `--inventory-limit` defaults to 500, range 1..1000, and requires `--inventory`; these flags are only for effects/watch. Preserve raw counts, truncation, errors and inventoryContext completeness. Unnamed entries can be controller items. These snapshots are separate observations, not atomic effect/gear state or unique item-copy identification.

Visual events from the probe arrive as `unknown`. After capture, `watch` adds `visual.candidateSources`: magic effects applied up to 1 s before, each with its own application count and the share followed by that visual. When the best share is at least 0.5 it also sets `attribution: inferred:timing` and `inferredSource`. Report it as timing evidence, never as `direct`. Then confirm from the records: the effect's shader/art fields, or the script that casts it (for example a perk whose script re-casts a proc spell that carries a blood shader). Read `candidateSources` even when it stays unknown.

For recurring blood on the body/hands/equipment, use the bounded investigation in `docs/whats-here.md`: observe actor visuals/materials as well as magic effects, then trace identified records/properties/scripts. A vanilla blood asset may be invoked by another mod. Current loaded-player 3D is not complete coverage of all first-person/body-overlay paths.

Optional SkyLink gear context uses the existing registered MCP tools, not a second CLI bridge. Only enrich the player with player-only equipment calls:

1. Use `check_connection`, then `get_player_info`. Compare exposed runtime/process identity with native observations; if same-session identity is unavailable, label SkyLink context unverified and keep it separate.
2. At baseline and after a still-valid capture, read `get_equipped_items` and `get_inventory` with pageSize 200, at most five pages/1000 items per snapshot. Preserve pagination/truncation gaps and unnamed items. Do not collect gear repeatedly inside the watch loop.
3. Prefer enchantment details already returned with inventory. Cache/deduplicate candidate lookups through `get_enchantment_info`, at most eight extra reads across the investigation. Label remaining candidates not checked; form IDs alone do not identify a particular item copy.
4. On the first unavailable tool, refusal or timeout, stop SkyLink enrichment and retain native results with a gap. Do not open another connection or change registrations/arming to recover.

Do not consume `poll_events` for this workflow or repeatedly fetch a full blueprint. `take_snapshot` requests a save; it is not an observation substitute. Use no SkyLink writes, arbitrary Papyrus/console calls or automatic save/load. Classify direct engine source, matching item/enchantment candidate, temporal correlation and unknown caller separately. Equipment matches and quest/function catalogs do not prove the executing script or quest caused the visual.

For memory-intensive provenance checks, retain native reference/base observations and the actual `inspect kind=mods` full/light compile-index map first. Preserve runtime source-file lists, observation times and the configured file-order authority/hash. After a test session exits, restore the install first; then run the existing offline chain tools against the retained plugin-qualified identities afterward. During ordinary play, wait for the user to close their game. A memory-guard stop requires guard-status/partial-output inspection and recovered memory before another attempt. This two-stage agent workflow does not make the CLI `--check` command usable without a running game or establish atomic file/runtime identity. Preserve full-chain differences even when winning plugins agree.

The effects baseline enumerates engine ActiveEffect entries without exporting inactive flags or per-effect condition state. A listed blood tier does not prove that tier is currently enabled or rendered. Keep baseline membership, captured application/cast events and visual observations separate.

Use `--json` when composing further calls. Preserve `gaps`, coverage, truncation and per-observation timestamps; different calls are not one atomic snapshot. Native refs/effects remain useful without ToolkitProbe, but do not supply VR gaze or shape-bounds selection.

`--textures` enriches paths through the configured House Carl gateway and supported offline tooling. An absent provider is not conclusive when archive coverage is incomplete. Distinguish **missing**, **not found in checked sources**, **present** and **not checked**. Requested material paths, loaded texture names and offline NIF paths are different observations; none alone proves a frame's GPU binding. An empty texture slot is not a missing file.

`ref --check` uses the observed native full/light mod-index map for separate reference and base checks against the offline winner tool. Keep reported metadata and offline results on disagreement; report `validationIncomplete` explicitly and verify runtime/profile identity before attributing a mod. Dynamic forms or unavailable provenance must not be converted into guessed plugin-qualified identities.

Report the answer first, then the few facts supporting it and the relevant limits. Further disabling, removing, replacing or casting is outside this read-only workflow. See `docs/whats-here.md` for installation and qualification status.
