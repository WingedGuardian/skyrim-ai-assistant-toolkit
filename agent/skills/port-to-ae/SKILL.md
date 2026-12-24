---
name: port-to-ae
description: Guided checklist for porting a Skyrim SE 1.5.97 mod to AE (1.6+)
argument-hint: "[mod name or path]"
---

# Port SE 1.5.97 Mod to AE (1.6+)

Check the mod the user named (`$ARGUMENTS` in Claude Code) against what changes between SE 1.5.97 and AE 1.6+. Consult `KNOWLEDGEBASE.md` (*SE / AE / VR Differences*, *Plugin Types*) for details. Plugins, scripts, meshes and textures usually need nothing; the work is almost all in SKSE DLLs.

## Step 1: Find out which runtime the user has

The `SkyrimSE.exe` file version says it: 1.5.97 is SE, 1.6.x and 1.7.x are AE. Both share the `Skyrim Special Edition` folders and `skse64.log`. Do not assume; an SE-only DLL does not load on AE.

The store matters too. SKSE ships a separate build per runtime (skse.silverlock.org, read 2026-12-12; check it for the current numbers):

| Store | Game version | SKSE build |
|---|---|---|
| Steam, SE | 1.5.97 | 2.0.20 |
| GOG, AE | 1.6.1179 | 2.2.6 (its own GOG download) |
| Steam, AE | 1.7.104 | 2.3.1 |
| Epic | any | none: SKSE does not support the Epic release |

GOG's AE is **1.6.1179**, not Steam's 1.6.1170, and needs the GOG build of SKSE, so name GOG separately in the supported versions. Some Steam users stay on 1.6.1170; ask which versions the mod should support.

## Step 2: SKSE DLL audit

For every DLL in `Data/SKSE/Plugins/`:
- [ ] Does the author ship an AE build, or a version-independent one (CommonLibSSE-NG + Address Library)? Check the mod page and the file list.
- [ ] An AE-capable DLL exports `SKSEPlugin_Version`. A `no version data` line in `skse64.log` means it only exports the old `SKSEPlugin_Query` (a 1.5.97 build). Another mod may bundle an outdated copy of the same DLL; see the KB entry *Two mods shipping the same DLL name*.
- [ ] Address Library: SE 1.5.97 reads `version-1-5-97-0.bin`; AE reads `versionlib-<game version>.bin` (e.g. `versionlib-1-7-104-0.bin`). Both come from "Address Library for SKSE Plugins" (Nexus 32444). Install the file for the user's game version.
- [ ] Hardcoded offsets (not Address Library IDs) only match one game build. They must be redone per build: use Address Library IDs, with the SE ID and the AE ID per call site where they differ (`REL::RelocationID(se, ae)` in CommonLibSSE-NG). Look every ID up; never derive one from another runtime's offset or invent one.
- [ ] Struct layouts changed in 1.6.629 and later. CommonLibSSE-NG plugins that read version-shifted structs must keep the default version-independent flags; `STRUCT_DEPENDENT` marks a plugin that uses pre-1.6.629 structs (see the KB entry on `add_commonlibsse_plugin`).
- [ ] Rebuild from the source of the DLL version the user actually has enabled, not a different release.
- [ ] One version-independent CommonLibSSE-NG DLL, or one DLL per runtime: both are fine. With one per runtime, every DLL is a real build for that runtime. Never ship a renamed copy of another runtime's DLL; if a runtime cannot be built, say it is unsupported.

### The DLL uses an old or private CommonLib

Moving it to CommonLibSSE-NG is the riskiest and longest part of a port. Do it as its own stage, and say so before starting:
- [ ] Pin an NG version whose own documentation covers every target runtime, and check each API against that version's headers, not memory.
- [ ] List every place the code touches the old library (types, hooks, IDs, events, setup) with its NG equivalent, or "none". Show the list with the plan.
- [ ] Find every direct read of a field in a class whose layout moved (`Actor`, `TESObjectREFR`, some menus), including fixed offsets and `reinterpret_cast`. Use NG's runtime accessors (for example `Actor::GetActorRuntimeData()`). **A clean compile does not prove this:** the wrong offset compiles and then reads the wrong memory.
- [ ] Build for the runtime the mod already supported and confirm it behaves as before, then build the others. Where something has no equivalent, stop and report the options.

## Step 3: Plugins (ESP / ESM / ESL)

- [ ] ESL range: `xx000800`-`xx000FFF` with a header-1.70 plugin works on every SE/AE build (VR needs the ESL support plugin). From SE/AE 1.6.1130, light plugins at header 1.71 may use object IDs from `0x001`; an older game build or VR does not, and the KB records a measured caveat with that range (search it for 1.71). Pick the range for the oldest runtime you claim.
- [ ] Creation Club content is mostly light (ESL-flagged) plugins, some of them `.esm`. A mod that masters a Creation Club plugin needs it on the user's install; check the plugin list instead of assuming it is there.
- [ ] Masters and ONAM rules are the same as on SE.

## Step 4: Scripts, meshes, textures

- [ ] `.pex` files compiled for SE need no conversion for AE (the same Papyrus VM). SKSE function availability depends on the SKSE build for the user's game version; check the SKSE version, not the script.
- [ ] Meshes and textures need no conversion (both use the SSE formats, BSTriShape meshes).

## Step 5: Package (only with one DLL per runtime)

- [ ] In a FOMOD, `gameDependency version="X"` means **X or newer**, in both Vortex and Mod Organizer 2, and there is no "not". A single "1.6.1170" condition therefore also matches GOG 1.6.1179 and Steam 1.7, and installs the wrong DLL there.
- [ ] Build an exact match from ordered `typeDescriptor` patterns; the first match wins. For each version: "the next version up, or newer" gives `NotUsable`, then "this version or newer" gives `Required`. End with the default `NotUsable`. Example for 1.6.1170: `1.6.1170.1` gives `NotUsable`, then `1.6.1170.0` gives `Required`.
- [ ] On any other version install no DLL and say so. Never fall back to the nearest build.
- [ ] If the package also carries a Skyrim VR DLL, test that option in the installer: `SkyrimVR.exe` 1.4.15 has `1.0.0.0` in its fixed version field, so a version condition may not see 1.4.15. A visible "Skyrim VR" choice is the safe form. Porting to VR itself is the `port-to-vr` skill.
- [ ] Walk the patterns through every supported version and one unsupported version, in a mod manager if you can, otherwise in writing.

## Step 6: Test

- [ ] Start the game on AE with SKSE and read `skse64.log` (`My Games/Skyrim Special Edition/SKSE`; GOG: `Skyrim Special Edition GOG`) for `loaded correctly` or `no version data` / `incompatible` per DLL.
- [ ] Do not claim AE support for a mod until it has been run on AE. A mod page that says it supports AE is the author's claim, not a toolkit result.

## Output

Report: **Works as-is**, **Needs an AE build or Address Library file**, **Needs rework** (hardcoded offsets, struct reads), and **Recommended testing**. For a DLL, add a table: runtime, built, installer tested, tested in game. Mark what was not done as not done.

The GOG target, the CommonLib migration stage and the exact-version FOMOD pattern follow [Every Runtime](https://www.nexusmods.com/skyrimspecialedition/mods/202809) by Illrigger ([source](https://github.com/jturnley/skyrim-multi-runtime-port), MIT), a fuller skill for porting a DLL to every flat runtime.
