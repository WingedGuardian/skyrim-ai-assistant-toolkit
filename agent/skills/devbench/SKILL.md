---
name: devbench
description: Drive the RUNNING game through DevBench (a localhost REST/MCP SKSE plugin) with tools/devbench-cli.sh -- liveness, console exec with output, Papyrus calls, HUD notes, scenarios. Use for any in-game test, any live-state question, and any "it doesn't work in game" problem while the game is running.
---

# DevBench — the live in-game test channel

**The single biggest time sink in modding is the in-game test loop:** change something, ask the user to
launch the game, have them trigger it, wait, hear "it didn't work", guess again. DevBench breaks that
loop. It is a dev-only SKSE plugin (alandtse, Nexus SE **181326** — same author as Engine Fixes VR) that
runs a **localhost REST + MCP server inside the running game**, so the agent can inspect live state, run
console commands *and read their output*, call Papyrus functions and get the return value, dismiss
modals, and drive scripted scenarios — directly, while the user just keeps playing.

**NOT bundled** (GPL-3.0-or-later; the toolkit ships only the wrapper). It changes no gameplay and
writes no save data.

**It is a mod, not one of the `tools/` dev utilities — so do NOT install it for the user.** Every
other optional tool lives in `tools/` and never touches the game; DevBench is an SKSE plugin that ends
up in `Data/SKSE/Plugins/`. Hand-copying a DLL there bypasses Vortex/MO2, leaves the file untracked,
and on a managed install a later deploy or purge can clobber it. If the user wants DevBench, they
install it through their own mod manager like any other SKSE plugin; the wrapper below works the
moment it's present.

```bash
bash tools/devbench-cli.sh alive                       # is the GAME running, paused, hung, or not loaded?
bash tools/devbench-cli.sh health                      # raw off-thread liveness + instance identity
bash tools/devbench-cli.sh ping                        # server self-test only -- NOT proof of liveness
bash tools/devbench-cli.sh state                       # {plugin,version,vr,playerLoaded,frame,pid,port,exe}
bash tools/devbench-cli.sh inspect vm                  # Papyrus VM health — freeze diagnosis
bash tools/devbench-cli.sh exec "player.getav health"  # console exec + capture + read output
bash tools/devbench-cli.sh call Actor IsInCombat '[]' '{"form":"0x14"}'
bash tools/devbench-cli.sh notify "Test 3 of 5: swing now"   # HUD narration
bash tools/devbench-cli.sh tool menu '{"action":"accept"}'   # raw: any tool, any JSON
bash tools/devbench-cli.sh safe                        # is it safe to ACT now? SAFE / UNSAFE: why
```

**Writes are gated.** `exec`, `call`, `notify` and `tool` (except `inspect`, `ping`, `capture`) run `safe` first and
refuse with exit 7 while a load is in progress, frames are not advancing (paused, or a load or save holding the
main thread), main-thread tasks are queued, any menu is open (Journal, inventory and quick menu included) or the
player is in a kill move. Exit 7: wait and retry. Exit 1: DevBench did not answer at all, so the game is not running
with a save loaded; do not retry. Exit 4: DevBench rejected the arguments (400), so a retry will not help; fix the
call. Pass `--force` right after the command only for a deliberate override (it says so on stderr), for example a
console or Papyrus write already known to work with that menu open. Reads are never gated.

**Hard requirement: the game must be running.** The server only exists while the game is genuinely
running with a save loaded. In VR that normally means the headset is on (Skyrim VR errors at VR-init
without one) -- or headless mode, below. When the game is closed the port is dead — fall back to the
offline tools (xelib, Spriggit, ReSaver, PyNifly).

## Game launch approval

The game starts only through the launch queue: Skyrim VR with `vr-headless --queue`, SE/AE with `skyrim-launch.py --queue`. Before every launch or restart you start, in any mode (normal, menu-only, headless, background, probe, smoke, E2E), ask approval for that specific launch and wait. Name the game, mode, desktop/focus impact and test profile/save; for each headless session ask which desktop, never reusing a prior choice. Approval of development, deployment, test plans or batches, resource exemptions, earlier launches and "continue" do not count; no launches inside test scripts. If work delays an approved launch, reconfirm just before it. Without approval, continue offline work.

A retry needs fresh approval, with one exception, a **safe retry**: rerun an approved run at once and report afterwards when it failed fast with no collateral damage (nothing left running, saves verified unchanged, swapped files restored, claims released), its cause is found and fixed, due diligence shows the rerun is safe, and it is the same run (game, runtime, mode, desktop, profile/save). One retry per diagnosed cause, within the same session (its desktop choice stands for that retry only); ask
again if the cause or state is unclear or anything material changed.

**Mod Organizer 2: both launchers start the game WITHOUT its mods** (it shows them only to programs it starts itself), so they
stop on such an install. Never report a test as passed for a mod that was not loaded. For a test with the user's mods, the
game has to be started through Mod Organizer 2. [Skyrim Autotest](https://www.nexusmods.com/skyrimspecialedition/mods/194830), a
separate mod, does that; this toolkit has not tested it, so say that too, and installing it is the user's decision. Add
`--without-mo2-mods` only when the test needs none of them, or when this runs inside Mod Organizer 2 already.

**Every launch goes through the shared launch queue** (`tools/shared_claims.py`), so two sessions, or a Skyrim and
an X4 session on one machine, never start a game over each other (one queue per PC, without any setup): `bash tools/vr-headless.sh run --desktop <choice>
--owner <your session name> --queue [--approved-at <when the user approved>]` on Skyrim VR, `python
tools/skyrim-launch.py run --owner <your session name> --queue [--test-file PATH]... [--game-file PATH]...` on SE/AE
(it starts skse64_loader.exe and refuses without it; `--vanilla` starts SkyrimSE.exe, so without SKSE; the game window opens on the user's desktop and may
take focus, so say so when asking; DevBench answers on 8920). It waits its turn, claims both
shared slots for that owner, runs, and releases them afterwards. It keeps them if restoration
fails: do what its output then names, on VR `off` first, then on every version `shared_claims.py restore --owner NAME` if the turn
backed up files (those of the user's list below count too).
To reconfirm a delayed launch, add `--hold`: it stops at the turn with exit 10 and prints the exact next command.
After the user confirms, run the printed command (VR: `run --desktop <same> --owner <same>` plus `--park`/`--emu` if
used; SE/AE: `run --owner <same>`) within 30 minutes,
leaving out `--queue`, `--hold`, `--approved-at`, `--reason`, `--queue-timeout`, `--undisturbed`, `--test-file` and `--game-file`: the
held turn already carries them. If the user declines, run the `if_declined` commands it printed (restore, then
release). That `restore` also undoes what the user changed in a listed game file since the turn came. It prints JSON only: when
`reset` is not empty, tell the user which files those are and where `after_run` keeps their version.
A slot held by another owner is a live claim: never clear it; `python tools/shared_claims.py status` shows who holds it, and `release-stale` frees one only when it
reports `quiet-releasable`. With a machine pin (one ledger for the whole machine), `run` and `launch` refuse without a
held turn. A user's own play session hands its turn to the game with `shared_claims.py bind-play --owner NAME --pid
GAME_PID`, which frees as soon as that game closes.
**Never wait for a launch with a script of your own.** A test that stages files, starts the game and cleans up is one command:
`python tools/shared_claims.py run --owner NAME --reason TEXT --approved-at WHEN --desktop background|current [--test-file P]...
[--game-file P]... -- COMMAND`. It takes its visible place at once, holds the turn while COMMAND works, puts the listed files back
and releases. COMMAND starts the game with `vr-headless.sh run ... --owner NAME --parent-turn` (or `skyrim-launch.py run --owner NAME
--parent-turn`), never with `--queue`. List every file in that first call. `shared_claims.py queue` says what each run waits for.
- **An approval ends 8 hours after the run began to wait.** Then ask the user again.
- **Ask for no amount of free memory.** The queue holds a test back only while memory is nearly gone, and says what holds it: tell
  the user if that lasts.
- `--undisturbed` is for a run that measures frame rates. Start nothing heavy while a slot in `status` says so. Beside any other
  test on a hidden desktop, builds and test suites may run.
- A slot is not released while a clean-up is unfinished. Finish it with `off`, with `restore`, or with the runner that wrote the
  named file. `off --give-up`, `restore --give-up` and `release --give-up` are for the user's word only.
**Hold a slot only while you write shared files or run your own launch and its restoration, then release it at
once** (user ruling 2026-12-20). The queue and slots serve agent-run launches, usually headless; the user's own
headset session is not a queued run. Waiting for the user to start or finish playing is unbounded and never a reason
to keep a slot: release it, or, when your staged files must stay in place for the user's session, mark your claim
with `python tools/shared_claims.py await-user --owner NAME [--staged] [--note TEXT]`. A queued test on a private
background desktop may then take the slot (never while a game runs). It runs on what you staged, its own backup (or,
for vr-headless, its own journal) puts those files back afterwards, and your `check` names the launch and its queued
backup, if any, so your restore can tell its changes from yours; your next claim of the slot returns that note once.
Claim again for your restore; a new claim, or your own queued run, clears the mark. A holder with an unfinished
restore is never taken over.
**A test's own launcher must list the files it will change** (user ruling 2026-12-08): `shared_claims.enqueue(...,
files=[absolute paths], honors_holds=True)`, or `files=[]` when it changes none or keeps its own journal (vr-headless
does). `honors_holds=True` makes the queue check the install's declared launch holds for this run, as the toolkit's
launchers do: without it a runner gets its turn under another session's do-not-launch file. A runner that sets such a
hold itself creates the file new and stops if it already exists. The queue
refuses a test without the list, backs the files up when it grants the turn, and keeps the turn's slots until
`python tools/shared_claims.py restore --owner NAME` has run after the game closed: it puts the originals back and
keeps other sessions' edits to the same files. Run `seal --owner NAME` just before starting the game, after staging.
**Only what the test writes between its turn and the seal is undone:** an edit made before queueing is backed up as
the original, and one made while the game runs is kept as another session's. From the command line, stage after the
turn with `--queue --hold`; the seal warns about any listed file still unchanged.
Files the game itself rewrites during the run that must go back (SkyrimNet settings; never saves) are listed with
`game_files=[...]` / `--game-file PATH`: they are reset after exit, and the version the run left stays in the journal.
List only files the game rewrites: until the restore, agents' edits to them are refused (W-/S-GAME-FILE-HELD).
**Files that go back after EVERY queued run** stand in `.claude/headless-game-files.txt` in the toolkit folder, one full path per
line (UTF-8; quotes and `%NAME%` are allowed; a line that starts with `#` is a comment). It is the user's own list and starts
empty: when a run turns out to have changed a mod's settings, offer to add that file. The launchers and `shared_claims.py run`
treat its files like `--game-file` and print `standing_game_files`: what the list added and what it skipped because it does not
exist. Any other line that cannot be protected (no full path, a save, a database, a folder, a link) stops every run until it is
corrected. Tell the user what being listed means: an edit they make to such a file is undone too, from the moment a test has its
turn, also while it waits for their go, until the restore (the launcher's `RESET` line, or `after_run` in the output of
`restore`, names the kept version), so only files that the game rewrites by itself belong there. On a Mod Organizer 2 install the launchers start
the game without its mods, so there the list only matters for files in the real game folder or under Documents.
**A database is refused on every list** (`--test-file`, `--game-file` and this one): `.db`, `.sqlite`, `.sqlite3` and their `-wal`,
`-shm` and `-journal` files may be half written when the game closes. `vr-headless` looks after SkyrimNet's itself; back any
other up by hand while no program has it open.
Drive DevBench through `python tools/devbench_own.py call ...
--pid <your game>` from any helper that could outlive its run, so it never acts on another session's game. It checks
only whose game it is, not the load, pause, menu or kill-move state: run `devbench-cli.sh safe` first before a write.

**Headless Skyrim VR (no headset): `bash tools/vr-headless.sh run --desktop <choice> --owner NAME --queue [--park]`.**
**Before every session ask the user: this desktop (`current`) or a private background desktop
(`background`)?** Wait for the answer; never reuse the last one. Neither choice may touch their
mouse, keyboard or window focus, and choosing this desktop does not authorise desktop input:
control the game through DevBench only. `run` owns the whole session: it points the game at
SteamVR's null driver (OpenComposite's `openvr_api.dll` swapped for SteamVR's; `--park` also sets
OpenComposite's SKSE plugins aside), starts SteamVR and the game, waits until DevBench answers for the
owned game at the main menu, then waits for exit and attempts restoration in `finally`. The launcher
checks the prepared journal and the same queue turn before starting SteamVR and before starting
Skyrim. Cleanup restores verified test publications and leaves independent edits live.
Default setup also backs up existing Devkit controls, sets `mouse_enabled 0` for the session and undoes that change on exit/failure, keeping other sessions' edits to the file. Launch refuses unsafe or missing recorded controls before spawning.
Detach it so you can keep working. An ownership or placement refusal keeps headless files and session evidence for inspection;
observed SteamVR also blocks restoration until the user closes it. `background` needs the user's Steam client already open (it stays
theirs); Steam is never owned or closed. End a session early with `bash tools/vr-headless.sh stop`
(from another shell): it quits only the owned game, and only when DevBench shows it running and
not loading, then attempts restoration under the same checks. A game that hangs (frozen on a loading
screen, or after the quit command) makes `stop` refuse with the session kept; take any diagnostics
first, then `stop --force-hung` ends the owned game only once it is proved hung, saves those readings
in the session, and restores as usual. Proved means: for three minutes, over at least three readings,
every read-only task queued on its main
thread stalls while DevBench names its PID and the frame counters stay put; or nothing listens for
DevBench and either DevBench never answered this session and the startup wait is over, or the game took the quit
command. It still waits the usual 120 s for an orderly exit first, so allow about six minutes. A caller that wraps `run` must start it fully detached. `off` alone
undoes the test's changes (keeping other sessions' edits) only once no owned or observed runtime remains; it is safe to repeat after a crash;
`on`/`launch` remain for staging. Before the user plays, check the result itself (the game
folder's `openvr_api.dll` is the user's normal loader, null-driver forcing is off in SteamVR's
settings, the user's input plugin is present), not only that it matches the snapshot. **Valid only for pose-independent tests** -- scripts, records,
console, frame rate. Anything that depends on where the head and hands are (HIGGS, VRIK, PLANCK,
hand collision) needs the real headset. `emu on|off` (Steam closed) swaps in the official SkyrimVR
Devkit v2.0.1 driver (its hands track) once the user has fetched it (`tools/vr-emu-driver/README.md`:
pinned, hash-verified download, never shipped); prepare with `on` + `emu on`, then `run` adopts it.
Skyrim VR only (the null driver is OpenVR's). SE/AE needs no headset: `skyrim-launch.py` starts the normal game
through the queue, with the same file backup and restore, on the user's desktop.

**A headless run must not take over the user's desktop.** The user may be at the same computer: never
send keystrokes or mouse input to their desktop, and never bring a window to the foreground to drive
the game. Drive it through DevBench (REST/MCP) only. If a step seems to need window input or focus, stop
and ask the user first, every time; an earlier yes does not carry over to a new session.

**Port is deterministic per runtime: SE/AE `8920`, VR `8921`** (DevBench iterates if the port is busy
and writes the bound port to `Data/SKSE/Plugins/devbench/runtime.json`, which the wrapper reads).
Override with `DEVBENCH_PORT`. MCP clients can point at `http://127.0.0.1:<port>/mcp`; the REST path
the wrapper uses works any time the server is up, with no reconnect.

**Tools:** `ping` · `console` (exec/read) · `inspect` (`state|health|vm|scene|mods|player|inventory|
quests|effects|refs`) · `papyrus` (list/describe/**call**) · `menu` (list/describe/**accept**/open/close) ·
`game` (save/load/list) · `scenario` (timed steps with `waitFor`/`waitUntil`, not guessed sleeps) ·
`camera` · `record`/`replay`.

**Newer tools (from the DevBench 1.16–1.32 changelog, README and tool descriptions; this toolkit has not
exercised them against a live game).** `game` gained `loadLast` (fire-and-forget; reload the latest save), `advanceTime`
(1.17), `setTimeScale` / `getTimeScale` (1.22; scale 0.1..3.0, leased, refused with 409 while a
recording runs) · `wait` and `sleep` (1.16; step pacing, incl. in-game hours) · `input` (1.18-1.24;
`capabilities` / `observe` / `keyboard` / `vrTrackedSet`: **synthetic input, VR-specific and mutating**
-- treat like `record`/`replay`) · `camera orbit` (third person only; 501 on VR) · `inspect kind=extensions`
· `menu invoke` · since 1.29-1.32: `game getDifficulty`/`setDifficulty` (1.29), `inspect kind=draws` (a
frame breakdown a renderer plugin provides, 1.30), new tools `actor` (`playIdle`/`stopIdle`/`listIdles` on a
loaded NPC), `forms` (`find`/`describe`/`plugins`/`headParts`/`asset` over loaded forms) and `capture` (screenshot
through a capture provider; `burst`/`status`), `input vrTrackedSet reach` (all 1.31), and `game
getAlwaysActive`/`setAlwaysActive` (1.32). **Background windows (1.32):** `inspect kind=state` now reports
`windowFocused` and `alwaysActive` and adds a `warning` when the window is in the background with the engine's
`bAlwaysActive` off, the case where a game on a background desktop stops advancing. DevBench's `alwaysActive`
config key (default off) or `game setAlwaysActive` turns it on; untested here. **`scenario` now FAILS when an inner tool errors (since 1.16, #72)**; before that it
reported success, so a scenario that used to "pass" may now fail honestly -- read the step it names.
`devbench-bridge.exe` (stdio, shipped with DevBench) is the recommended MCP route for a session that must
survive game restarts; **register it under a server name containing `devbench`** (any case; `dev-bench`
works too), because the toolkit's MCP guard matches a server name containing devbench and would not see a
bridge named anything else.

**Versions.** The toolkit's wrapper needs **1.11.0+** for `alive` (off-thread health since 1.12.0; older
builds fall back to a frame diff). Everything it documents (ports, `POST /api/tool/<tool>`,
`/api/health`, `/api/tools`, console exec/capture/read, 400/504 meanings) is unchanged in 1.32.0 per the
changelog and a diff of the README tool table against 1.28.0 (`console` and `papyrus` identical, `inspect
kind=health` unchanged, `kind=state` only gains fields); 1.32.0 (2026-10-25) is the newest release this was
read against; the one behaviour that did change is the Papyrus `call` rule below. **Keep the Address Library
for your runtime current before updating DevBench:** DevBench 1.19+ is built on CommonLibSSE-NG 8.3.0 and
needs a current Address Library. SE 1.5.97 uses `version-1-5-97-0.bin` and AE 1.6+ uses
`versionlib-<game version>.bin` (e.g. `versionlib-1-7-104-0.bin`), both from "Address Library for SKSE
Plugins" (Nexus 32444). VR uses "VR Address Library for SKSEVR" (`version-1-4-15-0.csv`).
The newest VR Address Library seen when this was written is **0.279.0**;
a stale Address Library is the usual reason an SKSE plugin fails to load.
**Console capture:** 1.19 fixed capture when the output buffer is empty (#96) and 1.24 changed how
console output is captured (#117). 1.28 (#130) makes `console exec` with `capture:true` return the
output itself as `lines` (plus `completed` and `lossPossible`); a following `read` returns the same output
again, so the wrapper's exec+sleep+read pair still works unchanged. `count:0` was common on older builds
and is no longer assumed normal -- many commands still print nothing, so verify by re-reading state.
1.24 also warns on unknown request keys; the wrapper sends only documented keys.

**Papyrus `call` changed in 1.25 (#118) -- omitted optional arguments.** Through 1.24 a short argument
list was padded with neutral values (`None`/`0`/`false`/`""`), which silently turned reference ops such as
`MoveTo`/`Disable`/`Kill` into no-ops. Since 1.25 an omitted trailing argument is filled from a table of
known vanilla/SKSE defaults (`PlaceAtMe` `aiCount=1`, `MoveTo` `abMatchRotation=true`, ...) and **any other
omitted argument refuses the call with 400 and nothing runs**. Pass every argument explicitly, or add
`"fillNeutral":true` (raw `tool papyrus`) to accept the old neutral padding; the answer lists every fill
under `filledArgs` and warns about any neutral guess. 1.28 also accepts `null` for `None` (object and array
parameters only; 400 otherwise, #129), resolves forms behind custom scripts such as a quest script (#128),
and a 504 now says whether the call was already dispatched (it may still run).
**Other changes since 1.24 that nothing here depends on:** `game setTimeScale` returns a terminal snapshot
with a `generation` and `state` and waits up to `waitMs` (default 2000); a request still ramping is an
answer, not a 504, unless `requireReached:true` (1.26+); `inspect` gained `lights`, per-hand `hands` data
and, on actor refs, alive/3D-loaded/attack-state/stamina (1.25-1.28); `camera` gained `frame` and
`camAngles` (1.25); synthetic keys carry an empty user event so menus receive them (1.28, #127); the `wait`
tool lets the engine advance the wait (1.29, #133; the wrapper paces with shell `sleep`, not this tool);
`record` samples poses inside a scenario run (1.30); the HMD drives VR replays (1.31).

**Your own SKSE plugin can add a DevBench tool** (`RegisterTool`, MIT API glue): the recipe, threading rule and
build gates are in `docs/skse-devbench-tools.md`.

**Check `alive` first, and believe it over `ping`.** Every tool call above runs *on the game's main
thread* and 504s after 5s if that thread is stuck — so tool calls fail in exactly the situation you
most need diagnosed. `GET /api/health` (DevBench **1.11.0+**, answered off-thread since **1.12.0**) is
the one endpoint that always replies; `alive` samples it twice and separates the four states that a
raw `ping` flattens into one: **running** · **paused/loading** (frame frozen, task queue draining —
not a hang) · **hung** (frame frozen *and* `pendingTasks` piling up while `lastTaskFrame` stalls) ·
**not in game** (`frame < 0`, no save loaded). It also prints the answering instance's
`pid`/`exe`/`vr`, so if you have two Skyrims open you catch a wrong-port misattach in one call instead
of chasing phantom results. On older DevBench the wrapper falls back to the legacy frame diff and says
so. MCP clients get the same signal as `inspect kind=health`.

**Live Skyrim VR with menus open.** Use DevBench REST first. Its `blockedBy` field reports open
menus. Check the exact operation, response, and resulting game state before asking the user to
unpause. The [verified REST workflow](../../../KNOWLEDGEBASE.md#devbench-with-menus-open) gives
examples for inspection, console commands, and Papyrus readback. Apply the same approach to other
live operations and honor the project's safety rules and actual tool refusals.

**Standing practice — automate the test, don't delegate it.** On any in-game problem, ask "how do I
test this myself instead of asking the user to?" Build a *parameterized* harness (a global Papyrus
function callable via `call`, logging to a file you read off disk) rather than a one-shot, so sweeping
a value or swapping a mechanism is another DevBench call — not another edit → recompile → user reload.
Reserve manual testing for the final confirmation gate. See KNOWLEDGEBASE.md for the hazards
(`game save` deadlock, paused-state semantics, heavy console commands) — read them before your first
live session.

## bench-vr — frame rate before and after a change

```bash
python tools/bench-vr.py run --label before --coc RiverwoodSleepingGiantInn --coc WhiterunOrigin
# make the change, restart the game, return to the same point, then:
python tools/bench-vr.py run --label after  --coc RiverwoodSleepingGiantInn --coc WhiterunOrigin
python tools/bench-vr.py compare <before.json> <after.json>
```

It pins timescale 0, one game hour, one forced weather and god mode, travels to each location, and
derives fps from the off-thread `/api/health` frame counter (a stall shows as ~0 fps, not a gap).
**Window 1 at each location is discarded**; windows 2+ are pooled. God mode, timescale and game hour
are put back even when the run fails (anything it could not restore is printed with its command);
god mode is toggled back only if its `tgm` went through. The forced weather is not put back, so measure where
reverting is easy, and neither is the player's location: the run prints `LEFT AS IS (by design)` with the start
and end cell -- reload the save to return. `compare` refuses two runs taken under
different conditions. Results go to `.claude/backups/bench-vr/`. Default location: one vanilla
`coc WhiterunOrigin`. Trust a number only when nothing caps it: a refresh cap (a headset's frame
synthesis or a fixed-rate mode) makes every location read the same value, and then any change
"reproduces" it -- an interior reading above the exteriors is what shows nothing is capping.

**Cautions, each one measured on a live game:**
- **Never `coc` into the cell the player is already in.** Re-entering it re-fires its Story Manager
  checks, which crashed the game. bench-vr skips that location's travel and measures it in place.
- **Toggling shader-framework features live is not free.** Turning Light Limit Fix OFF at runtime hung
  the GPU (driver reset, game aborted). Disabling many features at once collapsed rendering to ~0.5 fps
  until they were re-enabled. One change per launch, measured before and after, is the safe way.
