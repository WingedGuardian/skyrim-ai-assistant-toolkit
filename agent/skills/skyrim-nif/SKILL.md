---
name: skyrim-nif
description: Inspect and modify NIF mesh files - AutoMod CLI for textures/strings/shaders, PyFFI for LE NiTriShape geometry edits, PyNifly for BSTriShape (SSE) and all animation/controller authoring plus parse-validation. Use when working with meshes, textures, skeleton nodes, collision blocks, mesh animation, or fixing VR mesh issues.
---

# NIF Mesh Operations

Use the AutoMod CLI for texture, string and shader work (always with `--json`); PyFFI and PyNifly (below) cover geometry and animation.

```bash
bash tools/automod-cli.sh nif <command> [args] --json
```

## Read-Only Commands

- `nif info <path>` — file version, size, structure
- `nif list-textures <path>` — all texture references (supports recursive folder)
- `nif list-strings <path>` — all string entries / node names
- `nif shader-info <path>` — shader property details
- `nif verify <path>` — integrity check

**AutoMod `nif` cannot inspect Havok collision (`bhk*`) blocks** — it handles textures/strings/shaders only.
Use NifSkope or a purpose-built parser (PyFFI, below) for collision.

## Write Commands (always confirm with user first)

- `nif replace-textures <path> --old <str> --new <str> [--dry-run] [--backup]` — batch retexture
- `nif rename-strings <path> --old <str> --new <str> [--dry-run] [--backup]` — rename nodes
- `nif fix-eyes <path> [--dry-run] [--backup]` — fix FaceGen eye ghosting
- `nif scale <path> <factor> [--output <path>]` — resize mesh
- `nif restore <path>` — restore from .nif.bak backup

## VR-Critical Mesh Issues

- **PreWEAPON and PreSHIELD skeleton nodes cause CTD in VR** — use `nif list-strings` to check for these, then `nif rename-strings` to remove the "Pre" prefix or delete the nodes
- VR does a text-contains search for WEAPON/SHIELD nodes and gets confused by Pre* prefixes
- XP32 First Person Skeleton CTD Bugfix is critical for custom skeleton users in VR

## Geometry & Animation Authoring (PyFFI / PyNifly)

AutoMod handles textures/strings/shaders/scale but NOT geometry rewrites or animation. For those:

- **PyFFI (any modern Python + setuptools)** — LE-format `NiTriShape` geometry edits: vertex shifts, bounds, collision/
  shader tweaks, and mesh split/subdivision. `tools/pyffi-geometry-split.py` splits one shape into two
  so each half can carry its own shader (e.g. partial-mesh glow without UV overlap).
  **Limits**: cannot read SSE `BSTriShape`; never author animation controllers with PyFFI — the
  written file passes PyFFI's own readback but CTDs the engine.
- **PyNifly** — reads/writes SSE `BSTriShape` AND authors animation/controller blocks correctly
  (`NiControllerManager` / `NiControllerSequence` / `NiTransformData`, etc.). Use it for:
  - Self-spinning effect meshes — a `SpecialIdle`-named `NiControllerSequence` auto-loops on a placed
    Activator with **zero scripting**.
  - Telescoping / transforming geometry and any keyframed mesh motion.
  - As the **independent parse gate** for any authored/edited NIF (see below).

## Validate & Render Before In-Game Testing

A crash-to-desktop must be caught in tooling, not in the player's game. Run these gates in order:

1. **PyNifly parse** — `tools/blender-nif-validate.py` imports the NIF via PyNifly (an independent,
   stricter parser). A malformed file errors here instead of CTD-ing the game. Check the SPECIFIC
   crashable subsystem (e.g. the animation controller) — a geometry-only read passes even when the
   animation stack is malformed.
   ```bash
   blender.exe --background --python tools/blender-nif-validate.py -- <path.nif>
   ```
2. **Render to PNG** — `tools/blender-nif-render.py` produces an image so a mesh/glow/shape fix is
   verifiable in chat without a game launch. Post the PNG for the user to confirm.
   ```bash
   blender.exe --background --python tools/blender-nif-render.py -- <path.nif> <out.png>
   ```
3. **NifSkope (GUI)** — the independent visual validator for anything the headless render can't show.
4. **Diff against a known-good structure** — compare the block layout with a NIF that is known to work
   in game before trusting a new one. Author with valid-by-construction tools (PyNifly), not
   hand-rolled controller blocks.

> Blender shares the nifly library, so it is NOT an independent *parser* — use it for repair and
> rendering, and PyNifly/NifSkope for validation. PyFFI's own readback is NOT a valid gate (same tool
> that wrote the file).

Blender (headless) + the PyNifly Blender addon, plus NifSkope, are optional installs — see `setup.sh`.

---

# PyFFI — LE-format NiTriShape geometry edits

Works on any modern Python with `setuptools` installed alongside `pyffi`. The
`time.clock = time.perf_counter` monkey-patch is required on every interpreter (removed from the
stdlib in 3.8; unrelated to the distutils issue).

> **HARD LIMITS — repeated here deliberately, because this file may be read without the root
> instruction file in context:**
> 1. PyFFI **cannot read BSTriShape** (`Unknown block type 'BSTriShape'`) — any SSE-format
>    (`user_version_2=100`) NIF. Use PyNifly.
> 2. **NEVER author animations with PyFFI.** It can construct controller blocks and its own
>    readback will pass, but the result **CTDs the engine** — it omits header string-table
>    registrations the engine requires. Use PyNifly.
> 3. Building from a fresh `NifFormat.Data()` corrupts the header string table on write. Always
>    load an existing valid NIF and restructure it.

```python
import time; time.clock = time.perf_counter
from pyffi.formats.nif import NifFormat

with open('path/to/input.nif', 'rb') as f:
    data = NifFormat.Data(); data.read(f)

# ... modify blocks ...

with open('path/to/output.nif', 'wb') as f:
    data.write(f)
```

## BodySlide and Outfit Studio (body and outfit meshes)

A BodySlide batch build writes into its settings' output path, or the game's Data folder when none is set, so it
lands over the user's mods with no record. **Always build into a scratch folder**, then have the user install that
folder as a mod with their mod manager:

```bash
"<BodySlide folder>/BodySlide x64.exe" --groupbuild "<Group>" --preset "<Preset>" --targetdir "<scratch folder>"
```

Check the version first (the exe's file properties). An unknown option opens an error window and nothing is built.

| Option | Needs |
|---|---|
| `--groupbuild`, `--preset`, `--targetdir`, `--trimorphs` | any version from 5.6.3 |
| `--build <outfits>`, `--filter <text>` | 5.9.0 |
| `--quiet` (no dialogs; failures only in its log) | 6.1.0: add it there |
| Outfit Studio `--mcp` | 6.1.0 |

Use the `--long` form, never `/gbuild`: Git Bash turns an argument that starts with `/` into a path. Quote a name
that contains a space. Without `--quiet` a dialog can wait for the user: say so before you start it.

`--groupbuild` (comma-separated, exact case), `--build` and `--filter` start a batch build and exit; `--trimorphs`
adds tri morphs. The guard refuses a batch build with no `--targetdir`, or one that resolves into Data, the settings folder or MO2's folders
(S-BODYSLIDE-BUILD); BodySlide's own folder (`CalienteTools/BodySlide`) is allowed.

Outfit Studio 6.1.0 or newer can run an MCP server (`OutfitStudio --mcp`, `http://127.0.0.1:47823/mcp`) with no
folder limits of its own. On a server named Outfit Studio or BodySlide the guard refuses any call that is not a read and is given a path
into those folders, or a relative path whose `..` leaves BodySlide's folder (S-MCP-MESH-WRITE). Loading from Data or
a mod is fine; save and export into a scratch folder or BodySlide's own folder instead. Its tool names are not checked against a real server yet.

## Body slots

An armor names its slots in three places: the mesh partitions (`BSDismemberSkinInstance`), the armor addon (ARMA) and
the armor (ARMO). **Mesh and armor addon must name the same slots, or the piece is invisible in game.** After moving a
piece to another slot, check all three.

The game uses 30 head, 31 hair, 32 body, 33 hands, 34 forearms, 35 amulet, 36 ring, 37 feet, 38 calves, 39 shield,
40 tail, 41 long hair, 42 circlet, 43 ears, 50 and 51 decapitation, 61 FX. The others have no fixed meaning. An old
community list uses 44 face, 45 neck, 46 chest outer, 47 back, 49 pelvis outer, 52 pelvis under, 53 and 54 legs,
55 jewelry, 56 chest under, 57 shoulder, 58 and 59 arms, 48 and 60 anything
([Creation Kit wiki](https://ck.uesp.net/wiki/Biped_Object)). Newer outfits often follow
[another list](https://www.nexusmods.com/skyrimspecialedition/articles/9495). Two pieces on the same slot cannot be
worn together, so look at the slots of the mods the user wears before choosing.

Game meshes also carry partitions such as 130, 131 and 230 on heads, hoods and necks
([list](https://ck.uesp.net/wiki/Skyrim_bodyparts_number)). They are correct as they are.

## Why PyFFI over binary patching / NifSkope re-saves

- Preserves exact NIF format (BSStreamVersion, block types, shader flags, texture slots).
- Handles version differences (83 vs 100) correctly — no format corruption.
- Outputs byte-identical files except for the changed fields.
- NifSkope converts NIFs to BSStreamVersion 100 (SSE format) on save, which can strip texture slots
  and change the BSLightingShaderProperty structure → crashes with Community Shaders / TruePBR in
  VR. Scripted PyFFI edits avoid this entirely.

## Key operations

- **Collision shape editing**: `block.dimensions.y = new_value` on `bhkBoxShape`
- **Transform editing**: `block.transform.m_42 = new_value` on `bhkConvexTransformShape`
- **Block iteration**: `for block in data.blocks:` + `type(block).__name__` to find block types
- **Child traversal**: `block.shape` on a `bhkConvexTransformShape` gets the child shape

# PyNifly — BSTriShape (SSE) + animation/controller authoring

Installed at `tools/pynifly/io_scene_nifly/` (BadDogSkyrim PyNifly; the prebuilt `NiflyDLL.dll`
ships with it — no Blender, no compile; plain Python 3.10/3.12 x64). It wraps ousnius/nifly, the
library behind BodySlide/Outfit Studio. Verified on **PyNifly 27.2.0** (the one version the toolkit pins, for
this library and the Blender add-on alike): the DLL actually loaded is `io_scene_nifly/NiflyDLL.dll` (the zip's
`io_scene_nifly/pyn/NiflyDLL.dll` is never loaded), and `from pyn import pynifly` loads it automatically. The
NiControllerSequence authoring round-trip below was re-validated 2026-10-06: 27.2.0 and 29.1.0 author
byte-identical controller stacks.

**Never round-trip an animated NIF through Blender** (import → export): the add-on drops the animation
controllers on both 27.2.0 and 29.1.0 (Blender 4.2 has no animation export). Repair animated NIFs with
PyNifly directly.

**Exporting some pieces of an outfit from Blender:** select only those meshes, one of them active, and leave the
armature unselected, as well as any empty above it. PyNifly takes the skeleton from each mesh's Armature modifier. If
the armature is selected too, every mesh under it is exported and nothing warns you. Check each result:
`[s.name for s in pynifly.NifFile(path).shapes]` must list exactly the pieces you meant.

```python
import sys
sys.path.insert(0, "tools/pynifly/io_scene_nifly")
from pyn import pynifly      # import as the package, NOT `import pynifly`; loads the DLL itself
nf = pynifly.NifFile(path)               # reads SSE BSTriShape AND LE NiTriShape
[s.name for s in nf.shapes]; list(nf.nodes.keys())
```

**Use PyNifly for** the things PyFFI cannot do: any **BSTriShape (SSE)** NIF, and **all
animation/controller authoring** — it has `.New()` factories for `NiControllerManager /
NiControllerSequence / NiMultiTargetTransformController / NiTransformData /
NiTransformInterpolator / NiDefaultAVObjectPalette / BSXFlags / NiTextKeyExtraData` that register
header strings correctly (the exact thing PyFFI botches → CTD). This is what makes **self-spinning
/ telescoping / keyframe-animated effect meshes** possible (e.g. a `SpecialIdle`-named
`NiControllerSequence` auto-loops on a placed Activator with zero scripting).

**PyNifly is also the validation gate.** After authoring or editing any NIF, cross-read it with
PyNifly — an independent, battle-tested parser — before handing it to in-game testing. A clean
PyNifly read catches malformed files that PyFFI's same-tool readback misses; self-consistent is not
the same as engine-valid. Check the *specific* crashable subsystem (e.g. the controller), because a
geometry-only read can pass while the animation stack is malformed.
