#!/usr/bin/env python3
"""vr-headless -- boot Skyrim VR with no headset, on SteamVR's null driver, so DevBench can drive the game.

    bash tools/vr-headless.sh status
    bash tools/vr-headless.sh run --desktop background|current [--park] [--emu] [--owner NAME]
    bash tools/vr-headless.sh run --desktop <choice> --owner NAME --queue [--hold] [--test-file PATH]... [--game-file PATH]...
                                               # the managed session: prepare, launch, wait for the game to
                                               # exit, then restore when ownership and runtime checks permit
    bash tools/vr-headless.sh on --owner NAME [--park]   # stage with an existing queue turn
    bash tools/vr-headless.sh launch --desktop background|current --owner NAME
    bash tools/vr-headless.sh stop             # orderly exit of the owned game, its helpers, then `off`
    bash tools/vr-headless.sh stop --force-hung   # the same, but END the owned game once it is proved hung
    bash tools/vr-headless.sh off              # back to normal VR (undoes this tool's changes, keeps other sessions'
                                               # edits); safe to repeat, safe after a crash
    bash tools/vr-headless.sh emu on|off --owner NAME   # the fetched official SkyrimVR Devkit driver

Skyrim VR only: SE/AE has no OpenVR path, and the tool refuses there.
`--park` and the emulator's set-aside of Valve's driver signature MOVE files into the journal, so the journal folder
(VR_HEADLESS_DIR) must be on the same drive as the game and SteamVR; a different drive refuses before any change.

ASK THE USER FIRST, every session: this desktop (`--desktop current`) or a private background desktop
(`--desktop background`)? Never reuse the last answer. Either way their mouse, keyboard and window focus are
left alone: no frontend, no input injection, no cursor capture, no foreground activation by this tool. Game
control is DevBench's. `current` asks Windows not to activate the new windows, but SteamVR/Skyrim may still
activate themselves; agree that with the user. A wrapper that starts `run` from another program must start it
fully detached (stdin/stdout/stderr closed or redirected to a file), or the caller hangs until the game exits.

Shared claims (tools/shared_claims.py): `run` and `launch` refuse while a shared slot in the claims ledger is held by
anyone but `--owner NAME` (no `--owner`: any held slot refuses). `run ... --owner NAME --queue` waits in the shared launch
queue (tools/shared_claims.py) for its turn instead of refusing; `--hold` stops at the turn (exit 10) so the agent
can reconfirm the launch with the user first, then runs the same command without `--queue --hold` (same `--owner`).
`--test-file PATH` (repeatable, with `--queue`) lists other files the caller's test changes: the queue backs them up at
the turn, `run` seals them just before the game starts and restores them after it exits (other sessions' edits to them
are kept), before the turn is released. `--game-file PATH` lists a file the game itself rewrites during the run
(SkyrimNet settings, not saves): it is reset to its original after exit, the live copy kept in the journal.
Files that have to go back after EVERY queued run stand in <toolkit>/.claude/headless-game-files.txt, one full path per line
(the user's own list, never shipped; no file means no list). They are treated like `--game-file`. A file that does not exist is
skipped; any other line that cannot be protected stops the run before it queues. A database is refused on every list: this
launcher looks after SkyrimNet's itself (below), and any other is backed up by hand while no program has it open.
A game file goes back to what it was when the turn came. An edit the user makes to it after that is undone too, also while
`--hold` waits for their go and when they decline; the restore's `reset` and `after_run` name the file and the kept edit.
The held turn is bound to the process that exited, so after 30 quiet minutes another session may release it, unless
it listed files: then it waits until `python tools/shared_claims.py restore --owner NAME` has run.
A runner that takes the turn with its own process may start `run --owner NAME --parent-turn` as its child and keep
the turn: the run does not take it over, is recorded on it (one such run at a time), and afterwards leaves the listed
files and the slots to that runner (it prints `turn_left_to_parent`), which restores and releases once this process
has exited. The run's exit code is then its own lifecycle's, not a cleanup result. Without `--parent-turn` such a run
is refused, as before. If the run's own restoration did not finish it prints a `restoration_unfinished` line ("claims
are KEPT"): the runner reads that line (or `shared_claims.py status`), not the exit code, and must not release.
While waiting, X4 and flat Skyrim count as running games (shared_claims.running_games); a run without `--queue` checks
only for Skyrim VR and SteamVR. Managed tests need a verified turn in the pinned launch queue. They record
activity at startup and again at game exit. When restoration remains unresolved, the run keeps its claims.
DevBench callers use tools/devbench_own.py to check their ownership.

`launch` and `run` wait 300 s for the main menu. For a larger load order, or shaders that compile first, set
VR_HEADLESS_MENU_TIMEOUT_S (whole seconds, 60 to 3600).

What `on` changes, and nothing else:
  * <Steam>/config/steamvr.vrsettings: the null driver is enabled and forced, the HMD requirement dropped,
    every other driver disabled, and compositor standby turned off (a null HMD never reports a wearer, so SteamVR
    would park the compositor and the game would never present a frame).
  * <game>/openvr_api.dll, ONLY when it is OpenComposite (an OpenXR runtime that bypasses SteamVR): it is replaced
    by SteamVR's own openvr_api.dll. A Valve openvr_api.dll is left alone.
  * --park: OpenComposite's own SKSE plugins (Data/SKSE/Plugins/OCUnleashedSKSE.dll, OpenCompositeInput.dll),
    which expect OpenComposite, are moved into the run's backup folder for the session.
  * Nothing of SkyrimNet's is changed, but when it is installed its database folder, SkyrimNet.yaml and the state files of
    IntelEngine, RumourEngine and STFU are COPIED (never opened) into
    <state>/skyrimnet-db-store (content-addressed; it grows by one copy of each file the user changed between
    runs, and nothing prunes it), so `off` can put the test's changes back; a test never keeps them. An edit you make to
    one of those settings files while the test runs is put back with them, and `off` names it and where your version is.
    For a file the turn lists (`--test-file`, `--game-file`) the turn's own original is what goes back, after every
    run: a runner that starts a second one under its turn (`--parent-turn`) sets its version again first. A change made after
    the test game was last seen running is held for the user (`off --skyrimnet-db restore|keep`; exit 4). A manual on / launch / off
    records no sightings, so any SkyrimNet write more than 2 min after `on` is held for that decision.
After the queue turn, `on` captures the ordinary inputs and records the journal before changing them.
It refuses a configuration that already enables the null driver. Immediately before starting SteamVR
and again before starting Skyrim, the launcher checks the prepared journal against the live files and
the same queue turn.

`off` restores each proved test publication and verifies the resulting bytes. An independent edit,
replacement or ambiguous partial write stays live. An unresolved restore keeps its state and references
and exits 3. Once it verifies, the state is retained as state-closed-<stamp>.json. While any game or
SteamVR process is observed, `off` refuses. Missing owned processes also need absent health/handle backstops.
Use `stop` for owned processes, and close foreign processes yourself.

Close SteamVR first. It rewrites steamvr.vrsettings when it exits, and test contexts require a cold setup.

`launch` (Windows): refuses while any game or SteamVR process runs. `--desktop background` needs the user's Steam
client already OPEN (it stays theirs, on their desktop) and starts SteamVR's vrstartup.exe directly on a new
private desktop; `--desktop current` asks Steam to start SteamVR (app 250820) on the user's desktop. Steam and its
browser helpers are never owned, stopped or moved. Ownership requires a creation-time-ordered parent chain to
a matching launch identity. CreateProcess handles stay open throughout launch: a direct child born between its
launcher's creation and exit (or last proved-alive observation) can be proved after that launcher disappears.
Missing unobserved intermediates, unreadable identity/lifetime data and unproved private placement still refuse.
Background processes need readable threads on the private desktop. Late helpers need the same proof.

A current-desktop Steam handoff may use a different, already-running Steam client. A SteamVR process absent
before launch, observed during startup, born after the recorded request and running from the SteamVR install
on the selected desktop may satisfy readiness. A simultaneous user launch cannot be distinguished: these
runtime processes are tracked as observations, never owned or automatically terminated, including during late
cleanup. After the owned game exits, close that SteamVR yourself before `stop`/`off` can restore files; its live
handle also blocks restore after a missed process read. Strongly proved game/launcher descendants remain owned.
Owned processes are recorded by PID + path + start time; legacy sessions without proof cannot be stopped
automatically (close their processes yourself, then `off`). If
SteamVR's Room Setup appears, the game waits (up to 25 s) until that helper's window is proved to be on the
private desktop and is stopped (or it exits by itself); an unproved, wrong-path or reused-PID helper refuses the
launch, and a window on the user's desktop stops the session. Then sksevr_loader.exe starts, and `launch`
returns once DevBench answers /api/health for the owned game's PID with lifecycle dataLoaded and frame > 100.

An ownership/placement refusal keeps headless files and state instead of automatically restoring under an
unproved process, even if a later process read misses it. Close unproved processes yourself, then `stop` / `off`.

How `run` decides the game has EXITED (a wrong "exited" would restore files under a running game): it needs
EXIT_MISSES consecutive process reads without the owned game spanning at least EXIT_WINDOW seconds, and then
neither DevBench (/api/health naming that PID) nor the process handle (same PID, same creation time) may still
see it; either one resets the count. A failed process read is "unknown", never "absent".

How `stop` exits the game: only an owned, identity-verified game, and only when DevBench names its PID and the
frame counter is ADVANCING outside a load (a frozen counter means loading, paused or a console -- DevBench's
health semantics). It never sends the quit command to a game that is loading: it waits up to QUIT_WAIT seconds
for a quit-safe state, then refuses with the session kept (close the game yourself, then `stop` again). With
`--force-hung` it ends the owned game instead (after the same QUIT_WAIT), only when that is proved hung (hung_evidence:
for HUNG_WINDOW seconds (at least HUNG_MIN_SAMPLES readings) DevBench names its
PID while every task queued on the main thread stalls and the frame and
last-task counters stay put; or nothing listens for DevBench and it never answered this session or the game took the
quit command), with the readings saved in the session first; the same applies when the game took the quit command
and then did not exit. Take any diagnostics (stack samples, a dump) before running it. After the
game exits (same robust test), the owned SteamVR helpers are terminated (creation time re-checked on the opened
handle), then `off` runs. Only one `stop` at a time (a finish.lock beside the state file).

Where things are found:
  * Steam: $STEAM_ROOT, else the registry (HKCU\\Software\\Valve\\Steam SteamPath, HKLM ...\\Valve\\Steam InstallPath),
    else the default install folder. SteamVR is looked up in every library listed in
    <Steam>/steamapps/libraryfolders.vdf.
  * The game: $SKYRIM_GAME_ROOT, else skyrim-paths.env, else the folder the toolkit is in (tools/skyrim_paths.py).
  * Backups and the state file: <toolkit>/.claude/backups/vr-headless/ (never shipped), or $VR_HEADLESS_DIR.
  * DevBench: $DEVBENCH_PORT, else Data/SKSE/Plugins/devbench/runtime.json, else 8921 (VR).

The emulator driver (tools/vr-emu-driver/) is never shipped: `python tools/vr-emu-driver/fetch.py` downloads the
official SkyrimVR Devkit v2.0.1 package from its pinned release commit and verifies its hashes. `emu on` (Steam and
SteamVR closed: they hold the driver files) swaps it in for SteamVR's null driver files, backed up and verified the
same way, sets the Devkit's mouse look off in an existing %LOCALAPPDATA%/SkyrimVR Devkit/Actions/controls.txt, and
parks the stock Valve driver_null.dll.sig. `emu off` and `off` restore the emulator's verified publications
and keep independent changes live. `run` can adopt a context on the same queue turn
prepared by `on` + `emu on`, so the background desktop (which needs Steam open) can still use the emulator.

Headless is for pose-independent tests. It is NOT valid for anything that depends on where the head and hands are
(HIGGS, VRIK, PLANCK, hand collision): the null HMD and the emulated controllers are not a person.

Exit: 0 done | 2 refused or failed (with the reason; anything changed has been put back, or the message says the
session is kept) | 3 `off` could not verify a restore (the backups are kept; see the message) | 4 VR is restored but
SkyrimNet's database waits for `off --skyrimnet-db restore|keep` (`off`, `run`).
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import socket
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skyrim_paths  # noqa: E402
import skyrimnet_db_guard  # noqa: E402  (beside this file)
from vr_background_desktop import LaunchIdentityError  # noqa: E402
from vr_test_context import VrTestContext  # noqa: E402

DEFAULT_DIR = skyrim_paths.TOOLKIT_ROOT / ".claude" / "backups" / "vr-headless"
EMU_DIR = Path(__file__).resolve().parent / "vr-emu-driver"
EMU_PACKAGE = EMU_DIR / "build" / "null"
OTHER_DRIVERS = ("vrlink", "oculus", "oculus_legacy", "lighthouse", "htc", "prism")
STEAM_DEFAULTS = ("C:/Program Files (x86)/Steam", "C:/Program Files/Steam", "~/.steam/steam", "~/.local/share/Steam")
OC_PLUGINS = ("OCUnleashedSKSE.dll", "OpenCompositeInput.dll")
GAME_NAMES = ("SkyrimVR", "sksevr_loader")
VR_NAMES = GAME_NAMES + ("vrserver", "vrmonitor", "vrcompositor", "steamvr_room_setup", "vrwebhelper", "vrdashboard",
                         "vrstartup")
STEAM_NAMES = ("steam", "steamwebhelper")
IDENTITY = ("Id", "ProcessName", "Path", "StartTime")
STEAMVR_APPID = "250820"
DB_PENDING = "skyrimnet-db-pending.json"   # a held SkyrimNet database decision; `on` refuses while it exists
GAME_SEEN = "skyrimnet-game-seen.json"    # the last time this session's game was known to run
SEEN_EVERY_S = 30
EXIT_MISSES = 3           # consecutive process reads without the owned game ...
EXIT_WINDOW = 5.0         # ... spanning at least this many seconds, before DevBench and the handle are asked
QUIT_WAIT = 120.0         # how long `stop` waits for a quit-safe (advancing, not loading) game
# `stop --force-hung`: how long the main thread must stay stalled before the game is ended. Three minutes, because a
# load blocks the main thread for a while and the check's own queued task then looks like a waiting task; a door or
# cell load reports no lifecycle event, so the window cannot be chosen by lifecycle (re-review 2026-12-21).
HUNG_WINDOW = 180.0
HUNG_SAMPLE_EVERY = 5.0
HUNG_MIN_SAMPLES = 3         # readings, spanning the whole window: one slow reading must never cover it alone
STARTUP_WAIT = 300           # `launch` waits this long for DevBench at the main menu (VR_HEADLESS_MENU_TIMEOUT_S)
PROBE_TIMEOUT = 10.0      # DevBench gives up on a main-thread task after 5 s (504); more than that is no answer
LOADING_LIFECYCLES = ("preLoadGame",)
IS_WINDOWS = os.name == "nt"


class Refused(Exception):
    pass


class ProcessReadError(Exception):
    """The process list could not be read: unknown, never evidence that a process is gone."""


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def startup_wait() -> int:
    """Seconds to wait for the main menu. A large load order, or shaders that compile first, can need more than the
    default; a value that makes no sense refuses instead of being guessed."""
    text = os.environ.get("VR_HEADLESS_MENU_TIMEOUT_S", "").strip()
    if not text:
        return STARTUP_WAIT
    if not text.isdigit() or not 60 <= int(text) <= 3600:
        raise Refused("VR_HEADLESS_MENU_TIMEOUT_S must be whole seconds from 60 to 3600, not {!r}".format(text))
    return int(text)


def state_dir() -> Path:
    return Path(os.environ["VR_HEADLESS_DIR"]) if os.environ.get("VR_HEADLESS_DIR") else DEFAULT_DIR


# --------------------------------------------------------------------------- discovery

def registry_steam_paths():
    """Steam's install folder as the registry records it (Windows only; [] elsewhere or on any error)."""
    if os.name != "nt":
        return []
    import winreg
    out = []
    for hive, key, value in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")):
        try:
            with winreg.OpenKey(hive, key) as k:
                out.append(str(winreg.QueryValueEx(k, value)[0]))
        except OSError:
            continue
    return out


def steam_root() -> Path:
    if os.environ.get("STEAM_ROOT"):
        return Path(os.environ["STEAM_ROOT"])
    for cand in registry_steam_paths() + [os.path.expanduser(d) for d in STEAM_DEFAULTS]:
        if cand and (Path(cand) / "steamapps").is_dir():
            return Path(cand)
    raise Refused("Steam not found: not in the registry or the default folders. Set STEAM_ROOT to the Steam folder.")


def library_folders(steam: Path):
    """Every Steam library: the Steam folder itself, then each "path" in steamapps/libraryfolders.vdf."""
    libs = [steam]
    vdf = steam / "steamapps" / "libraryfolders.vdf"
    try:
        text = vdf.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return libs
    for m in re.finditer(r'"path"\s+"((?:[^"\\]|\\.)*)"', text):
        p = Path(m.group(1).replace("\\\\", "\\"))
        if p not in libs:
            libs.append(p)
    return libs


def steamvr_folder(steam: Path) -> Path:
    for lib in library_folders(steam):
        d = lib / "steamapps" / "common" / "SteamVR"
        if (d / "bin" / "win64" / "openvr_api.dll").is_file():
            return d
    raise Refused("SteamVR not found in any Steam library ({}). Install SteamVR from Steam first.".format(
        ", ".join(str(x) for x in library_folders(steam))))


def steamvr_running() -> bool:
    """SteamVR or the game is running, or that cannot be told. Under OpenComposite the game runs with no vrserver."""
    if os.name != "nt":
        return False
    try:
        r = subprocess.run(["tasklist", "/NH", "/FO", "CSV"], capture_output=True, text=True, errors="replace", timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return True                     # unknown is never absent: `on` holds until it can tell
    if r.returncode != 0 or not r.stdout.strip():
        return True                     # a tasklist that failed says nothing either
    low = r.stdout.lower()
    return "vrserver.exe" in low or "skyrimvr.exe" in low


def paths():
    game, source = skyrim_paths.game_root()
    if not (game / "SkyrimVR.exe").is_file():
        if (game / "SkyrimSE.exe").is_file():
            raise Refused("this is Skyrim SE/AE ({}): headless mode is for Skyrim VR only -- SE/AE has no OpenVR path to "
                          "redirect.".format(game))
        raise Refused("no SkyrimVR.exe in {} (game folder from {}). Headless mode is for Skyrim VR only; set "
                      "SKYRIM_GAME_ROOT if this is the wrong folder.".format(game, source))
    steam = steam_root()
    vr = steamvr_folder(steam)
    return {"game": game, "steam": steam, "steamvr": vr,
            "live_dll": game / "openvr_api.dll",
            "valve_dll": vr / "bin" / "win64" / "openvr_api.dll",
            "vrsettings": steam / "config" / "steamvr.vrsettings",
            "null_driver": vr / "drivers" / "null" / "bin" / "win64" / "driver_null.dll",
            "vrstartup": vr / "bin" / "win64" / "vrstartup.exe",
            "room_setup": vr / "tools" / "steamvr_room_setup" / "win64" / "steamvr_room_setup.exe",
            "loader": game / "sksevr_loader.exe",
            "plugins": game / "Data" / "SKSE" / "Plugins"}


def is_opencomposite(p: Path) -> bool:
    """OpenComposite's openvr_api.dll names itself in its strings; Valve's never does."""
    try:
        data = p.read_bytes()
    except OSError:
        return False
    return b"OpenComposite" in data or "OpenComposite".encode("utf-16-le") in data


def already_headless(settings: dict) -> bool:
    """A steamvr.vrsettings that already forces/enables the null driver: restoring it would restore headless."""
    return (settings.get("steamvr", {}).get("forcedDriver") == "null" or
            settings.get("driver_null", {}).get("enable") is True)


def devkit_controls() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return Path(base) / "SkyrimVR Devkit" / "Actions" / "controls.txt"


def load_fetch():
    spec = importlib.util.spec_from_file_location("vr_emu_fetch", EMU_DIR / "fetch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------- processes and DevBench (Windows)

def read_processes():
    """The game, SteamVR and Steam processes with Id/ProcessName/Path/StartTime (UTC). [] off Windows.

    A failed read is retried twice (briefly); a persistent failure raises ProcessReadError -- unknown, never
    "the game is gone"."""
    if not IS_WINDOWS:
        return []
    names = ",".join("'{}'".format(n) for n in VR_NAMES + STEAM_NAMES)
    command = ("Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -in @(" + names + ") } | "
               "Select-Object Id,ProcessName,Path,@{Name='StartTime';Expression={$_.StartTime.ToUniversalTime()"
               ".ToString('o')}} | ConvertTo-Json -Compress")
    last = None
    for attempt in range(3):
        try:
            r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], capture_output=True, text=True,
                               check=True, timeout=8,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            value = json.loads(r.stdout) if r.stdout.strip() else []
            # Windows finds them in any spelling (`skyrimvr.exe`); every check here compares with ours.
            known = {n.casefold(): n for n in VR_NAMES + STEAM_NAMES}
            return [dict(row, ProcessName=known.get(row["ProcessName"].casefold(), row["ProcessName"]))
                    for row in (value if isinstance(value, list) else [value])]
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as e:
            last = e
            time.sleep(0.25 * (attempt + 1))
    raise ProcessReadError("the process list could not be read ({}: {})".format(type(last).__name__, last))


def same_process(a: dict, b: dict) -> bool:
    return all(a.get(k) == b.get(k) for k in IDENTITY)


def make_desktop(kind: str, name=None):
    import vr_background_desktop as d
    return (d.CurrentDesktop if kind == "current" else d.BackgroundDesktop)(name)


def process_alive(pid, start) -> bool:
    """Same PID AND creation time; an unreadable handle is unknown, never an exit."""
    if not start:
        raise ProcessReadError("the owned process has no creation time")
    import vr_background_desktop as d
    try:
        return d.process_alive(pid, start)
    except (OSError, ValueError) as e:
        if isinstance(e, PermissionError) or getattr(e, "winerror", None) == 5:
            try:
                generation = d.process_generation_limited(pid)
                if generation is None:
                    return False  # a successful native snapshot proves absence
                created, running = generation
                return running and abs((created - d.parse_start(start)).total_seconds()) <= 0.001
            except (OSError, ValueError, TypeError) as native_error:
                raise ProcessReadError("the owned process native identity could not be read") from native_error
        raise ProcessReadError("the owned process handle could not be read: {}".format(e)) from e


def terminate_verified(pid, start) -> str:
    """"terminated", or "exited" when the recorded process proved it ended by itself first."""
    import vr_background_desktop as d
    return d.terminate_verified(pid, start)


def parent_pid(pid):
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                        "(Get-CimInstance Win32_Process -Filter 'ProcessId = {}').ParentProcessId".format(int(pid))],
                       capture_output=True, text=True, timeout=8,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return int(r.stdout.strip()) if r.stdout.strip().isdigit() else None


def read_process_tree():
    """A creation-time-bound parent census, including non-VR intermediates. Failure proves no ownership."""
    command = ("Get-CimInstance Win32_Process -ErrorAction Stop | Select-Object "
               "@{n='Id';e={$_.ProcessId}},@{n='ParentId';e={$_.ParentProcessId}},"
               "@{n='Path';e={$_.ExecutablePath}},"
               "@{n='StartTime';e={$_.CreationDate.ToUniversalTime().ToString('o')}} | ConvertTo-Json -Compress")
    failure = None
    for _ in range(3):                    # launch load can outlast one read; a refused launch leaves files headless
        try:
            r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], capture_output=True,
                               text=True, check=True, timeout=8,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            value = json.loads(r.stdout)
            # A process that is exiting right now is listed without its path: that row identifies nobody, and it must not
            # hide what a retained launcher handle proves (vrstartup exits while the others start, 2026-12-29).
            return [p for p in (value if isinstance(value, list) else [value]) if p.get("Path")]
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            failure = e
    raise ProcessReadError("process ancestry is unreadable: {}".format(failure)) from failure


def refresh_launch_lifetimes(session, desk):
    """Persist only bounded lifetime facts read from handles retained by this launch."""
    reader = getattr(desk, "launch_lifetime", None)
    if reader is None:
        return
    proofs = session.setdefault("launch_lifetimes", {})
    for key in ("runtime_launch", "steam_launch", "game_launch"):
        if session.get(key):
            try:
                proofs[key] = reader(session[key]["pid"])
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise ProcessReadError("launcher lifetime is unreadable: {}".format(exc)) from exc


def retained_launcher_parent(node, session):
    """A direct child born during a retained launcher's proved lifetime can outlive that launcher."""
    from vr_background_desktop import parse_start
    try:
        created = parse_start(node["StartTime"])
        for key in ("runtime_launch", "game_launch"):  # Steam is readiness only
            launch = session.get(key)
            proof = session.get("launch_lifetimes", {}).get(key)
            if not launch or not proof:
                continue
            if node.get("ParentId") != launch["pid"] or proof["pid"] != launch["pid"]:
                continue
            if Path(proof["executable"]).as_posix().casefold() != Path(launch["executable"]).as_posix().casefold():
                continue
            start = parse_start(launch["start_time"])
            if parse_start(proof["start_time"]) != start:
                continue
            upper = proof["exit_time"] if proof.get("exit_time") is not None else proof["observed_until"]
            if start <= created <= parse_start(upper):
                return True
    except (KeyError, TypeError, ValueError, OSError):
        return False
    return False


def steam_handoff_runtime(x, session, census, desk):
    """Readiness observation only: a concurrent user launch is indistinguishable, so never own it."""
    from vr_background_desktop import parse_start
    try:
        if session["desktop_mode"] != "current" or session.get("preexisting_vr") != []:
            return False
        launch = session.get("steam_launch")
        if not launch or x["ProcessName"] not in VR_NAMES or x["ProcessName"] in GAME_NAMES:
            return False
        path = Path(x["Path"]).as_posix().casefold()
        base = Path(session["steamvr_root"]).as_posix().casefold().rstrip("/")
        if not path.startswith(base + "/") or Path(path).name != x["ProcessName"].casefold() + ".exe":
            return False
        start, created = parse_start(launch["start_time"]), parse_start(x["StartTime"])
        if not start <= created <= parse_start(session["runtime_observed_at"]):
            return False
        current = next((p for p in census if p.get("Id") == x["Id"]), {})
        if Path(current["Path"]).as_posix().casefold() != path or parse_start(current["StartTime"]) != created:
            return False
        return bool(desk.process_on_desktop(x["Id"]))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def proven_process(x, session, census, desk):
    """Require an identity-bound chain, allowing a retained launcher's bounded lifetime at a missing root.

    Previously proved descendants can anchor later helpers, but their generation must still match the census.
    Unseen non-launcher intermediates remain unproved. Steam handoff observations never become owned anchors.
    """
    from vr_background_desktop import parse_start
    def identity(a, b):
        def key(p):
            return (p["Id"], Path(p["Path"]).as_posix().casefold(), parse_start(p["StartTime"]))
        return key(a) == key(b)
    nodes = {p.get("Id"): p for p in census}
    anchors = list(session["processes"])
    for key in ("runtime_launch", "game_launch"):  # no Steam ownership anchor
        child = session.get(key)
        if child:
            anchors.append({"Id": child["pid"], "Path": child.get("executable"),
                            "StartTime": child.get("start_time")})
    try:
        node = nodes.get(x["Id"], {})
        if not identity(node, x):
            return False
        seen = set()
        while node["Id"] not in seen:
            seen.add(node["Id"])
            created = parse_start(node["StartTime"])
            if any(identity(node, a) for a in anchors):
                break
            parent = nodes.get(node.get("ParentId"))
            if parent is None and retained_launcher_parent(node, session):
                break
            if not parent:
                return False
            if created < parse_start(parent["StartTime"]):
                return False
            node = parent
        else:
            return False
        if session["desktop_mode"] == "background" and not desk.process_on_desktop(x["Id"], allow_ancestry_only=True):
            return False
        return True
    except (KeyError, TypeError, ValueError, OSError):
        return False


def devbench_port(game: Path) -> int:
    if os.environ.get("DEVBENCH_PORT", "").isdigit():
        return int(os.environ["DEVBENCH_PORT"])
    try:
        data = json.loads((game / "Data" / "SKSE" / "Plugins" / "devbench" / "runtime.json").read_text(encoding="utf-8"))
        return int(data["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return 8921


def devbench_health(port: int):
    """DevBench's off-thread /api/health, or None when it does not answer."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:{}/api/health".format(port), timeout=3) as r:
            value = json.load(r)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def devbench_quit(port: int):
    request = urllib.request.Request("http://127.0.0.1:{}/api/tool/console".format(port),
                                     data=json.dumps({"action": "exec", "command": "qqq"}).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=8) as r:
        return json.load(r)


def devbench_probe(port: int) -> str:
    """Queue one read-only task on the game's main thread: "ran", "stalled" (DevBench answered 504, or nothing came
    back in time), "absent" (nothing listening) or "error". `ping` cannot be the probe: DevBench answers it from its
    own server thread, so it returns even while the main thread is frozen."""
    request = urllib.request.Request("http://127.0.0.1:{}/api/tool/inspect".format(port),
                                     data=json.dumps({"kind": "state"}).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as r:
            json.load(r)
        return "ran"
    except urllib.error.HTTPError as e:
        return "stalled" if e.code == 504 else "error"
    except urllib.error.URLError as e:
        if isinstance(e.reason, ConnectionRefusedError):
            return "absent"
        return "stalled" if isinstance(e.reason, (socket.timeout, TimeoutError)) else "error"
    except (socket.timeout, TimeoutError):
        return "stalled"
    except (OSError, ValueError):
        return "error"


def still_alive(game: dict, port: int) -> bool:
    """Second opinions after the process list stopped showing the game: DevBench, then the process handle."""
    health = devbench_health(port)
    if health and health.get("pid") == game.get("Id"):
        return True
    return process_alive(game.get("Id"), game.get("StartTime"))


class ExitWatch:
    """Decides, one process read at a time, whether the owned games have robustly exited (module docstring)."""

    def __init__(self, games, port: int):
        self.games, self.port, self.misses, self.first_miss = games, port, 0, None

    def gone(self) -> bool:
        try:
            running = read_processes()
        except ProcessReadError as e:
            print("  process list unreadable ({}); the game counts as still running".format(e), file=sys.stderr)
            return False                                        # unknown is never a miss
        if any(same_process(p, g) for g in self.games for p in running):
            self.misses, self.first_miss = 0, None              # seen: start counting again
            return False
        now = time.monotonic()
        self.misses += 1
        self.first_miss = now if self.first_miss is None else self.first_miss
        if self.misses < EXIT_MISSES or now - self.first_miss < EXIT_WINDOW:
            return False
        try:
            alive = any(still_alive(g, self.port) for g in self.games)
        except ProcessReadError:
            self.misses, self.first_miss = 0, None
            return False
        if alive:
            print("  the process list missed the game, but it is still alive; waiting on", file=sys.stderr)
            self.misses, self.first_miss = 0, None              # the list was wrong
            return False
        return True


def wait_until_exited(games, port: int, deadline=None, tick=None) -> bool:
    """True once every game in `games` is robustly gone; False at `deadline` (None = wait as long as it runs). `tick`
    is called once per check while the game still runs."""
    watch = ExitWatch(games, port)
    while not watch.gone():
        if deadline is not None and time.monotonic() > deadline:
            return False
        if tick:
            tick()
        time.sleep(1)
    return True


def hung_evidence(game: dict, port: int, silence_counts: bool) -> dict:
    """Whether the owned game is provably hung, with the readings that show it. Every HUNG_SAMPLE_EVERY seconds for
    HUNG_WINDOW it re-checks the process and queues a fresh read-only task on the game's main thread. Proved when:
      * DevBench names this PID at every reading, every task stalls (504 or no answer), a task is still waiting, and
        neither the frame counter nor the last-task frame moves; or
      * nothing listens for DevBench at any reading, and SILENCE_COUNTS: DevBench never answered this session (#87),
        or the game took the quit command (DevBench went with the shutdown, the process stayed). DevBench going
        silent in mid-run proves nothing: the game may be fine and the port wrong.
    A frozen frame alone is never enough: loading, a pause or the console freeze it, and then the task still runs.
    At least HUNG_MIN_SAMPLES readings spanning the whole window are needed. The window is long (HUNG_WINDOW) because
    a load can block the main thread for a while, and the check's own queued task would then make it look hung.
    Whether DevBench keeps a 504'd task queued is not measured, so the check fails closed if it does not."""
    evidence = {"game": dict(game), "probes": [], "samples": [], "window_s": HUNG_WINDOW,
                "at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    times = []
    while True:
        try:
            alive = process_alive(game["Id"], game["StartTime"])
        except ProcessReadError as e:                   # unknown is never evidence either way
            return dict(evidence, proved=False, why="the game's process could not be read ({})".format(e))
        if not alive:
            return dict(evidence, proved=False, exited=True, why="the game exited by itself during the check")
        evidence["probes"].append(devbench_probe(port))
        health = devbench_health(port)
        evidence["samples"].append(None if health is None else {k: health.get(k) for k in (
            "pid", "frame", "lastTaskFrame", "pendingTasks", "lastLifecycle")})
        times.append(time.monotonic())
        evidence["span_s"] = times[-1] - times[0]
        if len(times) >= HUNG_MIN_SAMPLES and evidence["span_s"] >= evidence["window_s"]:
            break
        time.sleep(HUNG_SAMPLE_EVERY)
    samples, probes = evidence["samples"], evidence["probes"]

    def result(why):
        return dict(evidence, proved=not why, why=why)
    if all(x is None for x in samples):
        if any(x != "absent" for x in probes):
            return result("DevBench did not answer, but a main-thread task did not show it absent ({})".format(
                ", ".join(sorted(set(probes)))))
        evidence["basis"] = "no DevBench"              # not a measured stall: no orderly exit is possible
        return result("" if silence_counts else "nothing listens for DevBench now, but that does not rule out an "
                      "orderly exit: it answered at startup or the game is still inside its startup window, and the "
                      "game never took the quit command")
    if any(x is None for x in samples):
        return result("DevBench answered only part of the check")
    if any(x.get("pid") != game["Id"] for x in samples):
        return result("DevBench answered for another process")
    if "ran" in probes:          # the next clause refuses this too; this one names why
        return result("the game's main thread still runs tasks (a pause, menu or load)")
    if any(x != "stalled" for x in probes):
        return result("the main-thread task did not show a stalled main thread ({})".format(", ".join(sorted(set(probes)))))
    if len({(x["frame"], x["lastTaskFrame"]) for x in samples}) != 1:
        return result("the frame or last-task counter kept changing")
    if not (samples[-1].get("pendingTasks") or 0) >= 1:
        return result("no task is waiting on the main thread")
    evidence["basis"] = "stalled main thread"
    return result("")


def quit_safe(pid: int, port: int) -> bool:
    """DevBench names this PID, the frame counter advances, and no load is in progress."""
    h1 = devbench_health(port)
    if not h1:
        return False
    time.sleep(1)
    h2 = devbench_health(port)
    if not h2:
        return False
    if any(h.get("pid") != pid for h in (h1, h2)):
        return False                                    # DevBench is answering for some other process
    if h2.get("lastLifecycle") in LOADING_LIFECYCLES:
        return False
    f1, f2 = h1.get("frame"), h2.get("frame")
    return isinstance(f1, int) and isinstance(f2, int) and 0 <= f1 < f2


# --------------------------------------------------------------------------- file plumbing

def replace_atomic_temp(tmp, dst):
    """Retry brief Windows AV/indexer contention; the caller owns and cleans its temporary file."""
    for attempt in range(10):
        try:
            os.replace(tmp, str(dst))
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 9:
                raise
            time.sleep(0.05)


def replace_file(src: Path, dst: Path) -> None:
    """Write dst from src through a temp file beside it and os.replace: never half-written."""
    fd, tmp = tempfile.mkstemp(dir=str(dst.parent), prefix=".vrheadless_")
    os.close(fd)
    try:
        shutil.copyfile(str(src), tmp)
        replace_atomic_temp(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)                        # the tool's own temp file


def write_text_atomic(dst: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(dst.parent), prefix=".vrheadless_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        replace_atomic_temp(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def write_bytes_atomic(dst: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(dst.parent), prefix=".vrheadless_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        replace_atomic_temp(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def backup(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src), str(dst))
    h = sha(src)
    if sha(dst) != h:
        raise Refused("the backup of {} does not match the original; nothing was changed".format(src))
    return h


def set_aside(live: Path, folder: Path) -> None:
    """Take a file out of play by MOVING it into the run's backup folder (never deleting it)."""
    folder.mkdir(parents=True, exist_ok=True)
    # shutil.move: the backup folder can be on another drive, where os.replace cannot go.
    shutil.move(str(live), str(folder / "{}-{}".format(datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f"),
                                                       live.name)))


def mouse_look_off(data: bytes) -> bytes:
    """The Devkit controls file with `mouse_enabled 0`, every other line and its line ending kept."""
    lines = data.splitlines(keepends=True)
    found = False
    for i, line in enumerate(lines):
        if line.split()[:1] == [b"mouse_enabled"]:      # the key itself, not mouse_enabled_x
            lines[i] = b"mouse_enabled 0" + (b"\r\n" if line.endswith(b"\r\n") else b"\n")
            found = True
    if not found:
        lines.append((b"" if not lines or lines[-1].endswith(b"\n") else b"\n") + b"mouse_enabled 0\n")
    return b"".join(lines)


def headless_settings(text: str) -> str:
    d = json.loads(text)
    d["driver_null"] = {"enable": True, "id": "Null Driver", "windowWidth": 1920, "windowHeight": 1080,
                        "renderWidth": 1920, "renderHeight": 1080, "secondsFromVsyncToPhotons": 0.01111,
                        "displayFrequency": 90}
    sv = d.setdefault("steamvr", {})
    sv["requireHmd"] = False
    sv["forcedDriver"] = "null"
    # Exactly one driver: with every driver active, another driver's watchdog has killed vrserver mid-session,
    # taking the game with it and leaving no crash dump.
    sv["activateMultipleDrivers"] = False
    for drv in OTHER_DRIVERS:
        d.setdefault("driver_" + drv, {})["enable"] = False
    d.setdefault("power", {})["pauseCompositorOnStandby"] = False
    return json.dumps(d, indent=3) + "\n"


# --------------------------------------------------------------------------- state

def load_state():
    p = state_dir() / "state.json"
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(state) -> None:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    write_text_atomic(d / "state.json", json.dumps(state, indent=2) + "\n")


def clear_state() -> None:
    """Close the run: state.json is renamed to a dated state-closed-*.json beside it, never deleted (it was written
    by an EARLIER run, so the user's Recycle Bin rule covers it; review L5 F4). Only state.json is ever read."""
    p = state_dir() / "state.json"
    if p.exists():
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        os.replace(str(p), str(p.with_name("state-closed-{}.json".format(stamp))))


def emu_entries(st) -> list:
    emu = st.get("emu") or []
    return [emu] if isinstance(emu, dict) else list(emu)       # a pre-4.0 state recorded one entry


_BUILDID = re.compile(r'"buildid"\s+"(\d+)"')


def steamvr_build(steamvr: Path):
    """SteamVR's Steam build id (its appmanifest_250820.acf), or None when it cannot be read."""
    try:
        m = _BUILDID.search((steamvr.parents[1] / "appmanifest_250820.acf").read_text(encoding="utf-8",
                                                                                     errors="replace"))
    except (OSError, IndexError):
        return None
    return m.group(1) if m else None


def steamvr_updated(st) -> frozenset:
    """The emulator-swapped null-driver files to leave as they are because SteamVR itself was updated during the
    session (release review of f3ae63a: a changed file alone is no evidence of an update). Empty unless the build id
    recorded at `emu on` and the one now are both readable and differ."""
    before = st.get("emu_steamvr_build")
    if not before:
        return frozenset()                         # no `emu on` build recorded: nothing to compare (review F7)
    try:
        now = steamvr_build(paths()["steamvr"])
    except (Refused, OSError, ValueError):
        now = None                                 # "no update" is the safe answer; `off` must still restore
    if not now or before == now:
        return frozenset()
    return frozenset(e["path"] for e in emu_entries(st) if not e.get("controls"))


def restore_entries(entries, steamvr_update=frozenset()) -> list:
    """Reconcile older records that predate file publication evidence."""
    problems = []
    for e in entries:
        live, bak, want = Path(e["path"]), Path(e["backup"]), e["sha256"]
        try:
            current = sha(live) if live.is_file() else None
            if current == want:
                continue
            if current is not None and current != e.get("applied_sha256") and e["path"] in steamvr_update and (
                    e.get("applied_sha256") is not None or e.get("set_aside")):
                print("  {} was updated by SteamVR during the session (its build changed); the new version stays "
                      "(the pre-session copy is kept at {})".format(live, bak))
                continue
            problems.append("{}: this older session cannot prove publication identity; the live path stays "
                            "as-is and the ordinary reference is {}".format(live, bak))
        except OSError as ex:
            problems.append("{}: {} (is a program holding it? Close SteamVR/Steam and run off again)".format(live, ex))
    return problems


def require_context_turn(owner, *, cold=False):
    import shared_claims as sc

    # The pinned ledger when this machine has a pin, otherwise the queue's own resolved ledger: a pin is optional, and
    # without one every user's `on`/`run` used to refuse (4.5.0 review B1).
    ledger, _ = launch_ledger(owner)
    if not owner:
        raise Refused("a VR test context needs an owner and a turn in the launch queue (--queue --owner NAME)")
    book = sc.Ledger(ledger)
    # The turn's identity, not its process: the run reconfirmed after `--hold` rebinds the turn to its own pid
    # (shared_claims.rebind_turn), and a context recorded by `on` under the waiting process must still match it.
    # A re-queue gets a new claimed_at, so it is still a different turn (round-2 re-review).
    keys = ("owner", "kind", "claimed_at", "reason")
    details = [book.details(slot) or {} for slot in sc.SLOTS]
    turns = [{key: row.get(key) for key in keys} for row in details]
    # The file-level check is deliberate: this is the owner verifying its OWN turn, and a row another tool may have
    # rewritten still has to match the turn's identity below. The per-row mark protects against OTHER sessions.
    if (not book.trusted() or any(book.value.get(slot) != owner for slot in sc.SLOTS)
            or turns[0] != turns[1] or turns[0]["owner"] != owner or turns[0]["kind"] != "process"
            or not str(turns[0]["reason"]).startswith("queued launch:")):
        raise Refused("the VR test needs both slots from the same verified queue turn")
    if cold and steamvr_running():
        raise Refused("VR test files may only be staged or restored while the game and SteamVR are idle")
    return turns[0]


def open_context(st, key):
    record = st.get(key)
    if record is None:
        raise Refused("the VR test needs a prepared shared context; finish this state with `off` first")
    return VrTestContext(state_dir(), record)


def restore_authority(context, owner):
    """The turn check for putting a VR context back. Normally the run's own recorded queue turn. When that turn is gone
    (a hard-killed run whose turn was released, a re-queue under the same owner, an adopted `on` state), the run's own
    journal may still be restored while no OTHER owner holds a slot and the game and SteamVR are idle: no other test
    can be using these files then, and the journal keeps anyone's independent edits (4.5.0 review B2: otherwise the
    headset stays on the null driver for good)."""
    recorded = context.journal.read("queue-turn")

    def authority():
        try:
            turn = require_context_turn(owner, cold=True)
            if turn == recorded:
                return turn
            # The same owner holds a DIFFERENT turn now (re-queued, or adopted an older `on`): restore under the same
            # idle / no-other-owner conditions as a lost turn (4.5.0 re-review N5).
            lost = Refused("the run's queue turn changed")
        except Refused as error:
            lost = error
        import shared_claims as sc
        ledger, configured = launch_ledger()
        book = sc.Ledger(ledger)
        foreign = sorted({book.value.get(slot) for slot in sc.SLOTS} - {None, owner}) + (
            [] if configured else sc.older_claims(except_for=owner))
        if foreign:
            raise Refused("{}; another owner ({}) holds a slot now, so this run's files are not restored under "
                          "it. Run `off` again once that turn ends".format(lost, ", ".join(foreign)))
        if steamvr_running():
            raise Refused("VR test files may only be restored while the game and SteamVR are idle")
        return recorded
    return authority


def context_entries(context):
    return [{"path": row["path"], "backup": str(context.journal.entry(Path(row["path"]), "original")),
             "sha256": row["ordinary"], "applied_sha256": row["temporary"], "park": row["temporary"] is None}
            for row in context.record["changes"]]


def restore_context(st, key, entries):
    if key not in st:
        return restore_entries(entries, steamvr_updated(st))
    context = open_context(st, key)
    owner = context.record["owner"]
    result = context.restore(restore_authority(context, owner))
    if result["preserved"]:
        print("  kept independent changes live: " + ", ".join(result["preserved"]))
    kept = steamvr_kept(st, context, result["conflicts"]) if key == "emu_context" else []
    if kept:
        context.journal.record("steamvr-update", {"before": st.get("emu_steamvr_build"), "kept": kept})
        st.setdefault("steamvr_kept", []).extend(kept)
        print("  kept SteamVR's own update of: " + ", ".join(kept))
    return [f"{path}: {reason}" for path, reason in result["conflicts"].items() if path not in kept]


def steamvr_kept(st, context, conflicts) -> list:
    """The emulator files whose restore clash is SteamVR's own update, kept as in 4.3.2 so `off` finishes instead of
    holding the turn (user 2026-12-10). All of it must hold, or the clash stays a failed restore:
    SteamVR's build id changed since `emu on` (a changed file alone is no evidence, review of f3ae63a); `emu on` tagged
    the file as SteamVR's (never the Devkit controls file); the journal proves the test's swap happened; and the live
    file is neither the test's version nor the original."""
    if not steamvr_updated(st):
        return []
    steamvr = {e["path"] for e in emu_entries(st) if e.get("steamvr")}
    rows = {str(target): hashes for target, hashes in context.journal.rows.items()}
    kept = []
    for path in conflicts:
        if path not in steamvr or path not in rows:
            continue
        if not context.journal.entry(Path(path), "publication").exists():
            continue                               # no proof the swap happened: an interrupted or foreign write
        if context.journal.entry(Path(path), "restore-from").exists():
            continue                               # a restore of it had started writing: a torn file, not an update
        try:
            live, _ = context.backend.capture(Path(path))
        except (OSError, ValueError):
            continue
        if live is None or live.get("sha256") in rows[path]:
            continue                               # gone, or still the test's/original bytes: not an update
        kept.append(path)
    return sorted(kept)


def owned_running(st) -> list:
    """Observed VR processes or live owned backstops. Foreign processes block restore without gaining ownership."""
    owned = ((st.get("session") or {}).get("processes") or []) + \
            ((st.get("session") or {}).get("observed_runtime") or [])
    running = read_processes()
    listed = [p for p in running if p["ProcessName"] in VR_NAMES]
    if listed:
        return listed
    port = (st.get("session") or {}).get("port", 8921)
    return [o for o in owned if still_alive(o, port)]


# --------------------------------------------------------------------------- SkyrimNet database
# A test game loads a copy of a real save, and SkyrimNet opens the database for that save's ID, so a test can add or
# delete the player's memories. `on` backs SkyrimNet's database folder up before anything changes, and `off` puts it
# back once the game has exited. Without SkyrimNet nothing here runs. The files are copied, never opened by SQLite,
# and only while the game is closed (skyrimnet_db_guard.py).

def game_idle() -> None:
    """Raise while the game or its loader runs: SkyrimNet's database is never copied or replaced beside the game."""
    running = sorted({x["ProcessName"] for x in read_processes() if x["ProcessName"] in GAME_NAMES})
    if running:
        raise Refused("{} is running; SkyrimNet's database is only copied or put back while the game is "
                      "closed".format(", ".join(running)))


def note_game_seen(since) -> None:
    """Record that this session's game ran until now (read back by game_last_seen). Never raises: a missed sighting
    only makes a later hold stricter, and must not stop a healthy test."""
    try:
        write_text_atomic(state_dir() / GAME_SEEN, json.dumps({"since": since, "at": time.time()}) + "\n")
    except OSError:
        pass


def game_last_seen(st) -> float:
    """The latest time this session's game is known to have run: a sighting while `run` waited, an exit `run` or
    `stop` saw, or (neither) the backup itself. An unreadable or foreign sighting counts as none: the stricter answer."""
    times = [st["skyrimnet_db"]["taken_at"]]
    try:
        seen = json.loads((state_dir() / GAME_SEEN).read_text(encoding="utf-8"))
        if seen.get("since") == st.get("since"):
            times.append(seen.get("at"))
    except (OSError, ValueError, AttributeError):
        pass
    return max(t for t in times if isinstance(t, (int, float)))


def session_intact(st) -> bool:
    """True while every file `on` changed still holds what `on` wrote, so normal VR play was impossible since then and
    whatever changed SkyrimNet's database was the test. SteamVR rewrites steamvr.vrsettings when it exits, so after a
    run this is usually False, and the game sightings decide instead. Release review of 1e0285e: only when `on`
    replaced the game's openvr_api.dll (OpenComposite) and that swap is still in place. Without that swap (VR not
    reached through the game's own OpenComposite, e.g. a machine-wide runtime) the settings file alone does not stop
    normal play, so this is False."""
    checked, swapped = 0, False
    for e in st.get("files", []):
        if e.get("applied_sha256") is None:
            continue
        live = Path(e["path"])
        if (sha(live) if live.is_file() else None) != e["applied_sha256"]:
            return False
        checked += 1
        swapped = swapped or live.name.lower() == "openvr_api.dll"
    return checked > 0 and swapped


def db_pending():
    try:
        return json.loads((state_dir() / DB_PENDING).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _db_state_or_none(record):
    """The database folder's current hashes, read only while the game is closed; None when that cannot be done (a
    later decision then refuses once, the stricter answer)."""
    try:
        game_idle()
        return skyrimnet_db_guard.state(record)
    except (Refused, ProcessReadError, OSError):
        return None


def _write_db_pending(st, reason, restoring):
    write_text_atomic(state_dir() / DB_PENDING, json.dumps(
        {"since": st.get("since"), "record": st["skyrimnet_db"], "reason": reason, "restoring": bool(restoring),
         "state": _db_state_or_none(st["skyrimnet_db"])}, indent=2) + "\n")


def _stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def skyrimnet_db_step(st, choice=None):
    """Put SkyrimNet's database back, or keep it on the user's answer. Runs BEFORE the VR files go back, while
    session_intact can still vouch for the test; VR is restored whatever happens here. A late change it cannot
    attribute to the test (Held), or any failure, becomes a pending decision: `on` refuses until the user answers."""
    db = st.get("skyrimnet_db")
    cached = st.get("skyrimnet_db_result")
    if cached and cached.get("held") and choice:
        # Release review: an earlier `off` held the database and then could not restore the VR files, so the session
        # is still open; the user's answer now goes to the pending decision instead of being ignored.
        try:
            if not db_pending():
                return cached
            result = decide_pending_db(choice)
        except Exception as e:  # silent-ok: reported as a held result
            # A result, never a raise: the VR files are restored whatever happens here (reviews of d42c0eb and
            # d4d614a: a pending file of the wrong shape). The decision stays pending.
            return {"held": True, "reason": "the answer was not applied ({}: {})".format(type(e).__name__, e)}
        st["skyrimnet_db_result"] = result
        try:
            save_state(st)
        except Exception as e:  # silent-ok: reported below; VR is restored whatever happens here
            # The answer WAS applied (the pending file is moved aside); only this session's record could not be updated.
            print("note: the answer was applied, but the session state could not be updated ({})".format(e),
                  file=sys.stderr)
        return result
    if not db or "skyrimnet_db_result" in st:
        return cached
    # Test scenes kept this way became memories in a real playthrough (2026-12-22). `keep` answers a held restore only,
    # when the user's own play may be in the files.
    keep_refused = choice == "keep"
    kept = state_dir() / st["since"] / ("skyrimnet-db-after-" + _stamp())

    def mark():
        st["skyrimnet_db_restoring"] = True
        save_state(st)
    try:
        result = skyrimnet_db_guard.restore(db, kept, game_idle, last_seen=game_last_seen(st),
                                            force=(choice == "restore"), session_intact=session_intact(st),
                                            on_first_change=mark)
    except skyrimnet_db_guard.Held as held:
        result = {"held": True, "reason": str(held), "late": held.late}
        _write_db_pending(st, str(held), st.get("skyrimnet_db_restoring"))
    except (Refused, ProcessReadError, OSError, RuntimeError) as e:
        reason = "SkyrimNet's database was not put back ({}: {})".format(type(e).__name__, e)
        result = {"held": True, "failed": True, "reason": reason}
        _write_db_pending(st, reason, st.get("skyrimnet_db_restoring"))
    if keep_refused:
        result["keep_refused"] = True
    st.pop("skyrimnet_db_restoring", None)
    st["skyrimnet_db_result"] = result
    save_state(st)
    return result


def _check_record(record):
    """A pending record may only name this install's SkyrimNet folder and this tool's own backup store."""
    if Path(record["folder"]).resolve() != (paths()["game"] / skyrimnet_db_guard.DB_DIR).resolve():
        raise Refused("the pending SkyrimNet decision names another folder: {}".format(record["folder"]))
    for group in record.get("more", []):
        if (group["label"] not in {label for label, _ in skyrimnet_db_guard.ADDON_DIRS} or Path(group["folder"]).resolve()
                != (paths()["game"] / skyrimnet_db_guard.PLUGINS_DIR / group["label"]).resolve()):
            raise Refused("the pending SkyrimNet decision names another folder: {}".format(group["folder"]))
    store = Path(record["store"]).resolve()
    if store != (state_dir() / "skyrimnet-db-store").resolve():
        raise Refused("the pending SkyrimNet decision names another backup store: {}".format(record["store"]))


def decide_pending_db(choice):
    """Apply the user's answer to a held database (`off --skyrimnet-db keep|restore` with no session open)."""
    pending = db_pending()
    if not pending:
        if choice:
            raise Refused("no SkyrimNet database decision is pending")
        return None
    if not choice:
        return {"held": True, "reason": pending["reason"]}
    record = pending["record"]
    _check_record(record)
    kept = state_dir() / ("skyrimnet-db-decision-" + _stamp())
    if choice == "keep":
        if pending.get("restoring"):
            raise Refused("an earlier restore of SkyrimNet's database was interrupted, so its files may not belong "
                          "together; run `off --skyrimnet-db restore` again")
        result = skyrimnet_db_guard.keep(record, kept, game_idle)
    else:
        game_idle()
        now = skyrimnet_db_guard.state(record)
        if now != pending.get("state"):
            old = pending.get("state") or {}
            since = sorted(n for n in set(now) | set(old) if now.get(n) != old.get(n))
            reason = ("SkyrimNet's database changed after the hold was reported ({}), so restoring the pre-run copy "
                      "would also undo that newer play. Run the same command again to restore anyway, or "
                      "`off --skyrimnet-db keep` to keep it as it is.".format(", ".join(since) or "unknown"))
            write_text_atomic(state_dir() / DB_PENDING, json.dumps(dict(pending, reason=reason, state=now),
                                                                   indent=2) + "\n")
            raise Refused(reason)

        def mark():
            write_text_atomic(state_dir() / DB_PENDING, json.dumps(dict(pending, restoring=True), indent=2) + "\n")
        try:
            result = skyrimnet_db_guard.restore(record, kept, game_idle, force=True, on_first_change=mark)
        except Exception:
            # Partway or not at all: record what the folder holds now, so a retry still notices later play.
            after = db_pending() or pending
            try:
                write_text_atomic(state_dir() / DB_PENDING, json.dumps(
                    dict(after, state=_db_state_or_none(record)), indent=2) + "\n")
            except OSError:
                pass  # silent-ok: the old state stays, the stricter answer
            raise
    decided = state_dir() / ("skyrimnet-db-decided-" + _stamp() + ".json")
    write_text_atomic(decided, json.dumps(dict(pending, choice=choice, result=result), indent=2) + "\n")
    os.replace(str(state_dir() / DB_PENDING), str(decided.with_suffix(".pending.json")))   # kept, never deleted
    return {"choice": choice, "result": result}


def report_db(result, vr_is_back=True) -> int:
    """Print what happened to SkyrimNet's database; 4 when a decision is waiting for the user, else 0."""
    if not result:
        return 0
    if result.get("keep_refused"):
        print("`--skyrimnet-db keep` was not followed: a test never keeps what it wrote to SkyrimNet. It answers only a "
              "restore that is held because your own play may be in the files.", file=sys.stderr)
    if result.get("held"):
        print("SKYRIMNET DATABASE NOT RESTORED: {}\n{}Decide with `vr-headless off "
              "--skyrimnet-db restore` (put the pre-run copy back) or `--skyrimnet-db keep` (keep it as it is); "
              "`on` refuses until then.".format(result["reason"], "VR is back to normal. " if vr_is_back else ""), file=sys.stderr)
        return 4
    if result.get("unchanged"):
        print("SkyrimNet database: unchanged by the run")
    elif result.get("kept_current"):
        print("SkyrimNet database: kept as it is (a copy of what differs from the pre-run backup is in {})".format(
            result.get("copy")))
    elif result.get("restored"):
        for name in result.get("changed", []):
            if skyrimnet_db_guard._settings(name):
                kept = Path(result["kept"]) / name
                print("RESET: {} {}".format(name, "changed during the run and was put back to its version from before. The "
                      "version the run left (including any edit made to it during the run) is kept at {}".format(kept)
                      if kept.is_file() else "was gone after the run and was put back"), file=sys.stderr)
        print("SkyrimNet database: pre-run copy put back ({}); what the run left is kept in {}".format(
            ", ".join(result.get("changed", []) + result.get("moved_aside", [])), result.get("kept")))
    elif result.get("result"):
        return report_db(result["result"], vr_is_back)
    return 0


# --------------------------------------------------------------------------- commands

def turn_originals(owner) -> dict:
    """{path: the copy OWNER's queue turn made of it, or None when it did not exist} for the files the turn lists
    (`--test-file`, `--game-file`). {} once they have been put back."""
    if not owner:
        return {}
    import shared_claims
    path = str(shared_claims.write_ledger_path(owner=owner))
    try:
        held = shared_claims.test_files(owner, path=path)
        if held is None or held["restored"]:
            return {}
        context = shared_claims._owned_context(owner, path)
        return {row["path"]: None if row["original"] is None else context._journal(index, "original", row["original"])
                for index, row in enumerate(context.manifest()["files"])}
    except (OSError, ValueError, shared_claims.Refused) as e:
        raise Refused("the files of {}'s turn cannot be read ({}); not starting".format(owner, e))


def cmd_on(force=False, park=False) -> int:
    p = paths()
    st = load_state()
    if st and st.get("emu_recovery_pending"):
        raise Refused("emulator recovery is incomplete; run `off` to retry the retained backup first")
    if st and st.get("mode") == "on":
        print("already headless (since {}); `off` restores normal VR".format(st.get("since")))
        return 0
    if st:
        raise Refused("a state file from an unfinished run exists ({}): run `off` first".format(state_dir() / "state.json"))
    if db_pending():
        raise Refused("SkyrimNet's database from an earlier run is waiting for your decision ({}): run `off "
                      "--skyrimnet-db restore` or `off --skyrimnet-db keep` first".format(state_dir() / DB_PENDING))
    for k in ("live_dll", "valve_dll", "vrsettings", "null_driver"):
        if not p[k].is_file():
            raise Refused("{} not found: {}".format(k.replace("_", " "), p[k]))
    owner = CLAIM_OWNER
    def authority():
        return require_context_turn(owner, cold=True)

    authority()
    if already_headless(json.loads(p["vrsettings"].read_text(encoding="utf-8"))):
        raise Refused("{} already forces or enables the null driver, so `off` would restore a headless setup. Put "
                      "SteamVR back on your headset's driver first (SteamVR settings, or remove the driver_null / "
                      "forcedDriver entries), then run `on`.".format(p["vrsettings"]))
    # Before any change: a test game can add or delete the player's SkyrimNet memories. A failed backup, or a game
    # that is running, raises here, so nothing starts. None when SkyrimNet is not installed.
    skyrimnet_db = skyrimnet_db_guard.take(p["game"], state_dir() / "skyrimnet-db-store", game_idle,
                                           originals=turn_originals(owner))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    swap = is_opencomposite(p["live_dll"])
    controls = devkit_controls()
    def settings(data, _captured):
        text = data.decode("utf-8")
        if already_headless(json.loads(text)):
            raise Refused("SteamVR settings changed to headless before context capture")
        return headless_settings(text).encode("utf-8")

    operations = {p["vrsettings"]: settings}
    if controls.is_file():
        operations[controls] = lambda data, _captured: mouse_look_off(data)
    if swap:
        operations[p["live_dll"]] = lambda _data, captured: captured[p["valve_dll"]]
    for name in (OC_PLUGINS if park else ()):
        plugin = p["plugins"] / name
        if plugin.is_file():
            operations[plugin] = lambda _data, _captured: None
    watched = (p["vrsettings"], p["live_dll"], p["valve_dll"], controls)
    # SteamVR rewrites its settings when it starts and exits: the run's own change, reset afterwards (review B3).
    context, baseline, payloads = VrTestContext.capture(state_dir(), owner, operations, watched, authority,
                                                        reset=(p["vrsettings"],))
    entries = context_entries(context)
    state = {"mode": "backed-up", "since": stamp, "game": str(p["game"]), "swapped_dll": swap, "files": entries,
             "test_context": context.record}
    if skyrimnet_db:
        state["skyrimnet_db"] = skyrimnet_db
    # Before the first change, not only when a run ends badly: a hard-killed run never reaches its own cleanup, and
    # without this mark another session could release its turn as stale while VR stays headless (4.5.0 review B2).
    # The mark lapses by itself once `off` closes state.json.
    import shared_claims
    shared_claims.mark_restore_pending(owner, state_dir() / "state.json", path=str(launch_ledger(owner)[0]))
    save_state(state)                              # recorded BEFORE the first change
    try:
        context.publish(baseline, payloads, authority)
        print("  steamvr.vrsettings: null driver enabled ({})".format(p["vrsettings"]))
        if swap:
            print("  openvr_api.dll: OpenComposite replaced by SteamVR's ({})".format(p["valve_dll"]))
        else:
            print("  openvr_api.dll: not OpenComposite; left alone")
        for e in entries:
            if e.get("park"):
                print("  parked for the session: {}".format(e["path"]))
        if not park and any((p["plugins"] / n).is_file() for n in OC_PLUGINS):
            print("  note: OpenComposite SKSE plugins are installed; --park takes them out of play for the session")
    except (OSError, ValueError) as e:
        problems = restore_context(state, "test_context", entries)
        if problems:
            print("ERROR: `on` failed ({}) and the restore did not verify:".format(e), file=sys.stderr)
            for pr in problems:
                print("  " + pr, file=sys.stderr)
            return 3
        clear_state()
        raise Refused("`on` failed ({}); every file was restored and verified, nothing is changed".format(e))
    state["mode"] = "on"
    save_state(state)
    print("HEADLESS ON. `run`/`launch` verify this queue turn's test context. `off` restores its publications.")
    if skyrimnet_db:
        print("  SkyrimNet database backed up ({} file(s)); `off` puts it back".format(len(skyrimnet_db["files"])))
    return 0


def closed_by_the_user(problems, st=None) -> int:
    """`off --give-up`: end a headless session whose restoration can never finish, on the user's word. Nothing more is
    changed; what stays wrong is named, with where the originals are. Returns 0, as shared_claims.restore --give-up does."""
    state = state_dir() / "state.json"
    if st is None:                          # not readable: kept under another name, so that `on` works again
        aside = state.with_name("state-closed-{}.json".format(datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")))
        os.rename(str(state), str(aside))   # refuses an existing name on Windows, where this runs
        print("The record of this session could not be read and is kept as {}.".format(aside))
        runs = sorted((p for p in (state_dir() / "test-context-runs").glob("*/manifest.json")), key=lambda p: p.stat().st_mtime)
        if runs:
            print("The newest test's list of changed files, and their originals, are in {}".format(runs[-1].parent))
        print("SkyrimNet's database was NOT put back: what the test made there stays in the playthrough. The copies from before each test "
              "are in {}".format(state_dir() / "skyrimnet-db-store"))
    else:
        st["given_up"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "problems": problems}
        save_state(st)
        clear_state()
        kept = [str(state_dir() / "test-context-runs" / st[key]["run"]) for key in ("test_context", "emu_context") if st.get(key)]
        print("The originals stay where they are{}.".format(": " + ", ".join(kept) if kept else ""))
    print("HEADLESS GIVEN UP on the user's word. These were not put back:")
    for problem in problems or ["unknown: see above"]:
        print("  " + problem)
    print("Before you play: SteamVR may still use the test driver (SteamVR settings, or its steamvr.vrsettings), openvr_api.dll in the game "
          "folder may be SteamVR's instead of OpenComposite's, and parked OpenComposite plugins may be missing from Data/SKSE/Plugins. "
          "Put the copies named above back by hand.")
    return 0


def refuse_while_others_work(why) -> None:
    """Without a usable record nobody can tell whose session it was: it could be the one a run prepares or restores this moment,
    also a run of the same owner. So it is set aside only while no game and no SteamVR runs and both slots are free."""
    try:
        running = sorted({x["ProcessName"] for x in read_processes() if x["ProcessName"] in VR_NAMES})
    except ProcessReadError as error:
        raise Refused("{}; and whether a game or SteamVR still runs cannot be told ({}), so nothing is given up".format(why, error))
    if running:
        raise Refused("{}; {} still run(s), and whose cannot be told. Close them first".format(why, ", ".join(running)))
    import shared_claims as sc
    try:
        ledger, configured = launch_ledger()
        if configured and not ledger.exists():
            raise ValueError("the configured ledger {} does not exist".format(ledger))
        value = sc.Ledger(ledger).value
        holders = ["{} = {!r}".format(slot, value.get(slot)) for slot in sc.SLOTS if value.get(slot) is not None]
        holders += [] if configured else list(sc.older_claims())
    except (Refused, sc.Refused, sc.Unknown, OSError, ValueError) as error:
        raise Refused("{}; and who holds the launch queue's slots cannot be told ({}), so nothing is given up".format(why, error))
    if holders:
        raise Refused("{}; the launch queue is held ({}), and the record could be that run's. When that run has ended, its owner frees "
                      "the slots first, on the user's word: `python tools/shared_claims.py release SLOT --owner NAME --give-up`".format(
                          why, ", ".join(holders)))


def unusable(st) -> str:
    """Why this record cannot end a session, or "". Every `on` wrote at least SteamVR's settings into `files`, with the copy."""
    if not isinstance(st, dict) or st.get("mode") not in ("on", "backed-up") or not isinstance(st.get("since"), str):
        return "it names no session"
    files = st.get("files")
    if not isinstance(files, list) or not files or not all(
            isinstance(e, dict) and "sha256" in e and all(e.get(key) and isinstance(e[key], str) for key in ("path", "backup")) for e in files):
        return "it does not say which files were changed"
    return ""


def cmd_off(skyrimnet_db=None, give_up=False) -> int:
    """GIVE_UP, only on the user's word: after an ordinary `off` that cannot finish, close the session all the same and say
    what was not put back. skyrimnet_db: None (restore SkyrimNet's database; held for the user when it may hold their own play), or the
    user's answer to a hold: "restore" (put the pre-run copy back) or "keep" (keep it as it is)."""
    if skyrimnet_db not in (None, "restore", "keep"):
        raise Refused("--skyrimnet-db takes restore or keep")
    try:
        st = load_state()
        if (state_dir() / "state.json").exists() and unusable(st):
            raise ValueError(unusable(st))
    except (OSError, ValueError) as e:
        why = "the record of this session, {}, cannot be used ({})".format(state_dir() / "state.json", e)
        if not give_up:
            raise Refused(why + ". Only on the user's word, when it stays so: `off --give-up`")
        refuse_while_others_work(why)
        try:
            waiting = report_db(decide_pending_db(None), vr_is_back=False)        # a decision about SkyrimNet stays the user's
        except (Refused, OSError, ValueError) as error:
            print("SkyrimNet's database: {}".format(error), file=sys.stderr)
            waiting = 4
        return closed_by_the_user([why]) or waiting
    if not st:
        decision = decide_pending_db(skyrimnet_db)
        if decision is None:
            print("nothing to restore: no headless state is recorded ({})".format(state_dir() / "state.json"))
        return report_db(decision)
    try:
        alive = owned_running(st)
    except ProcessReadError as e:
        raise Refused("{}; cannot tell whether the session's game or SteamVR still runs, so nothing is restored. Try "
                      "again, or use `stop`".format(e))
    if alive:
        session = st.get("session") or {}
        owned = session.get("processes") or []
        observed = [x for x in alive if any(same_process(x, o) for o in session.get("observed_runtime", []))]
        foreign = [x for x in alive if x not in observed and not any(same_process(x, o) for o in owned)]
        if observed or foreign:
            names = lambda xs: ", ".join("{} (PID {})".format(x["ProcessName"], x["Id"]) for x in xs)
            steps = []
            if observed:
                steps.append("Close observed-only SteamVR processes yourself: " + names(observed))
            if foreign:
                steps.append("Close unowned VR processes yourself: " + names(foreign))
            if any(any(same_process(x, o) for o in owned) for x in alive):
                steps.append("use `stop` for the remaining owned processes")
            raise Refused("; ".join(steps) + "; then run `off`. Headless files and state are kept; "
                          "`stop` cannot terminate observed-only or unowned processes")
        raise Refused("the session's {} still running; restoring files under it would break it. Use `stop` (or close "
                      "them), then `off`".format(", ".join(sorted({x["ProcessName"] for x in alive})) + " is"))
    db_result = skyrimnet_db_step(st, skyrimnet_db)
    entries = list(st.get("files", [])) + emu_entries(st)
    if "test_context" in st:
        problems = restore_context(st, "test_context", st.get("files", []))
        if emu_entries(st):
            problems.extend(restore_context(st, "emu_context", emu_entries(st)))
    else:
        problems = restore_entries(entries, steamvr_updated(st))
    if problems:
        print("ERROR: restore did not verify; the state file and backups are kept:", file=sys.stderr)
        for pr in problems:
            print("  " + pr, file=sys.stderr)
        if give_up:
            waiting = report_db(db_result, vr_is_back=False)          # a decision about SkyrimNet stays the user's
            return closed_by_the_user(problems, st) or waiting
        print("  If it can never finish: `off --give-up`, only on the user's word", file=sys.stderr)
        return 3
    clear_state()
    kept = st.get("steamvr_kept") or []
    print("HEADLESS OFF. {} file(s) restored, every hash verified (steamvr.vrsettings, openvr_api.dll{}{}){}.".format(
        len(entries) - len(kept), ", parked plugins" if any(e.get("park") for e in entries) else "",
        ", the emulator swap" if emu_entries(st) else "",
        "; {} of SteamVR's own updated file(s) kept".format(len(kept)) if kept else ""))
    return report_db(db_result)


def emu_package():
    """{relative path: fetched file} for a fetched package whose DLL is the pinned build; Refused otherwise."""
    fetch = load_fetch()
    files = {rel: EMU_PACKAGE.joinpath(*rel.split("/")) for rel in fetch.SWAPPED}
    missing = [str(f) for f in files.values() if not f.is_file()]
    if missing:
        raise Refused("the emulator driver is not fetched ({}). Fetch it first: python tools/vr-emu-driver/fetch.py"
                      .format(", ".join(missing)))
    if sha(files[fetch.DLL]) != fetch.DRIVER_DLL_SHA256:
        raise Refused("{} is not the pinned Devkit v2.0.1 build; fetch it again (python tools/vr-emu-driver/fetch.py)"
                      .format(files[fetch.DLL]))
    return files


def cmd_emu(arg) -> int:
    p = paths()
    st = load_state()
    if arg == "on":
        files = emu_package()
        if not st or st.get("mode") != "on":
            raise Refused("turn headless on first (`on`); `off` then restores the emulator swap too")
        headless = open_context(st, "test_context")
        if headless.record["owner"] != CLAIM_OWNER:
            raise Refused("emulator setup needs the headless context's own queue turn")
        def authority():
            return require_context_turn(CLAIM_OWNER, cold=True)

        authority()
        if st.get("emu"):
            if st.get("emu_recovery_pending"):
                raise Refused("emulator recovery is incomplete; run `emu off` or `off` to retry it")
            print("emulator driver already live")
            return 0
        try:
            busy = sorted({x["ProcessName"] for x in read_processes() if x["ProcessName"] in VR_NAMES + STEAM_NAMES})
        except ProcessReadError as e:
            raise Refused("{}; cannot confirm Steam and SteamVR are closed".format(e))
        if busy:
            raise Refused("close Steam and SteamVR first ({} running): they hold the driver files".format(", ".join(busy)))
        null_dir = p["null_driver"].parents[2]
        operations = {}
        for rel, src in files.items():
            live = null_dir.joinpath(*rel.split("/"))
            if not live.is_file():
                raise Refused("SteamVR's null driver has no {}: not the layout this tool expects; nothing changed"
                              .format(live))
            operations[live] = lambda _data, captured, source=src: captured[source]
        sig = p["null_driver"].with_name("driver_null.dll.sig")
        if sig.is_file():          # Valve's signature of the stock DLL; it does not describe the swapped one
            operations[sig] = lambda _data, _captured: None
        controls = devkit_controls()
        if controls.is_file() and not any(e["path"] == str(controls) for e in st.get("files", [])):
            operations[controls] = lambda data, _captured: mouse_look_off(data)
        context, baseline, payloads = VrTestContext.capture(state_dir(), CLAIM_OWNER, operations, files.values(), authority)
        entries = context_entries(context)
        theirs = {os.path.normcase(str(target)) for target in operations if target != controls}
        for e in entries:                          # SteamVR's own files, which its update may replace (never controls)
            e["steamvr"] = os.path.normcase(e["path"]) in theirs
        st["emu"] = entries
        st["emu_context"] = context.record
        st["emu_steamvr_build"] = steamvr_build(p["steamvr"])
        save_state(st)                             # every emulator backup recorded before the first swap
        try:
            context.publish(baseline, payloads, authority)
        except (OSError, ValueError) as e:
            problems = restore_context(st, "emu_context", entries)
            if problems:
                st["emu_recovery_pending"] = True
                save_state(st)
                print("ERROR: `emu on` failed ({}); recovery is incomplete; state and backup kept: {}".format(
                    e, "; ".join(problems)), file=sys.stderr)
                return 3
            st.pop("emu", None)
            st.pop("emu_context", None)
            st.pop("emu_recovery_pending", None)
            save_state(st)
            raise Refused("`emu on` failed ({}); the stock driver is restored".format(e))
        save_state(st)
        print("emulator driver (SkyrimVR Devkit v2.0.1) installed in place of SteamVR's null driver")
        return 0
    if arg == "off":
        if not st or not st.get("emu"):
            print("the emulator driver is not live; nothing to restore")
            return 0
        try:
            busy = owned_running(st)
        except ProcessReadError as e:
            raise Refused("{}; cannot establish that the emulator is idle".format(e))
        if busy:
            raise Refused("the session still runs; use `stop` before restoring the emulator")
        problems = restore_context(st, "emu_context", emu_entries(st))
        if problems:
            for pr in problems:
                print("ERROR: " + pr, file=sys.stderr)
            return 3
        st.pop("emu")
        st.pop("emu_context", None)
        st.pop("emu_steamvr_build", None)
        st.pop("emu_recovery_pending", None)
        kept = st.pop("steamvr_kept", None) or []
        save_state(st)
        print("stock null driver restored -- hash verified" if not kept else
              "emulator removed: SteamVR's own update of {} file(s) kept, the rest restored -- hash verified".format(
                  len(kept)))
        return 0
    print("usage: vr-headless emu on|off", file=sys.stderr)
    return 2


def refuse_reused_db_session(st) -> None:
    """A game must not start in a session whose SkyrimNet database step already ran (release review): its next writes
    would be neither restored nor held. `on` refuses while a decision is pending; a kept session refuses here."""
    if not st:
        return
    if db_pending():
        raise Refused("SkyrimNet's database is waiting for your decision from an earlier session; run `vr-headless "
                      "off --skyrimnet-db restore` or `keep` first")
    if "skyrimnet_db_result" in st:
        raise Refused("this session's SkyrimNet database was already handled by `off`; finish with `off`, then "
                      "start a new session")


CLAIM_OWNER = None   # `--owner NAME`: the shared-claims owner this run works under (tools/shared_claims.py)
PARENT_TURN = False  # `run --parent-turn`: the process that started this run holds the turn and keeps it (issue #95)
JOINED_PARENT = None  # (pid, start) of that process, once this run is recorded on its turn


def pinned_ledger():
    """The ledger this machine's pin names, or None without a pin. Refused when the pin cannot be read."""
    import shared_claims as sc
    pin = sc.machine_pin_path()
    if not pin.exists():
        return None
    try:
        named = json.loads(pin.read_text(encoding="utf-8-sig")).get("ledger")
    except (OSError, ValueError, AttributeError) as e:
        raise Refused("the machine launch-ledger pin {} is unreadable ({}); not launching".format(pin, e))
    if not isinstance(named, str) or not named.strip():
        raise Refused("the machine launch-ledger pin {} names no ledger; not launching".format(pin))
    return Path(named.strip())


def launch_ledger(owner=None):
    """(path, configured) for OWNER: the pinned ledger when this machine has a pin, so every claim `run` makes, touches or
    releases lands where require_held_turn looks (review 2026-12-08: they went to $SHARED_CLAIMS_LEDGER or a conf
    file instead); otherwise shared_claims' own choice."""
    import shared_claims
    pinned = pinned_ledger()
    return (pinned, True) if pinned is not None else shared_claims.resolve_ledger(owner=owner)


def refuse_foreign_claims(owner) -> None:
    """Refuse while a shared slot is held by anyone but `owner`. A configured ledger that is missing or unreadable
    refuses: it proves nothing. This PC's own default ledger is made by the first claim: without it nobody holds one."""
    import shared_claims
    try:
        ledger, configured = launch_ledger()
        if configured and not ledger.exists():
            raise Refused("the configured shared-claims ledger {} does not exist; not launching".format(ledger))
        value = shared_claims.Ledger(ledger).value
        held = ["{} = {!r}".format(slot, value.get(slot)) for slot in shared_claims.SLOTS
                if value.get(slot) not in (None, owner)]
        held += [] if configured else shared_claims.older_claims()
    except (OSError, ValueError) as e:
        raise Refused("the shared-claims ledger cannot be read ({}); not launching".format(e))
    if held:
        raise Refused("a shared slot is held by another session ({}). Never clear someone else's claim: check "
                      "`python tools/shared_claims.py status` and ask its owner".format("; ".join(held)))


def require_held_turn(owner) -> None:
    """With this machine's launch ledger pinned (shared_claims.machine_pin_path), a game starts only while `owner`
    holds BOTH shared slots in THAT ledger: a queue turn (`run --queue`) or a claim made there. A run must never
    start while the real ledger shows the install free (ported from the Skyrim VR install, 2026-12-03). No pin:
    unchanged."""
    import shared_claims as sc
    ledger = pinned_ledger()
    if ledger is None:
        return
    if not owner:
        raise Refused("launching needs a turn in the shared queue: run with --queue --owner NAME (pinned ledger {})"
                      .format(ledger))
    try:
        value = sc.Ledger(ledger).value
    except (OSError, ValueError) as e:
        raise Refused("the pinned launch ledger {} cannot be read ({}); not launching".format(ledger, e))
    missing = [slot for slot in sc.SLOTS if value.get(slot) != owner]
    if missing:
        raise Refused("{} does not hold {} in the shared launch ledger {}; take a turn with --queue --owner {} "
                      "(never a private ledger)".format(owner, ", ".join(missing), ledger, owner))


# A `--parent-turn` run that is refused leaves the turn alone; whoever reads the refusal ends it.
TURN_STAYS_HELD = ("This run changed nothing and {0}'s turn stays held: once nothing runs under it, `python "
                   "tools/shared_claims.py restore --owner {0}` (if the turn listed files), then release each slot")


def say_private_ledger() -> None:
    """Tell the caller when other toolkits on this PC may start a game beside this launch (shared_claims decides)."""
    import shared_claims
    note = shared_claims.private_ledger_note()
    if note:
        print("WARNING: " + note, file=sys.stderr, flush=True)


def claim_live_test(owner):
    """`run` holds the live-test slot for its own process while it runs. Returns the owner it claimed for, or None when
    the slot was already this owner's (then that claim is only touched, never released)."""
    import shared_claims
    name = owner or "vr-headless"
    ledger, configured = launch_ledger(name)
    older = [] if configured else shared_claims.older_claims()
    if older:
        raise Refused("cannot start from a turn that other toolkits do not see: " + "; ".join(older))
    slot = shared_claims.SLOTS[1]
    held = False
    try:
        held = shared_claims.Ledger(ledger).value.get(slot) == name
        if PARENT_TURN:
            # A runner that took the turn itself started this run as its child and asked for this (issue #95): the
            # turn stays bound to that runner, and this run is recorded on it so that a second one cannot start.
            parent = parent_owned_turn(name, ledger) if held else None
            if parent is None:
                raise Refused("--parent-turn: no running process that started this run holds {}'s queued turn"
                              .format(name) + (". " + TURN_STAYS_HELD.format(name) if held else ""))
            # Read before the run is recorded: a run recorded under a parent it cannot recognise afterwards would
            # take that parent for gone and clean up a turn that is not its own.
            parent_start = shared_claims.process_start(parent)
            if parent_start is None:
                raise Refused("--parent-turn: process {}, which held {}'s turn, has exited. {}".format(
                    parent, name, TURN_STAYS_HELD.format(name)))
            shared_claims.join_parent_turn(name, os.getpid(), parent, path=str(ledger))
            global JOINED_PARENT
            JOINED_PARENT = (parent, parent_start)
            touch_claim(name)
            return None
        if held:
            # The run reconfirmed after `--hold`: take the turn over from the waiting process that exited, so the turn
            # reads as live while this run lasts (4.5.0 re-review N2).
            try:
                shared_claims.rebind_turn(name, os.getpid(), path=str(ledger))
            except shared_claims.Refused as e:
                if parent_owned_turn(name, ledger) is None:
                    raise
                # Never by itself: a turn recorded under a long-lived host process must not let every later run from
                # that host through, with nobody left to restore.
                raise Refused("cannot claim the live-test slot: {}. If that process started this run and restores "
                              "and releases the turn itself afterwards, add --parent-turn".format(e))
            touch_claim(name)
            return None
        shared_claims.claim(slot, name, "vr-headless run", pid=os.getpid(), also_free=shared_claims.SLOTS,
                            path=str(ledger))
        say_private_ledger()
    except shared_claims.Refused as e:
        raise Refused("cannot claim the live-test slot: {}".format(e) + (
            ". " + TURN_STAYS_HELD.format(name) if PARENT_TURN and held else ""))
    except (OSError, ValueError, shared_claims.Unknown) as e:
        raise Refused("cannot claim the live-test slot ({}); not launching".format(e) + (
            ". " + TURN_STAYS_HELD.format(name) if PARENT_TURN and held else ""))
    return name


RESTORE_UNFINISHED = False


def restoration_unfinished(before) -> bool:
    """True when this run left a headless state behind that was not there (or not like this) before it started:
    restoration failed, or ownership could not be proved. A run refused before it changed anything leaves `before`
    as it was. Review finding 2026-12-08: the claims used to be released anyway, so another session could take its
    turn on a half-restored install."""
    global RESTORE_UNFINISHED
    try:
        after = load_state()
    except (OSError, ValueError):
        after = {"unreadable": True}
    RESTORE_UNFINISHED = bool(after) and after != before
    return RESTORE_UNFINISHED


def turn_lists_files(owner) -> bool:
    """True when OWNER's turn backed up files, also those of the user's own list, or when that cannot be read (`restore`
    then says so itself)."""
    import shared_claims
    try:
        return bool(shared_claims.test_files(owner, path=str(shared_claims.write_ledger_path(owner=owner))))
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError):
        return True


def keep_claims_for_restore(owner) -> None:
    """Keep the claims AND say so in the ledger: the run's process exits now, and without the mark another session
    could release-stale them after 30 quiet minutes (review 2026-12-08). The mark lapses once state.json is gone."""
    if owner:
        import shared_claims
        try:
            shared_claims.mark_restore_pending(owner, state_dir() / "state.json", path=str(launch_ledger(owner)[0]))
        except (Refused, shared_claims.Refused, OSError, ValueError) as e:
            print("WARNING: the kept claims could not be marked ({}); after 30 quiet minutes another session may "
                  "release them".format(e), file=sys.stderr)
    # `off` undoes what this launcher changed. The files the turn backed up go back with a command of their own.
    listed = ", then `python tools/shared_claims.py restore --owner {}`".format(owner) if owner and turn_lists_files(owner) else ""
    print("WARNING: restoration has not finished, so {}'s claims are KEPT: no other session may launch on a "
          "half-restored install. Finish with `python tools/vr-headless.py off` (or `stop`){}, then release each slot it holds with "
          "`python tools/shared_claims.py release SLOT --owner {}`".format(owner or "this run", listed, owner or "NAME"),
          file=sys.stderr)
    # The exit code cannot carry this: 2 is also an ordinary refusal, after which a runner restores and releases.
    print(json.dumps({"restoration_unfinished": {
        "owner": owner, "state": str(state_dir() / "state.json"),
        "next": "finish with `off` (or `stop`){}; do not release the turn before that".format(listed)}}), flush=True)
    if PARENT_TURN:
        print("WARNING: this run was started under its parent's turn: that parent must NOT release the turn until "
              "`off` has finished, whatever it does with its own listed files", file=sys.stderr)


def release_live_test(name) -> None:
    if not name:
        return
    import shared_claims
    try:
        shared_claims.release(shared_claims.SLOTS[1], name, path=str(launch_ledger(name)[0]))
    except (Refused, shared_claims.Refused, OSError, ValueError) as e:
        print("WARNING: the live-test slot was not released ({}); release it with tools/shared_claims.py".format(e),
              file=sys.stderr)


def touch_claim(owner) -> None:
    """Record activity on the slots `owner` holds. A failure warns: it must never abort a game session."""
    if not owner:
        return
    import shared_claims
    try:
        ledger = launch_ledger(owner)[0]
        if not ledger.exists():           # no ledger: nothing to touch, and no lock file left beside nothing
            return
        shared_claims.touch(owner, path=str(ledger))
    except (Refused, shared_claims.Refused, shared_claims.Unknown, OSError, ValueError) as e:
        print("note: claim activity not recorded: {}".format(e), file=sys.stderr)


def wait_for_turn(owner, desktop, reason, approved_at, timeout_min, poll=10.0, sleep=time.sleep, clock=time.monotonic,
                  files=(), game_files=(), undisturbed=False):
    """Wait for this process's turn in the shared launch queue (shared_claims.wait_for_turn); the turn claims both slots for
    `owner`. Returns the turn record; raises Refused, with the ticket removed, when the time is up or the queue refuses.
    FILES: other files the caller's test changes (user ruling 2026-12-08). This launcher's own rollback journal
    covers what it stages; the queue backs FILES up at the turn, `run` seals them just before the game starts and
    restores them (keeping other sessions' edits) after it exits, before the turn is released. GAME_FILES: files the
    game itself rewrites during the run that must go back (SkyrimNet settings, not saves): reset to the original
    after exit, the live copy kept in the queue's journal. UNDISTURBED: the run measures frame rates."""
    import shared_claims
    try:
        return shared_claims.wait_for_turn(owner, reason, desktop, approved_at=approved_at, timeout_min=timeout_min, files=files,
                                           game_files=game_files, undisturbed=undisturbed, poll=poll, sleep=sleep, clock=clock,
                                           honors_holds=True)     # this install's declared launch holds are about Skyrim
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError) as e:
        raise Refused("the launch queue refused: {}".format(e))


def seal_test_files(owner) -> None:
    """Just before the game starts: record what the test wrote to the files its queue turn backed up."""
    if not owner:
        return
    import shared_claims
    held = shared_claims.test_files(owner, path=str(shared_claims.write_ledger_path(owner=owner)))
    if held and not held["sealed"]:
        path = str(shared_claims.write_ledger_path(owner=owner))
        rows = shared_claims.seal(owner, path=path)
        print(json.dumps({"test_files_sealed": held["folder"]}), flush=True)
        # Only what the test writes between its turn and this seal is undone afterwards: an edit made before queueing
        # was backed up as the original, and one made while the game runs is kept as another session's (4.5.0 review
        # F3). Say so when the window held no change.
        try:
            original = {row["path"]: row.get("original") for row in shared_claims._owned_context(owner, path)
                        .manifest()["files"] if not row.get("game")}
        except (OSError, ValueError, shared_claims.Refused):     # silent-ok: only the advisory warning is skipped;
            original = {}                                        # the seal above already succeeded
        same = [row["path"] for row in rows if row["path"] in original and row["published"] == original[row["path"]]]
        if same:
            print("WARNING: these listed test files are unchanged since the turn began, so the run will undo nothing "
                  "in them: {}. Change a listed file after the turn is taken (`--queue --hold`, or a script's "
                  "wait_for_turn), never before queueing or during the game.".format(", ".join(same)),
                  file=sys.stderr, flush=True)


def give_turn_back(owner) -> bool:
    """A queued run that got its turn and then may not start: free the slots and leave its listed files as they are. This run
    changed nothing in them, so what changed since the turn came is somebody else's, for example the user's own settings."""
    import shared_claims
    try:
        shared_claims.give_back(owner, path=str(shared_claims.write_ledger_path(owner=owner)))
        return True
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError) as e:
        print("WARNING: {0}'s turn was not given back ({1}): `python tools/shared_claims.py restore --owner {0}` if files were listed, "
              "then release each slot".format(owner, e), file=sys.stderr)
        return False


def nothing_sealed(owner) -> bool:
    """Whether this run listed files and ended before the point where it starts the game."""
    import shared_claims
    try:
        held = shared_claims.test_files(owner, path=str(shared_claims.write_ledger_path(owner=owner)))
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError):
        return False
    return bool(held) and not held["sealed"] and not held["restored"]


def restore_test_files(owner) -> bool:
    """After the game exited: undo the test's changes to the files its queue turn backed up. A refusal (a game
    still running, an unreadable journal) leaves the turn held: the queue will not release it unrestored.
    True when nothing was listed or the restore finished (4.5.0 review F4: the caller's exit code says so)."""
    if not owner:
        return True
    import shared_claims
    try:
        path = str(shared_claims.write_ledger_path(owner=owner))
        held = shared_claims.test_files(owner, path=path)
        if not held or held["restored"]:
            return True
        report = shared_claims.restore(owner, path=path)
        # First, not buried in the JSON: an edit anyone made to a game file during the run was undone with it.
        for name in report.get("reset", []):
            left = (report.get("after_run") or {}).get(name)
            later = (report.get("after_run_later") or {}).get(name)     # a restore that had to be repeated
            print("RESET: {} {}{}".format(
                name, "changed during the run and was put back to its original. The version the run left (including any edit "
                "made to it during the run) is kept at {}".format(left) if left else "was gone after the run and was put back",
                "; also kept: {}".format(", ".join(later)) if later else ""), file=sys.stderr, flush=True)
        print(json.dumps({"test_files_restored": report}), flush=True)
        for name, why in report["kept"].items():
            print("WARNING: kept as it is now, not restored: {} ({}); its original is in {}".format(
                name, why, held["folder"]), file=sys.stderr)
        return True                    # a returned restore recorded its finish; a retryable one raised (ValueError)
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError) as e:
        print("WARNING: the test's listed files were not restored ({}); the turn stays held. After the game has "
              "closed: `python tools/shared_claims.py restore --owner {}`".format(e, owner), file=sys.stderr)
        return False


def parent_owned_turn(owner, ledger=None):
    """The pid of a live process that holds `owner`'s turn and started this one (directly or through a shell), else
    None. Such a runner took the turn itself and runs this launcher as its child: it restores the turn's listed files
    and releases its slots after this process has exited, and shared_claims refuses both to anyone else while it
    lives (issue #95). A check that cannot be made answers None, which is the behaviour from before the check."""
    if not owner:
        return None
    import shared_claims
    try:
        return shared_claims.turn_parent(owner, path=str(ledger or shared_claims.write_ledger_path(owner=owner)))
    except (Refused, shared_claims.Refused, shared_claims.Unknown, OSError, ValueError):
        return None


def parent_still_holds(owner):
    """The pid of the parent process whose turn this run joined, while that process is alive; else None. A life
    that cannot be read counts as alive: taking a live parent for gone would have this run restore and release a
    turn that is not its own."""
    if JOINED_PARENT is None:
        return None
    if JOINED_PARENT[1] is None:
        return JOINED_PARENT[0]
    import shared_claims
    try:
        return JOINED_PARENT[0] if shared_claims.process_alive(*JOINED_PARENT) else None
    except (shared_claims.Unknown, OSError, ValueError):
        return JOINED_PARENT[0]


def leave_parent_turn(owner) -> None:
    """End of a `--parent-turn` run: take this run's record off the parent's turn. A failure only says so: the
    record lapses with this process."""
    import shared_claims
    try:
        shared_claims.leave_parent_turn(owner, os.getpid(), path=str(shared_claims.write_ledger_path(owner=owner)))
    except (Refused, shared_claims.Refused, shared_claims.Unknown, OSError, ValueError) as e:
        print("note: this run's record was not taken off {}'s turn ({}); it lapses when this process exits".format(
            owner, e), file=sys.stderr)


def finish_turn(owner) -> bool:
    """After a run: put back the files the turn listed, then release the slots it claimed. False when the listed
    files were not restored: the run is then not a success, whatever the game did (4.5.0 review F4). Under
    `--parent-turn` the turn is left to the live parent process that holds it, and says so: its restore and release
    are not this run's to attempt, so their refusal is not this run's failure. A parent that is gone leaves them to
    this run after all, since nobody else will. A `--parent-turn` run that was refused before it was recorded on the
    turn has no part in it either way."""
    if PARENT_TURN and JOINED_PARENT is None:
        return True
    joined = bool(PARENT_TURN and owner)
    parent = parent_still_holds(owner) if joined else None
    if parent is not None:
        leave_parent_turn(owner)
        print(json.dumps({"turn_left_to_parent": {
            "owner": owner, "pid": parent, "note": "the turn's listed files and slots are left to process {}, "
            "which holds the turn; it restores and releases after this process has exited".format(parent)}}),
            flush=True)
        return True
    restored = restore_test_files(owner)
    release_queued_claims(owner)
    if joined:
        leave_parent_turn(owner)        # last: until here this run's record kept other sessions off the turn's files
    return restored


def other_live_process(details):
    """(pid, checked) of a process other than this one that holds a turn's slot or runs under it, else None. A
    process confirmed alive is named before one whose life could not be read; that one counts as alive too, with
    `checked` False so the caller can say so."""
    import shared_claims
    run = details.get("child_run")
    unread = None
    for row in (run if isinstance(run, dict) else {}, details):
        pid = row.get("pid")
        if pid is None:
            continue
        try:
            pid = int(pid)
            if pid == os.getpid():
                continue
            if shared_claims.process_alive(pid, str(row.get("pid_start") or "")):
                return pid, True
        except (shared_claims.Unknown, OSError, ValueError, TypeError):
            unread = unread or (pid, False)
    return unread


def release_queued_claims(owner) -> None:
    """After a queued run: release the slots the turn claimed for `owner` (only those; never anyone else's)."""
    if not owner:
        return
    import shared_claims
    try:
        path = shared_claims.write_ledger_path(owner=owner)      # where the turn was taken (the pinned ledger under a pin)
        ledger = shared_claims.Ledger(path)
        for slot in shared_claims.SLOTS:
            details = ledger.details(slot) or {}
            if ledger.value.get(slot) == owner and str(details.get("reason", "")).startswith("queued launch"):
                other = other_live_process(details)
                if other is not None:
                    # A run that was refused still ends here. A turn with no listed files has nothing unrestored to
                    # refuse the release, so only this check keeps the turn of the process that holds it.
                    pid, checked = other
                    if checked:
                        print("note: {} stays held: process {} holds {}'s turn or runs under it".format(
                            slot, pid, owner), file=sys.stderr)
                    else:
                        print("note: {0} stays held: process {1} could not be checked; release it by hand once that "
                              "process is gone: python tools/shared_claims.py release {0} --owner {2}".format(
                                  slot, pid, owner), file=sys.stderr)
                    continue
                shared_claims.release(slot, owner, path=str(path))
    except (shared_claims.Refused, OSError, ValueError) as e:
        print("WARNING: queued claims not released ({}); release them with tools/shared_claims.py".format(e),
              file=sys.stderr)


def refuse_without_skse() -> None:
    try:
        root = Path(skyrim_paths.game_root()[0])
    except ValueError as e:
        raise Refused(str(e))
    if not (root / "sksevr_loader.exe").is_file():
        raise Refused("no sksevr_loader.exe in {}: SKSE VR is required to launch the game".format(root))


def cmd_launch(desktop) -> dict:
    """Start SteamVR and the game for a prepared (`on`) session and record what this run owns."""
    from vr_background_desktop import parse_start
    if not IS_WINDOWS:
        raise Refused("`launch`/`run` start processes on a Windows desktop; this is not Windows")
    p, wait = paths(), startup_wait()
    st = load_state()
    if not st or st.get("mode") != "on":
        raise Refused("enable a headless session first (`on`)")
    refuse_reused_db_session(st)
    if st.get("session"):
        raise Refused("this headless session already launched once; `stop` it, then start a new one")
    refuse_foreign_claims(CLAIM_OWNER)
    require_held_turn(CLAIM_OWNER)
    test_context = open_context(st, "test_context")
    emulator_context = open_context(st, "emu_context") if emu_entries(st) else None
    touch_claim(CLAIM_OWNER)
    refuse_without_skse()
    try:
        running = read_processes()
    except ProcessReadError as e:
        raise Refused("{}; cannot confirm that no game or SteamVR process is running".format(e))
    busy = [x for x in running if x["ProcessName"] in VR_NAMES]
    if busy:
        raise Refused("close the game and SteamVR before launching: {}".format(
            ", ".join(sorted({x["ProcessName"] for x in busy}))))
    prior_steam = [x for x in running if x["ProcessName"] in STEAM_NAMES]
    if desktop == "background":
        if not any(x["ProcessName"] == "steam" for x in prior_steam):
            raise Refused("open Steam normally on your desktop first and leave it running; the background session "
                          "uses it but never starts, moves or closes it")
        if not p["vrstartup"].is_file():
            raise Refused("SteamVR's runtime launcher is missing: {}".format(p["vrstartup"]))
    elif not (p["steam"] / "steam.exe").is_file():
        raise Refused("steam.exe not found in {}".format(p["steam"]))
    controls = devkit_controls()
    if not controls.is_file() and any(e["path"] == str(controls)
                                      for e in list(st.get("files", [])) + emu_entries(st)):
        raise Refused("recorded Devkit controls file is missing: {}".format(controls))
    if controls.is_file():
        mouse = [line.split() for line in controls.read_bytes().splitlines()
                 if line.split()[:1] == [b"mouse_enabled"]]
        if not mouse or any(fields != [b"mouse_enabled", b"0"] for fields in mouse):
            raise Refused("{} must have mouse_enabled 0 before launch; Devkit mouse look is unsafe. A session prepared by "
                          "toolkit 4.1 or older did not set it: run `off`, then `on` again".format(controls))
    desk = make_desktop(desktop)
    session = {"ownership_version": 1, "creator_pid": os.getpid(), "desktop_mode": desktop, "desktop": desk.name, "processes": [],
               "steam_policy": "keep-running", "preexisting_steam": prior_steam, "port": devbench_port(p["game"]),
               "preexisting_vr": busy, "steamvr_root": str(p["steamvr"]), "observed_runtime": [],
               "startup_wait": wait}
    st["session"] = session
    save_state(st)

    def record():
        try:
            now = read_processes()
            candidates = [x for x in now if x["ProcessName"] in VR_NAMES]
            boundary = desk.boundary([x["Id"] for x in candidates])
            census = read_process_tree() if candidates else []
            session["runtime_observed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            refresh_launch_lifetimes(session, desk)
        except (ProcessReadError, OSError, ValueError, RuntimeError):
            session["ownership_refused"] = True
            save_state(st)
            raise
        if desktop == "background" and not boundary.get("isolated"):
            session["ownership_refused"] = True
            save_state(st)
            raise Refused("a test window escaped onto your desktop; stopping this owned session")
        for x in candidates:
            if not any(p.get("Id") == x["Id"] for p in census):
                # Independent snapshots can straddle any short-lived runtime child.
                # Only native proof that this exact generation ended permits ignoring it.
                try:
                    alive, settled = process_alive(x["Id"], x["StartTime"]), time.monotonic() + 3
                    while alive is True and time.monotonic() < settled:      # listed without a path: it is exiting
                        time.sleep(0.2)
                        alive = process_alive(x["Id"], x["StartTime"])
                except (ProcessReadError, OSError, ValueError, RuntimeError):
                    session["ownership_refused"] = True
                    save_state(st)
                    raise
                if alive is False:
                    now = [p for p in now if not same_process(x, p)]
                    continue
                session["ownership_refused"] = True
                save_state(st)
                raise Refused("a game or SteamVR process is missing from the ownership census but its exact "
                              "generation has not been proved exited; it will not be stopped")
            if not any(same_process(x, o) for o in session["processes"]):
                if not proven_process(x, session, census, desk):
                    if steam_handoff_runtime(x, session, census, desk):
                        if not any(same_process(x, old) for old in session["observed_runtime"]):
                            session["observed_runtime"].append(dict(x))
                        save_state(st)
                        continue
                    session["ownership_refused"] = True
                    save_state(st)
                    raise Refused("a game or SteamVR process has unproved launch ownership or desktop placement; "
                                  "it was not recorded and will not be stopped")
                session["processes"].append(x)
                save_state(st)
        gone = {x["Id"] for x in candidates} - {p["Id"] for p in now}
        if gone:                                # a candidate proved exited above is not boundary evidence either
            boundary = {k: ([i for i in v if i not in gone] if isinstance(v, list) else v) for k, v in boundary.items()}
        session["boundary"] = boundary          # persist only boundary evidence whose identities were proved
        save_state(st)
        return now

    try:
        record()
        def fence(running=False):
            def authority():
                game_idle()
                return require_context_turn(CLAIM_OWNER)
            test_context.verify(CLAIM_OWNER, authority, running=running)
            if emulator_context is not None:
                emulator_context.verify(CLAIM_OWNER, authority)
        fence()
        if desktop == "background":
            _, child = desk.start([p["vrstartup"]], p["vrstartup"].parent)
            session["runtime_launch"] = child
        else:
            _, child = desk.start([p["steam"] / "steam.exe", "-silent", "-applaunch", STEAMVR_APPID], p["steam"])
            session["steam_launch"] = child
        save_state(st)
        deadline = time.monotonic() + 90
        while not any(x["ProcessName"] == "vrserver" for x in record()):
            if time.monotonic() > deadline:
                raise Refused("SteamVR did not start within 90 s; the session is kept for `stop`")
            time.sleep(1)
        wait_for_room_setup(p, desktop, session, record, st)
        fence(running=True)                     # SteamVR is up and may have rewritten its settings (review B3)
        _, child = desk.start([p["loader"]], p["game"])
        session["game_launch"] = child
        save_state(st)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            games = [x for x in record() if x["ProcessName"] == "SkyrimVR"]
            health = devbench_health(session["port"])
            if (len(games) == 1 and health and health.get("ok") and health.get("pid") == games[0]["Id"] and
                    health.get("lastLifecycle") == "dataLoaded" and isinstance(health.get("frame"), int) and
                    health["frame"] > 100):
                session["startup_health"] = health
                save_state(st)
                return {"started": True, "health": health, "save_loaded": False}
            time.sleep(2)
        raise Refused("the main menu was not reached (DevBench health for the owned game) within {} s; the session is "
                      "kept for `stop`. VR_HEADLESS_MENU_TIMEOUT_S allows a slow start more time".format(wait))
    except LaunchIdentityError as exc:
        session["ownership_refused"] = True
        save_state(st)
        raise Refused("a launcher started without a readable identity or placement; close unproved processes "
                      "yourself, then use `stop`/`off`; files are kept") from exc
    finally:
        desk.close()


def wait_for_room_setup(p, desktop, session, record, st) -> None:
    """Room Setup may appear before its window exists. Pending proof waits within 25 s; it never launches around an
    unproved helper and never terminates one that is not proved to be the owned, privately windowed process."""
    deadline = time.monotonic() + 25
    seen = {}
    while True:
        rooms = [x for x in record() if x["ProcessName"] == "steamvr_room_setup"]
        if rooms:
            if desktop == "background":
                for x in rooms:
                    if not x.get("StartTime") or not x.get("Path") or Path(x["Path"]).resolve() != p["room_setup"].resolve():
                        raise Refused("Room Setup's executable or start time is unproved; the game was not launched")
                    prior = seen.get(x["Id"])
                    if prior and not same_process(prior, x):
                        raise Refused("Room Setup's PID was reused; the game was not launched")
                    seen[x["Id"]] = dict(x)
                pending = [x["Id"] for x in rooms if x["Id"] not in session["boundary"].get("private_window_pids", [])]
                if pending:
                    session["room_setup_pending"] = pending
                    save_state(st)
                    if time.monotonic() >= deadline:
                        raise Refused("Room Setup's private window was not proved within 25 s; the game was not "
                                      "launched")
                    time.sleep(0.25)
                    continue
                for x in rooms:
                    terminate_verified(x["Id"], x["StartTime"])
                session["room_setup_cleanup"] = rooms
                save_state(st)
            exit_deadline = time.monotonic() + 120
            while any(x["ProcessName"] == "steamvr_room_setup" for x in record()):
                if time.monotonic() > exit_deadline:
                    raise Refused("Room Setup still holds the scene; the game was not launched")
                time.sleep(1)
            return
        if seen:
            session["room_setup_natural_exit"] = list(seen.values())
            save_state(st)
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(1)


def game_age_s(game: dict) -> float:
    """Seconds since the game process started (its recorded creation time); 0 when that cannot be read."""
    try:
        stamp = re.sub(r"(\.\d{6})\d+", r"\1", str(game["StartTime"])).replace("Z", "+00:00")
        started = datetime.datetime.fromisoformat(stamp)
        return (datetime.datetime.now(datetime.timezone.utc) - started).total_seconds()
    except (KeyError, ValueError, TypeError):
        return 0.0


def end_hung_game(st, skyrim, port) -> None:
    """`stop --force-hung`: end the owned game only when hung_evidence proves it hung. The readings are saved in the
    session BEFORE the process is ended, so they survive whatever happens next."""
    session = st["session"]
    if len(skyrim) != 1:
        raise Refused("--force-hung handles one owned game; {} are running. The session is kept".format(len(skyrim)))
    # Silence is proof only where no orderly exit was possible: DevBench never answered and the startup wait is over
    # (#87; a `stop` racing a launch still in progress must not end a game that is merely starting), or the game took
    # the quit command and DevBench went with the shutdown.
    silence_counts = ((not session.get("startup_health") and game_age_s(skyrim[0]) >
                       max(session.get("startup_wait", STARTUP_WAIT), STARTUP_WAIT) + 30)
                      or bool(session.get("exit_response")))
    evidence = hung_evidence(skyrim[0], port, silence_counts)
    st["session"]["forced_stop"] = evidence
    save_state(st)
    if evidence.get("exited"):
        ended = wait_until_exited(skyrim, port, deadline=time.monotonic() + 60)   # nothing was ended: the usual test
    elif not evidence["proved"]:
        raise Refused("--force-hung: the game is not provably hung ({}); nothing was ended and the session is kept"
                      .format(evidence["why"]))
    else:
        for g in skyrim:
            terminate_verified(g["Id"], g["StartTime"])
        ended = wait_until_exited(skyrim, port, deadline=time.monotonic() + 60)
    if not ended:
        raise Refused("the game has not exited; the session is kept and no live file was restored")
    note_game_seen(st.get("since"))         # it ran (hung) until now: SkyrimNet changes until here are the test's


def stop_owned(st, force_hung=False) -> dict:
    """Exit the owned game in order, then the owned SteamVR helpers. Steam and its helpers are never touched.
    `force_hung` ends the owned game instead when an orderly exit is impossible and it is provably hung."""
    session = st["session"]
    if session.get("ownership_version") != 1:
        raise Refused("this legacy session has no launch ownership proof; close its processes yourself, then `off`")
    owned = session["processes"]
    port = session.get("port", 8921)
    running = read_processes()
    games = [x for x in running if x["ProcessName"] in GAME_NAMES]
    if any(not any(same_process(g, o) for o in owned) for g in games):
        raise Refused("a game process this session did not start is running; stop refused, nothing sent")
    # A process list can miss a running game once (#24). An owned game the list omits is still present while its
    # own second opinions say so (DevBench naming its PID, or its exact process generation), so it gets the
    # orderly quit and no helper is stopped under it.
    games += [dict(o) for o in owned if o.get("ProcessName") in GAME_NAMES and
              not any(same_process(g, o) for g in games) and still_alive(o, port)]
    skyrim = [g for g in games if g["ProcessName"] == "SkyrimVR"]
    if skyrim:
        note_game_seen(st.get("since"))             # it runs now, so SkyrimNet changes until here are the test's
        watch, deadline = ExitWatch(skyrim, port), time.monotonic() + QUIT_WAIT
        while True:
            if quit_safe(skyrim[0]["Id"], port):
                session["exit_response"] = devbench_quit(port)
                save_state(st)
                if not wait_until_exited(skyrim, port, deadline=time.monotonic() + 90):
                    if force_hung:
                        end_hung_game(st, skyrim, port)
                        break
                    raise Refused("the owned game has not exited after the quit command; the session is kept and no "
                                  "live file was restored. If it is hung, `stop --force-hung` ends it once that is "
                                  "proved")
                note_game_seen(st.get("since"))     # an exit waited for: the game ran until now
                break
            if watch.gone():
                break                                           # it exited by itself while we waited
            if time.monotonic() > deadline:
                if force_hung:
                    end_hung_game(st, skyrim, port)
                    break
                raise Refused("the owned game is running but not ready for an orderly exit (loading, paused, or "
                              "DevBench not answering for its PID); nothing was sent and the session is kept. If it "
                              "is hung, `stop --force-hung` ends it once that is proved; otherwise close the game "
                              "yourself, then run `stop` again")
            time.sleep(1)                                       # paced: DevBench may answer at once, or not at all
    elif games and not wait_until_exited(games, port, deadline=time.monotonic() + 60):
        raise Refused("the owned SKSE loader is still running; the session is kept")
    stopped, exited = [], []
    deadline, passes = time.monotonic() + 15, 0
    while True:
        running = read_processes()
        census = None                         # one process census per pass: each costs a PowerShell CIM query
        for x in running:                     # late helpers need the same ownership proof as launch
            if (x["ProcessName"] in VR_NAMES and x["ProcessName"] not in GAME_NAMES and x.get("Path") and
                    not any(same_process(x, o) for o in owned) and
                    not any(same_process(x, o) for o in session.get("observed_runtime", []))):
                if census is None:
                    census = read_process_tree()
                desk = make_desktop(session["desktop_mode"], session["desktop"])
                try:
                    proved = proven_process(x, session, census, desk)
                finally:
                    desk.close()
                if proved:
                    owned.append(x)
                    session.setdefault("late_helpers", []).append({"process": x})
                    save_state(st)
        helpers = [x for x in running if x["ProcessName"] in VR_NAMES and x["ProcessName"] not in GAME_NAMES and
                   any(same_process(x, o) for o in owned)]
        if not helpers:
            break
        # Every pass terminates what it proved before the deadline counts (Souls control06: proving ~14 helpers used
        # the whole budget, and nothing was ever terminated).
        if passes and time.monotonic() > deadline:
            raise Refused("the owned SteamVR helpers have not stopped; the session is kept")
        passes += 1
        for x in helpers:
            if terminate_verified(x["Id"], x["StartTime"]) == "exited":
                exited.append(x["Id"])           # it ended by itself (a stopped parent's child); nothing was sent
            else:
                stopped.append(x["Id"])
        time.sleep(0.5)
    session["cleanup"] = {"game_exited": True, "helpers_stopped": stopped, "helpers_exited": exited,
                          "steam_left_running": True}
    save_state(st)
    return session["cleanup"]


class _FinishLock:
    """One `stop` at a time. The lock is this run's own scratch, removed when this run finishes."""

    def __enter__(self):
        state_dir().mkdir(parents=True, exist_ok=True)
        self.path = state_dir() / "finish.lock"
        deadline = time.monotonic() + 90
        while True:
            try:
                with open(self.path, "x") as fh:
                    fh.write(str(os.getpid()))
                return self
            except FileExistsError:
                if time.monotonic() > deadline:
                    raise Refused("another `stop` holds {}; if none is running (a crash left it), move it to the "
                                  "Recycle Bin and retry".format(self.path))
                time.sleep(0.2)

    def __exit__(self, *exc):
        os.remove(str(self.path))          # created by this run, above


def cmd_stop(force_hung=False) -> int:
    with _FinishLock():
        st = load_state()
        if st and st.get("session", {}).get("processes"):
            print("stopped: {}".format(json.dumps(stop_owned(st, force_hung=force_hung))))
        return cmd_off()


def cmd_run(desktop, park=False, emu=False, force=False) -> int:
    """The managed lifecycle, holding the shared live-test slot from before `on` until restoration has finished."""
    if not IS_WINDOWS:
        raise Refused("`run` starts processes on a Windows desktop; this is not Windows")
    global CLAIM_OWNER
    refuse_foreign_claims(CLAIM_OWNER)    # before `on` changes anything
    require_held_turn(CLAIM_OWNER)
    claimed = claim_live_test(CLAIM_OWNER)
    requested = CLAIM_OWNER
    CLAIM_OWNER = claimed or requested    # `launch` inside the run must accept the run's own claim
    before = load_state()
    try:
        return _run_session(desktop, park=park, emu=emu, force=force)
    finally:
        CLAIM_OWNER = requested
        if restoration_unfinished(before):
            keep_claims_for_restore(claimed or requested)
        else:
            release_live_test(claimed)


def _run_session(desktop, park=False, emu=False, force=False) -> int:
    """Prepare, launch, wait for the game to exit, restore -- restoration is in `finally`."""
    st = load_state()
    if st and (st.get("mode") != "on" or st.get("session")):
        raise Refused("`run` needs a fresh session or one prepared by `on`; finish the existing one first (`stop`)")
    if emu and desktop == "background" and not (st or {}).get("emu"):
        raise Refused("`run --desktop background --emu` cannot prepare the driver: installing it needs Steam closed and a "
                      "background session needs Steam open. Close Steam, run `emu on`, open Steam, then run this again")
    refuse_reused_db_session(st)                  # before anything changes; cmd_launch checks again
    error = None
    try:
        if not st:
            rc = cmd_on(force=force, park=park)
            if rc:
                return rc
        else:
            print("adopting the headless session prepared since {}".format(st.get("since")))
        if emu and not load_state().get("emu"):
            rc = cmd_emu("on")
            if rc:
                return rc
        seal_test_files(CLAIM_OWNER)              # after staging, before the game can change anything
        print(json.dumps({"managed_session_started": cmd_launch(desktop)}), flush=True)
        session = load_state()["session"]
        games = [x for x in session["processes"] if x["ProcessName"] == "SkyrimVR"]
        if not games:
            raise Refused("the launch did not record the game's identity")
        since, last = load_state().get("since"), [0.0]

        def seen():                               # the game still runs: a later SkyrimNet change may be the test's
            if time.monotonic() - last[0] >= SEEN_EVERY_S:
                note_game_seen(since)
                last[0] = time.monotonic()
        wait_until_exited(games, session.get("port", 8921), tick=seen)
        note_game_seen(since)                     # an exit this run waited for: the game ran until now
        touch_claim(CLAIM_OWNER)              # the quiet period starts when the game stops, not at launch
        print("the owned game has exited; restoring")
    except BaseException as e:
        error = e
        raise
    finally:
        if error is not None:
            print("ERROR during the managed session ({}: {}); checking for safe cleanup".format(type(error).__name__, error),
                  file=sys.stderr)
        st = load_state()
        if st and st.get("session") and st["session"].get("creator_pid") != os.getpid():
            raise Refused("this session belongs to another run (pid {}); not cleaning it up".format(
                st["session"].get("creator_pid")))
        if st and (st.get("session") or {}).get("ownership_refused"):
            raise Refused("launch ownership could not be proved; headless files and state are kept. Close unproved "
                          "processes yourself, then use `stop` or `off`; no automatic restore is safe")
        if st and st.get("session", {}).get("processes"):
            rc = cmd_stop()                      # owned processes exist: orderly exit, then restore
        elif st:
            rc = cmd_off()                       # nothing was started: restore only
        else:
            rc = 0
    return rc


def cmd_status() -> int:
    st = load_state()
    p = paths()
    print("game      : {}".format(p["game"]))
    print("SteamVR   : {}".format(p["steamvr"]))
    live = p["live_dll"]
    kind = "missing" if not live.is_file() else ("OpenComposite" if is_opencomposite(live) else (
        "SteamVR's" if p["valve_dll"].is_file() and sha(live) == sha(p["valve_dll"]) else "a Valve/other build"))
    print("openvr_api: {}".format(kind))
    print("state     : {}".format("none (normal VR)" if not st else "{} since {}{}".format(
        st.get("mode"), st.get("since"), ", emulator recovery pending" if st.get("emu_recovery_pending") else
        (", emulator driver live" if st.get("emu") else ""))))
    if st and st.get("session"):
        s = st["session"]
        print("session   : {} desktop, {} owned process(es), started by pid {}".format(
            s.get("desktop_mode"), len(s.get("processes", [])), s.get("creator_pid")))
        if s.get("ownership_refused"):
            print("session   : ownership refused; headless files kept for inspection")
        if s.get("observed_runtime"):
            print("session   : observed-only SteamVR (close manually before restoration): {}".format(
                ", ".join(str(x["Id"]) for x in s["observed_runtime"])))
    pending = db_pending()
    if pending:
        print("SkyrimNet: database decision pending ({}); `off --skyrimnet-db restore` or `keep`".format(
            pending.get("reason")))
    elif st and st.get("skyrimnet_db"):
        print("SkyrimNet: database backed up at `on` ({} file(s))".format(len(st["skyrimnet_db"]["files"])))
    try:
        emu_package()
        fetched = "fetched, pinned v2.0.1 verified"
    except Refused:
        fetched = "not fetched (python tools/vr-emu-driver/fetch.py)"
    print("emulator  : {}".format(fetched))
    return 0


USAGE = ("usage: vr-headless {status | run --desktop background|current [--park] [--emu] [--owner NAME [--parent-turn]] "
         "[--queue [--hold] [--approved-at T] [--reason R] [--queue-timeout MIN] [--undisturbed] [--test-file PATH ...] [--game-file PATH ...]] [--without-mo2-mods] | on [--park] | "
         "launch --desktop background|current [--owner NAME] [--without-mo2-mods] | stop [--force-hung] | off [--skyrimnet-db restore|keep] [--give-up] | emu on|off}")


def main(argv) -> int:
    global CLAIM_OWNER
    args = list(argv) or ["status"]
    try:
        if args[0] in ("on", "run", "launch", "emu", "off", "stop") and "--owner" in args:
            i = args.index("--owner")
            if i + 1 >= len(args) or args[i + 1].startswith("--"):
                raise Refused("--owner needs a name")
            CLAIM_OWNER = args[i + 1]
            args = args[:i] + args[i + 2:]
        global PARENT_TURN
        PARENT_TURN = args[0] == "run" and "--parent-turn" in args
        if PARENT_TURN:
            if "--queue" in args or "--hold" in args:
                raise Refused("--parent-turn is for a run under a turn its parent process already holds; it does not "
                              "go with --queue or --hold")
            if not CLAIM_OWNER:
                raise Refused("--parent-turn needs --owner NAME")
            args = [a for a in args if a != "--parent-turn"]
        if args == ["status"]:
            return cmd_status()
        if args[0] == "on" and set(args[1:]) <= {"--force", "--park"} and len(set(args[1:])) == len(args[1:]):
            return cmd_on(force="--force" in args, park="--park" in args)
        if args[0] == "off":
            give_up = "--give-up" in args
            rest = [a for a in args[1:] if a != "--give-up"]
            if not rest and len(args) <= 2:
                return cmd_off(give_up=give_up)
            if len(rest) == 2 and rest[0] == "--skyrimnet-db" and rest[1] in ("restore", "keep"):
                return cmd_off(rest[1], give_up=give_up)
        if args in (["stop"], ["stop", "--force-hung"]):
            return cmd_stop(force_hung=len(args) == 2)
        if args[0] == "emu" and len(args) == 2:
            return cmd_emu(args[1])
        without = ""
        if args[0] in ("run", "launch"):          # what is wrong is told now, not after hours in the queue
            if skyrim_paths.WITHOUT_MO2_MODS in args:
                args.remove(skyrim_paths.WITHOUT_MO2_MODS)
                without = " " + skyrim_paths.WITHOUT_MO2_MODS
            elif skyrim_paths.mo2_mods_missing():
                raise Refused(skyrim_paths.mo2_mods_missing())
            startup_wait()
        queue = None
        if args[0] == "run" and ("--queue" in args or "--hold" in args):
            queue = {"hold": "--hold" in args, "approved_at": None, "reason": "headless run", "timeout": 480,
                     "files": [], "game_files": [], "undisturbed": "--undisturbed" in args}
            if "--queue" not in args:
                raise Refused("--hold needs --queue")
            for flag, key in (("--test-file", "files"), ("--game-file", "game_files")):
                while flag in args:
                    i = args.index(flag)
                    if i + 1 >= len(args) or args[i + 1].startswith("--"):
                        raise Refused("{} needs a path".format(flag))
                    queue[key].append(args[i + 1])
                    args = args[:i] + args[i + 2:]
            args = [a for a in args if a not in ("--queue", "--hold", "--undisturbed")]
            for flag, key, cast in (("--approved-at", "approved_at", str), ("--reason", "reason", str),
                                    ("--queue-timeout", "timeout", int)):
                if flag in args:
                    i = args.index(flag)
                    if i + 1 >= len(args) or args[i + 1].startswith("--"):
                        raise Refused("{} needs a value".format(flag))
                    queue[key] = cast(args[i + 1])
                    args = args[:i] + args[i + 2:]
            if not CLAIM_OWNER:
                raise Refused("--queue needs --owner NAME")
        if args[0] in ("run", "launch") and "--desktop" in args:
            i = args.index("--desktop")
            desktop = args[i + 1] if i + 1 < len(args) else None
            flags = args[1:i] + args[i + 2:]
            allowed = {"--park", "--emu", "--force"} if args[0] == "run" else set()
            if desktop in ("background", "current") and set(flags) <= allowed and len(set(flags)) == len(flags):
                refuse_without_skse()
                if skyrim_paths.mo2_gone():
                    print(skyrim_paths.mo2_gone(), file=sys.stderr, flush=True)
                if args[0] == "launch":
                    print(json.dumps(cmd_launch(desktop), indent=2))
                    return 0
                if queue:
                    turn = wait_for_turn(CLAIM_OWNER, desktop, queue["reason"], queue["approved_at"], queue["timeout"],
                                         files=queue["files"], game_files=queue["game_files"], undisturbed=queue["undisturbed"])
                    if queue["hold"]:
                        again = " ".join(["run", "--desktop", desktop] + list(flags) + ["--owner", CLAIM_OWNER]) + without
                        if "--emu" in flags and desktop == "background" and not (load_state() or {}).get("emu"):
                            # `run --desktop background --emu` refuses until the driver is in place (it needs Steam
                            # closed, the background desktop needs it open): name those steps first (round-2 N7).
                            again = ("close Steam, `bash tools/vr-headless.sh on{2} --owner {0}` and `bash tools/"
                                     "vr-headless.sh emu on --owner {0}`, open Steam, then `bash tools/vr-headless.sh "
                                     "{1}`".format(CLAIM_OWNER, again, " --park" if "--park" in flags else ""))
                        else:
                            again = "run `bash tools/vr-headless.sh {}`".format(again)
                        release = "release each slot: python tools/shared_claims.py release SLOT --owner {}".format(
                            CLAIM_OWNER)
                        listed = turn.get("files") or turn.get("game_files")     # also what the user's own list added
                        print(json.dumps({"held": True, "exit": 10, "next": "reconfirm with the user, then "
                                          "{} (same owner and flags, without --queue/--hold) within 30 minutes"
                                          .format(again),
                                          "if_declined": ("python tools/shared_claims.py restore --owner {}, then "
                                                          .format(CLAIM_OWNER) if listed else "") + release}))
                        return 10
                restored = True
                try:
                    code = cmd_run(desktop, park="--park" in flags, emu="--emu" in flags, force="--force" in flags)
                finally:                  # also covers the reconfirmed run after `--queue --hold`
                    if not RESTORE_UNFINISHED:    # an unfinished restore keeps the turn (cmd_run said so)
                        # With --queue nobody could stage anything between the turn and the start.
                        early = queue and nothing_sealed(CLAIM_OWNER)
                        restored = give_turn_back(CLAIM_OWNER) if early else finish_turn(CLAIM_OWNER)
                # A run whose listed files were not restored is not a success, whatever the game did (4.5.0 review
                # F4; skyrim-launch.py returns 3 the same way).
                return 3 if code == 0 and not restored else code
    except Refused as e:
        print("ERROR: {}".format(e), file=sys.stderr)
        return 2
    except ProcessReadError as e:
        print("ERROR: {}; nothing was assumed about running processes".format(e), file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, OSError) as e:   # skyrim-paths.env unreadable, a vrsettings that is not
        print("ERROR: {}".format(e), file=sys.stderr)  # JSON, a desktop/process call the OS refused
        return 2
    except Exception as e:     # silent-ok: printed and exit 2. shared_claims.Refused (a seal or restore-pending refusal,
        if type(e).__name__ != "Refused":     # 4.5.0 review nit) is its own class; anything else propagates as before
            raise
        print("ERROR: {}".format(e), file=sys.stderr)
        return 2
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
