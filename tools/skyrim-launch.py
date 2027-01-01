#!/usr/bin/env python3
"""skyrim-launch -- start flat Skyrim (Special Edition / Anniversary Edition) for a test, through the shared launch
queue. The SE/AE counterpart of tools/vr-headless.py (Skyrim VR), with the same queue contract.

    python tools/skyrim-launch.py run --owner NAME --queue [--test-file PATH]... [--game-file PATH]...
                                       [--approved-at WHEN] [--reason TEXT] [--queue-timeout MIN] [--undisturbed] [--hold]
                                       [--vanilla]
    python tools/skyrim-launch.py run --owner NAME [--vanilla]     # after --hold, once the user has reconfirmed

`run` owns the session:
 1. It refuses on a Skyrim VR install (use vr-headless) and without SkyrimSE.exe. While any Skyrim, SKSE loader or SteamVR
    process runs, a queued run waits; a run without --queue refuses.
 2. It waits for its turn in the shared launch queue (tools/shared_claims.py), which claims both shared slots for
    NAME. At most 480 minutes: an approval does not last longer (--queue-timeout asks for less). `--undisturbed` is for a run
    that measures frame rates: others then keep heavy work away. The files listed with --test-file (other files the test changed) and --game-file (files the game itself
    rewrites during the run that must go back, e.g. SkyrimNet's settings; never saves) are backed up when the turn
    starts. `--hold` stops at the turn (exit 10) for a launch the user reconfirms; the reconfirmed run then goes
    WITHOUT --queue and takes over the held turn (a second turn would back the files up again).
 3. It seals the listed files and starts the game: skse64_loader.exe, and refuses without it (`--vanilla`
    starts SkyrimSE.exe, for a test without SKSE). The game opens its window on the CURRENT desktop and may take focus: tell the user
    before the launch. DevBench answers on port 8920 (or the port in Data/SKSE/Plugins/devbench/runtime.json).
 4. It waits until the game exits (a Steam relaunch of the game is followed), then restores the listed files
    (keeping other sessions' edits) and releases the turn. Only a game process that closed within a minute of
    starting is treated as Steam's DRM restart; after a session that ran, a newly started game is never adopted. A restore that does not finish keeps the turn, so no
    other session launches on a half-restored install; finish it with
    `python tools/shared_claims.py restore --owner NAME`.
End a session early through DevBench (`bash tools/devbench-cli.sh exec qqq`, gated) or by closing the game; `run`
notices the exit and cleans up.

Approval: the queue decides WHEN a launch runs, never WHETHER. Ask the user before every launch (agent
instructions, "Game launch approval").

Not verified against a running SE/AE game by the toolkit's own tests (they use a fake game folder and fake
processes); report what you observe.

Exit: 0 the game ran and the files were restored; 2 refused or usage; 3 the turn is kept (the restore did not
finish, or a game is still running); 4 no game appeared (files restored, turn released); 10 held at the turn.
Windows only (it reads the Windows process list; elsewhere it refuses before queueing). A Steam build refuses
while the Steam client is not running.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

GAME_EXE = "SkyrimSE.exe"            # Steam SE and AE, and GOG AE
LOADER = "skse64_loader.exe"
VR_EXE = "SkyrimVR.exe"
FIND_GAME_S = 180.0                  # how long after starting to wait for SkyrimSE.exe to appear
RELAUNCH_S = 45.0                    # after the first game process exits, how long to look for Steam's relaunch
RELAUNCH_IF_UNDER_S = 60.0           # only a game process that closed this soon can be Steam's DRM restart
TOUCH_EVERY_S = 60.0
CREATE_NO_WINDOW = 0x08000000
STATE_DIR = TOOLS.parent / ".claude" / "backups" / "skyrim-launch"   # $SKYRIM_LAUNCH_DIR wins; read by devbench_own.py

USAGE = ("usage: python tools/skyrim-launch.py run --owner NAME --queue [--test-file PATH]... [--game-file PATH]... "
         "[--approved-at WHEN] [--reason TEXT] [--queue-timeout MIN] [--hold] [--vanilla] [--without-mo2-mods]\n"
         "       python tools/skyrim-launch.py run --owner NAME [--vanilla]    (after --hold, once the user confirms)\n"
         "       python tools/skyrim-launch.py run --owner NAME --parent-turn [--vanilla]    (started by the process that "
         "holds the turn and restores and releases it afterwards)")


class Refused(Exception):
    pass


def _vr():
    """tools/vr-headless.py, for the launch-queue helpers both launchers share (wait_for_turn, seal_test_files,
    restore_test_files, release_queued_claims, claim_live_test, refuse_foreign_claims)."""
    spec = importlib.util.spec_from_file_location("vr_headless_queue", TOOLS / "vr-headless.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def game_dir() -> Path:
    import skyrim_paths
    try:
        return Path(skyrim_paths.game_root()[0])
    except ValueError as e:
        raise Refused(str(e))


def refuse_wrong_game(root: Path) -> Path:
    """The game's own program in ROOT, or Refused: VR has its own launcher; LE is not supported."""
    if (root / VR_EXE).is_file():
        raise Refused("{} is a Skyrim VR install: start it with `python tools/vr-headless.py run --desktop <choice> "
                      "--owner NAME --queue`".format(root))
    game = root / GAME_EXE
    if not game.is_file():
        raise Refused("no {} in {}: this launcher is for Skyrim Special Edition / Anniversary Edition (set "
                      "SKYRIM_GAME_ROOT if the game is elsewhere)".format(GAME_EXE, root))
    return game


def pick_program(root: Path, vanilla: bool) -> Path:
    """The program to start, or Refused with the reason. Never the plain game in place of a missing loader: no SKSE plugin
    would be loaded, and the result would look like any other."""
    game, loader = refuse_wrong_game(root), root / LOADER
    if vanilla:
        return game
    if not loader.is_file():
        raise Refused("no {} in {}: the game would start without SKSE, so no SKSE plugin, DevBench included, would be loaded. Install "
                      "SKSE for this game version in the game folder, or add --vanilla for a test without it. SKSE does not exist for "
                      "the Epic and Game Pass versions".format(LOADER, root))
    return loader


def game_processes() -> list:
    """[(pid, start)] for every running SkyrimSE.exe. A failed read raises Unknown (never 'not running')."""
    import shared_claims
    try:
        result = subprocess.run(["tasklist", "/FI", "IMAGENAME eq " + GAME_EXE, "/FO", "CSV", "/NH"],
                                capture_output=True, text=True, check=True, timeout=20,
                                creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise shared_claims.Unknown("the process list could not be read: {}".format(e)) from e
    import csv
    import io
    out = []
    for row in csv.reader(io.StringIO(result.stdout)):
        if len(row) > 1 and row[0].casefold() == GAME_EXE.casefold():
            pid = int(row[1])
            start = shared_claims.process_start(pid)
            if start:
                out.append((pid, start))
    return out


def started_after(entries, since: float) -> list:
    """The entries whose process started at or after `since` (epoch seconds), newest first."""
    import shared_claims
    floor = datetime.fromtimestamp(since - 2, tz=timezone.utc)
    found = []
    for pid, start in entries:
        when = shared_claims.parse(start)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when >= floor:
            found.append((when, pid, start))
    return [(pid, start) for _, pid, start in sorted(found, reverse=True)]


def find_game(since: float, timeout: float, touch, sleep=time.sleep, clock=time.monotonic, exclude=()):
    """The SkyrimSE.exe this run started (the newest started since `since`, not one in `exclude`), or None after
    `timeout` seconds."""
    import shared_claims
    deadline = clock() + timeout
    while True:
        try:
            found = [g for g in started_after(game_processes(), since) if g not in exclude]
        except shared_claims.Unknown:
            found = []
        if found:
            return found[0]
        if clock() >= deadline:
            return None
        touch()
        sleep(2.0)


def wait_for_exit(pid, start, touch, sleep=time.sleep, clock=time.monotonic) -> None:
    """Return once the process (this PID AND this start time) has exited. An unreadable check is not an exit."""
    import shared_claims
    last = clock()
    while True:
        try:
            if not shared_claims.process_alive(pid, start):
                return
        except shared_claims.Unknown:
            pass
        if clock() - last >= TOUCH_EVERY_S:
            touch()
            last = clock()
        sleep(2.0)


def steam_running() -> bool:
    """Is the Steam client running? A failed read raises Unknown."""
    import shared_claims
    try:
        result = subprocess.run(["tasklist", "/FI", "IMAGENAME eq steam.exe", "/FO", "CSV", "/NH"],
                                capture_output=True, text=True, check=True, timeout=20,
                                creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise shared_claims.Unknown("the process list could not be read: {}".format(e)) from e
    return "steam.exe" in result.stdout.casefold()


def refuse_without_steam(root: Path) -> None:
    """A Steam build started while Steam is closed waits for Steam to start (and log in, or update), and may come up
    after this run has given its turn back, or restart without SKSE. Refuse before queueing instead."""
    import shared_claims
    if not (root / "steam_api64.dll").is_file():
        return                                  # GOG / Epic builds do not need the Steam client
    try:
        running = steam_running()
    except shared_claims.Unknown as e:
        raise Refused("cannot tell whether Steam is running ({}); not launching".format(e))
    if not running:
        raise Refused("this is a Steam build and Steam is not running: ask the user to start Steam first")


def game_still_running() -> bool:
    """True while any Skyrim, SKSE loader or SteamVR process runs, or when that cannot be checked."""
    import shared_claims
    try:
        return bool(shared_claims.running_games())
    except shared_claims.Unknown:
        return True


def refuse_running_game() -> None:
    import shared_claims
    try:
        running = shared_claims.running_games()
    except shared_claims.Unknown as e:
        raise Refused("cannot tell whether a game is running ({}); not launching".format(e))
    if running:
        raise Refused("already running: {}; close it first (never stop someone else's game)".format(
            ", ".join(running)))


def state_dir() -> Path:
    return Path(os.environ["SKYRIM_LAUNCH_DIR"]) if os.environ.get("SKYRIM_LAUNCH_DIR") else STATE_DIR


def record_session(owner, pid, start) -> None:
    """Write the running game's pid where `devbench_own.py pid` finds it (atomic; a failure only warns)."""
    folder = state_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / "session.json.tmp"
        tmp.write_text(json.dumps({"owner": owner, "pid": pid, "start": start, "creator_pid": os.getpid()}) + "\n",
                       encoding="utf-8")
        os.replace(str(tmp), str(folder / "session.json"))
    except OSError as e:
        print("note: the session file was not written ({}); devbench_own.py pid will not find this game".format(e),
              file=sys.stderr)


def clear_session() -> None:
    """Remove the session file when this run wrote it."""
    path = state_dir() / "session.json"
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("creator_pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def devbench_port(root: Path) -> int:
    runtime = root / "Data" / "SKSE" / "Plugins" / "devbench" / "runtime.json"
    try:
        return int(json.loads(runtime.read_text(encoding="utf-8")).get("port") or 8920)
    except (OSError, ValueError, TypeError, AttributeError):
        return 8920


def holds_queued_turn(owner) -> bool:
    """True when `owner` holds both shared slots from a queue turn (a `--hold` that the user reconfirmed)."""
    import shared_claims
    try:
        ledger = shared_claims.Ledger(shared_claims.write_ledger_path(owner=owner))
    except (shared_claims.Refused, OSError, ValueError) as e:
        raise Refused("the launch ledger cannot be read ({}); not launching".format(e))
    return all(ledger.value.get(slot) == owner
               and str((ledger.details(slot) or {}).get("reason", "")).startswith("queued launch")
               for slot in shared_claims.SLOTS)


def run(owner, files, game_files, approved_at, reason, timeout_min, hold, vanilla, vr=None,
        popen=subprocess.Popen, sleep=time.sleep, clock=time.monotonic, now=time.time, queue=True,
        parent_turn=False, without_mo2_mods=False, undisturbed=False) -> int:
    import skyrim_paths
    root = game_dir()
    refuse_wrong_game(root)
    missing = "" if without_mo2_mods else skyrim_paths.mo2_mods_missing()
    if missing:                             # told now, not after hours in the queue, and before a loader that only MO2 shows
        raise Refused(missing)
    program = pick_program(root, vanilla)
    if skyrim_paths.mo2_gone():
        print(skyrim_paths.mo2_gone(), file=sys.stderr, flush=True)
    if not queue:                           # a queued run waits for a running game to close: that is what the queue is for
        refuse_running_game()
    refuse_without_steam(root)              # told now, not after hours
    vr = vr or _vr()
    vr.PARENT_TURN = bool(parent_turn)      # `--parent-turn`: claim_live_test joins the parent's turn (issue #95)
    if queue:
        vr.wait_for_turn(owner, "current", reason, approved_at, timeout_min, files=files, game_files=game_files,
                         undisturbed=undisturbed)
    elif not holds_queued_turn(owner):
        # Without --queue only a turn this owner already holds (a reconfirmed --hold) may launch. Taking a second
        # turn would back the listed files up again after the test changed them and orphan the first backup
        # (review 2026-12-09).
        raise Refused("{} holds no queued turn: run with --queue".format(owner))
    if hold:
        listed = bool(files or game_files)
        print(json.dumps({"held": True, "exit": 10,
                          "next": "reconfirm with the user, then run: python tools/skyrim-launch.py run --owner {}{} "
                                  "within 30 minutes (same owner, WITHOUT --queue/--hold: the held turn already "
                                  "holds the listed files)".format(owner, (" --vanilla" if vanilla else "") + (" --without-mo2-mods" if without_mo2_mods else "")),
                          "if_declined": ("python tools/shared_claims.py restore --owner {0}, then release each "
                                          "slot: python tools/shared_claims.py release SLOT --owner {0}" if listed else
                                          "release each slot: python tools/shared_claims.py release SLOT --owner {0}")
                                         .format(owner)}))
        return 10
    if queue:                               # the wait can be long: what was true before it is looked at again
        try:
            refuse_running_game()
            refuse_without_steam(root)
            claimed = vr.claim_live_test(owner)
        except BaseException:
            give_turn_back(vr, owner, sleep)
            raise
    else:
        claimed = vr.claim_live_test(owner)

    def touch():
        vr.touch_claim(owner)

    started = appeared = kept = False
    try:
        vr.seal_test_files(owner)
        since = now()
        popen([str(program)], cwd=str(root), creationflags=CREATE_NO_WINDOW,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started = True
        print(json.dumps({"started": str(program), "devbench_port": devbench_port(root)}), flush=True)
        game = find_game(since, FIND_GAME_S, touch, sleep=sleep, clock=clock)
        if game is None:
            print("WARNING: no {} appeared within {:.0f} s of starting {}".format(GAME_EXE, FIND_GAME_S, program.name),
                  file=sys.stderr)
        followed = []
        while game is not None:
            appeared = True
            followed.append(game)
            print(json.dumps({"game": {"pid": game[0], "start": game[1]}}), flush=True)
            record_session(owner, game[0], game[1])
            began = clock()
            wait_for_exit(game[0], game[1], touch, sleep=sleep, clock=clock)
            if clock() - began >= RELAUNCH_IF_UNDER_S:
                break                       # a session that ran ended; a game started now is someone else's
            # A game process that closed within a minute is what Steam's DRM restart looks like: follow the new one
            # (started since this launch, and not one already followed).
            game = find_game(since, RELAUNCH_S, touch, sleep=sleep, clock=clock, exclude=followed)
        print(json.dumps({"exited": True}), flush=True)
    finally:
        clear_session()
        if started and game_still_running():
            # A game that came up late or was not followed: never restore or give the turn back under a running game.
            kept = True
            print("WARNING: a Skyrim process is still running, so {0}'s turn is KEPT and nothing was restored. Once "
                  "every game has closed: `python tools/shared_claims.py restore --owner {0}` (if files were listed), "
                  "then release each slot".format(owner), file=sys.stderr)
            say_restoration_unfinished(owner, "once every game has closed")
        elif parent_turn and (parent := vr.parent_still_holds(owner)) is not None:
            # A runner that took the turn itself started this launcher as its child and asked for this (issue #95):
            # it restores the listed files and releases the slots after this process has exited.
            print(json.dumps({"turn_left_to_parent": {
                "owner": owner, "pid": parent,
                "note": "the turn's listed files and slots are left to process {}, which holds the turn".format(parent)}}),
                flush=True)
        else:
            vr.restore_test_files(owner)
            if test_files_restored(owner):
                vr.release_queued_claims(owner)
                vr.release_live_test(claimed)
            else:
                kept = True
                print("WARNING: the listed files were not restored, so {}'s turn is KEPT: no other session may launch "
                      "on a half-restored install. Once the game has closed: `python tools/shared_claims.py restore "
                      "--owner {}`, then release each slot".format(owner, owner), file=sys.stderr)
                say_restoration_unfinished(owner, "once the game has closed")
        if parent_turn:
            # Last: until here this run's record kept other sessions off the turn's files (a parent that is gone left
            # the restore to this run).
            vr.leave_parent_turn(owner)
    if kept:
        return 3
    return 0 if appeared else 4


def give_turn_back(vr, owner, sleep=time.sleep) -> None:
    """A queued run that got its turn and then may not start: put its listed files back and free the slots, as after a run.
    Files are never put back under a running game, so with listed files this waits for one to close."""
    said = False
    while turn_lists_files(owner) and game_still_running():
        if not said:
            print("this run does not start, and a game runs: its listed files are put back and its turn is given back when that "
                  "game has closed", file=sys.stderr, flush=True)
            said = True
        sleep(5)
    vr.restore_test_files(owner)
    if test_files_restored(owner):
        vr.release_queued_claims(owner)
    else:
        say_restoration_unfinished(owner, "once the game has closed")


def say_restoration_unfinished(owner, when) -> None:
    """The kept turn as a line a parent process can read. vr-headless.py prints the same key, where the exit code
    cannot carry it, so a runner that starts either launcher looks for one thing. It names the restore only for a
    turn that listed files: without any, `restore` refuses, and the line would ask for something that cannot be
    done."""
    step = ("python tools/shared_claims.py restore --owner {0}, then release each slot" if turn_lists_files(owner) else
            "release each slot (python tools/shared_claims.py release SLOT --owner {0})").format(owner)
    print(json.dumps({"restoration_unfinished": {
        "owner": owner, "next": "{}: {}; do not release the turn before that".format(when, step)}}), flush=True)


def turn_lists_files(owner) -> bool:
    """True when the turn backed up listed files (or that cannot be read: `restore` then says so itself)."""
    import shared_claims
    try:
        return bool(shared_claims.test_files(owner, path=str(shared_claims.write_ledger_path(owner=owner))))
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError):
        return True


def test_files_restored(owner) -> bool:
    """True when the turn holds no listed files, or their restore finished."""
    import shared_claims
    try:
        held = shared_claims.test_files(owner, path=str(shared_claims.write_ledger_path(owner=owner)))
    except (shared_claims.Refused, shared_claims.Unknown, OSError, ValueError):
        return False
    return not held or bool(held.get("restored"))


def main(argv) -> int:
    args = list(argv)
    if not args or args[0] != "run":
        print(USAGE, file=sys.stderr)
        return 2
    args = args[1:]
    opts = {"owner": None, "files": [], "game_files": [], "approved_at": None, "reason": "skyrim-launch run",
            "timeout": 480, "hold": False, "vanilla": False, "queue": False, "undisturbed": False}
    i = 0
    try:
        while i < len(args):
            a = args[i]
            if a in ("--queue", "--hold", "--vanilla", "--parent-turn", "--without-mo2-mods", "--undisturbed"):
                opts[a[2:].replace("-", "_")] = True
                i += 1
                continue
            if a not in ("--owner", "--test-file", "--game-file", "--approved-at", "--reason", "--queue-timeout"):
                raise ValueError("unknown option {}".format(a))
            value = args[i + 1]
            if a == "--owner":
                opts["owner"] = value
            elif a == "--test-file":
                opts["files"].append(value)
            elif a == "--game-file":
                opts["game_files"].append(value)
            elif a == "--approved-at":
                opts["approved_at"] = value
            elif a == "--reason":
                opts["reason"] = value
            else:
                opts["timeout"] = int(value)
            i += 2
    except (IndexError, ValueError) as e:
        print("skyrim-launch: {}\n{}".format(e, USAGE), file=sys.stderr)
        return 2
    if not opts["owner"]:
        print("skyrim-launch: a launch needs --owner NAME\n" + USAGE, file=sys.stderr)
        return 2
    if opts.get("parent_turn") and opts["queue"]:
        print("skyrim-launch: --parent-turn is for a run under a turn its parent process already holds; it does not go "
              "with --queue\n" + USAGE, file=sys.stderr)
        return 2
    if not opts["queue"] and (opts["hold"] or opts["files"] or opts["game_files"] or opts["approved_at"] or opts["undisturbed"]):
        print("skyrim-launch: --hold, --test-file, --game-file, --approved-at and --undisturbed go with --queue; a reconfirmed "
              "run after --hold uses only --owner (and --vanilla)\n" + USAGE, file=sys.stderr)
        return 2
    try:
        return run(opts["owner"], opts["files"], opts["game_files"], opts["approved_at"], opts["reason"],
                   opts["timeout"], opts["hold"], opts["vanilla"], queue=opts["queue"],
                   parent_turn=opts.get("parent_turn", False), without_mo2_mods=opts.get("without_mo2_mods", False),
                   undisturbed=opts["undisturbed"])
    except Refused as e:
        print("REFUSED: {}".format(e), file=sys.stderr)
        return 2
    except Exception as e:                       # the vr-headless helpers raise their own Refused
        if type(e).__name__ == "Refused":
            print("REFUSED: {}".format(e), file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
