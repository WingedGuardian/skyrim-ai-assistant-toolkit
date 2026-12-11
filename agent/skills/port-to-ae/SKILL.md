---
name: port-to-ae
description: Guided checklist for porting a Skyrim SE 1.5.97 mod to AE (1.6+)
argument-hint: "[mod name or path]"
---

# Port SE 1.5.97 Mod to AE (1.6+)

Check the mod the user named (`$ARGUMENTS` in Claude Code) against what changes between SE 1.5.97 and AE 1.6+. Consult `KNOWLEDGEBASE.md` (*SE / AE / VR Differences*, *Plugin Types*) for details. Plugins, scripts, meshes and textures usually need nothing; the work is almost all in SKSE DLLs.

## Step 1: Find out which runtime the user has

The `SkyrimSE.exe` file version says it: 1.5.97 is SE, 1.6.x and 1.7.x are AE. Both share the `Skyrim Special Edition` folders and `skse64.log`. Do not assume; an SE-only DLL does not load on AE.

## Step 2: SKSE DLL audit

For every DLL in `Data/SKSE/Plugins/`:
- [ ] Does the author ship an AE build, or a version-independent one (CommonLibSSE-NG + Address Library)? Check the mod page and the file list.
- [ ] An AE-capable DLL exports `SKSEPlugin_Version`. A `no version data` line in `skse64.log` means it only exports the old `SKSEPlugin_Query` (a 1.5.97 build). Another mod may bundle an outdated copy of the same DLL; see the KB entry *Two mods shipping the same DLL name*.
- [ ] Address Library: SE 1.5.97 reads `version-1-5-97-0.bin`; AE reads `versionlib-<game version>.bin` (e.g. `versionlib-1-7-104-0.bin`). Both come from "Address Library for SKSE Plugins" (Nexus 32444). Install the file for the user's game version.
- [ ] Hardcoded offsets (not Address Library IDs) only match one game build. They must be redone per build.
- [ ] Struct layouts changed in 1.6.629 and later. CommonLibSSE-NG plugins that read version-shifted structs must keep the default version-independent flags; `STRUCT_DEPENDENT` marks a plugin that uses pre-1.6.629 structs (see the KB entry on `add_commonlibsse_plugin`).
- [ ] Rebuild from the source of the DLL version the user actually has enabled, not a different release.

## Step 3: Plugins (ESP / ESM / ESL)

- [ ] ESL range: `xx000800`-`xx000FFF` with a header-1.70 plugin works on every SE/AE build (VR needs the ESL support plugin). From SE/AE 1.6.1130, light plugins at header 1.71 may use object IDs from `0x001`; an older game build or VR does not, and the KB records a measured caveat with that range (search it for 1.71). Pick the range for the oldest runtime you claim.
- [ ] Creation Club content is mostly light (ESL-flagged) plugins, some of them `.esm`. A mod that masters a Creation Club plugin needs it on the user's install; check the plugin list instead of assuming it is there.
- [ ] Masters and ONAM rules are the same as on SE.

## Step 4: Scripts, meshes, textures

- [ ] `.pex` files compiled for SE need no conversion for AE (the same Papyrus VM). SKSE function availability depends on the SKSE build for the user's game version; check the SKSE version, not the script.
- [ ] Meshes and textures need no conversion (both use the SSE formats, BSTriShape meshes).

## Step 5: Test

- [ ] Start the game on AE with SKSE and read `skse64.log` (`My Games/Skyrim Special Edition/SKSE`; GOG: `Skyrim Special Edition GOG`, Epic: `Skyrim Special Edition EPIC`) for `loaded correctly` or `no version data` / `incompatible` per DLL.
- [ ] Do not claim AE support for a mod until it has been run on AE. A mod page that says it supports AE is the author's claim, not a toolkit result.

## Output

Report: **Works as-is**, **Needs an AE build or Address Library file**, **Needs rework** (hardcoded offsets, struct reads), and **Recommended testing**.
