#!/usr/bin/env python3
"""Talk to DevBench only when the game answering is YOUR game.

DevBench's port (8921 on VR, 8920 on SE/AE; $DEVBENCH_PORT or DevBench's runtime.json when set) belongs to whichever
game is
running. A helper that outlives its own run (a wait loop, a retry, a follow-up script) would otherwise drive the next
session's game: a leftover loop once loaded a save into another session's benchmark. Every call here first reads
GET /api/health (answered off the main thread) and refuses unless its `pid` is the game process your session launched.

    python tools/devbench_own.py pid [--creator PID]          # the game pid of the active vr-headless or
                                                              # skyrim-launch session
    python tools/devbench_own.py check --pid N                # exit 0 if DevBench is that game, 1 if not / no game
    python tools/devbench_own.py call TOOL JSON --pid N       # POST /api/tool/TOOL only if DevBench is that game

`pid` reads vr-headless's state file (<toolkit>/.claude/backups/vr-headless/state.json, or $VR_HEADLESS_DIR) and
returns the SkyrimVR process its session recorded; on SE/AE it reads skyrim-launch's session file
(<toolkit>/.claude/backups/skyrim-launch/session.json, or $SKYRIM_LAUNCH_DIR) instead. With --creator it also requires
that the session was started by that launcher process (creator_pid), so a session started by someone else is never
mistaken for yours. Python
callers: `from devbench_own import guard, call`.
Exit codes: 0 ok, 1 refused (not your game / no game / no active session), 2 usage or unreadable state.
"""
import argparse
import json
import sys
from pathlib import Path
from urllib.request import Request, urlopen

import os

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE = ROOT / ".claude" / "backups" / "vr-headless"       # vr-headless.py DEFAULT_DIR; $VR_HEADLESS_DIR wins
FLAT_STATE = ROOT / ".claude" / "backups" / "skyrim-launch"       # skyrim-launch.py's session; $SKYRIM_LAUNCH_DIR wins


def _game_root():
    """The game folder (skyrim_paths: $SKYRIM_GAME_ROOT, skyrim-paths.env, else the toolkit's folder)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import skyrim_paths
        return Path(skyrim_paths.game_root(toolkit=ROOT)[0])
    except (ImportError, ValueError, OSError):
        return ROOT


def _port():
    """$DEVBENCH_PORT, else DevBench's runtime.json, else the runtime's default: 8921 on VR, 8920 on SE/AE."""
    if os.environ.get("DEVBENCH_PORT", "").isdigit():
        return int(os.environ["DEVBENCH_PORT"])
    game = _game_root()
    try:
        return int(json.loads((game / "Data/SKSE/Plugins/devbench/runtime.json").read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return 8920 if (game / "SkyrimSE.exe").is_file() and not (game / "SkyrimVR.exe").is_file() else 8921


BASE = "http://127.0.0.1:%d" % _port()


class NotYours(Exception):
    """The game on DevBench's port is not the expected one (or there is none)."""


def session_pid(creator=None, state_dir=None, flat_dir=None):
    """The game pid recorded by the active vr-headless session (its state.json; `off` closes that file), or on SE/AE
    by the active skyrim-launch run (its session.json, removed when the run ends)."""
    folder = Path(state_dir or os.environ.get("VR_HEADLESS_DIR") or DEFAULT_STATE)
    path = folder / "state.json"
    if not path.is_file():
        flat = Path(flat_dir or os.environ.get("SKYRIM_LAUNCH_DIR") or FLAT_STATE) / "session.json"
        if not flat.is_file():
            raise NotYours("no active vr-headless or skyrim-launch session")
        session = json.loads(flat.read_text(encoding="utf-8"))
        if creator is not None and session.get("creator_pid") != int(creator):
            raise NotYours("the active session was started by process %s, not %s" % (session.get("creator_pid"),
                                                                                    creator))
        if not isinstance(session.get("pid"), int):
            raise NotYours("the active session has not recorded its game yet")
        return session["pid"]
    session = json.loads(path.read_text(encoding="utf-8")).get("session") or {}
    if creator is not None and session.get("creator_pid") != int(creator):
        raise NotYours("the active session was started by process %s, not %s" % (session.get("creator_pid"), creator))
    games = [p for p in session.get("processes") or [] if p.get("ProcessName") == "SkyrimVR"]
    if not games:
        raise NotYours("the active session has not recorded its game yet")
    return int(games[-1]["Id"])


def health(timeout=3):
    try:
        with urlopen(BASE + "/api/health", timeout=timeout) as answer:
            return json.load(answer)
    except OSError as error:
        raise NotYours("DevBench is not answering: %s" % error)


def guard(pid, read=health):
    """Raise NotYours unless the game answering on DevBench's port is process `pid`."""
    state = read()
    answered = state.get("pid") if isinstance(state, dict) else None
    if not isinstance(answered, int) or answered != int(pid):
        raise NotYours("DevBench (%s) is game pid %s, not %s: refusing" % (BASE, answered, pid))
    return state


def call(tool, body, pid, timeout=30, read=health):
    guard(pid, read)
    request = Request("%s/api/tool/%s" % (BASE, tool), json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=timeout) as answer:
        return json.load(answer)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pid")
    p.add_argument("--creator", type=int)
    p = sub.add_parser("check")
    p.add_argument("--pid", type=int, required=True)
    p = sub.add_parser("call")
    p.add_argument("tool")
    p.add_argument("body")
    p.add_argument("--pid", type=int, required=True)
    p.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        if args.command == "pid":
            result = {"pid": session_pid(args.creator)}
        elif args.command == "check":
            result = guard(args.pid)
        else:
            result = call(args.tool, json.loads(args.body), args.pid, args.timeout)
    except NotYours as error:
        print(json.dumps({"refused": str(error)}))
        return 1
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"error": "%s: %s" % (type(error).__name__, error)}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
