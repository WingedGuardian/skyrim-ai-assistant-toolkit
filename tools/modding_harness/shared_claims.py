#!/usr/bin/env python3
"""Shared ownership claims: who holds a shared slot, since when, and whether that holder is still alive.

Several agent sessions share one install. Before one of them changes shared configuration or runs a live test, it
claims a SLOT in a small JSON ledger; the others leave that work alone until the slot is free again. A slot holding
only a name cannot say whether its holder is still working, so a claim made through this module also records:

    claim_details["slot:<slot>"] = {owner, kind, pid, pid_start, session, reason, claimed_at, last_activity}

The slot key itself stays a plain owner string (or null), so tools that only read the slot keep working.

Another session may release someone else's claim ONLY when all of these hold (`status` verdict quiet-releasable):
  1. the recorded holding process, if one was recorded, is not running (same PID and start time);
  2. no game, VR or loader process is running;
  3. at least QUIET_MINUTES have passed since the claim's last activity.
A PLAY claim (user ruling 2026-12-04) skips rule 3: `bind_play` hands a queue turn to the game its holder started
for the USER to play. That session changes nothing that has to be restored, so its work ends when that game closes:
once the bound game process has exited (same PID and start time) and no game, VR or loader runs, the claim is
quiet-releasable at once.
A claim kept for a run whose restoration failed (`mark_restore_pending`, user ruling 2026-12-08) is
`restore-unfinished` while the run's state file exists: never released by age, nor by its own owner (user ruling
2027-01-01); it follows the rules above again once `off` has removed that file. `release --give-up` is the way out on the
user's word.
A claim marked `await-user` (user ruling 2026-12-20) only waits for the user, which is unbounded: a queued
TEST on a private background desktop may take its slot (see await_user), and its holder claims again for its restore.
A claim with no details (written by an older tool: a name only) is `legacy-ask-owner` and is never released by age.
So are details that another tool may have outdated: every write here stamps the file's `updated` field and records
that stamp; when the file's `updated` no longer matches, some other writer changed the file since, and the details
cannot be trusted until their owner's next `claim` or `touch`. Anything that cannot be read is `unknown`, never
releasable. Every release is appended to `<ledger>.claims-log.jsonl` and remembered under `claim_releases`, so the
old owner's next `check` or `touch` says who released it and when.

A holder keeps its claim alive with `touch` (or a repeated `claim`); `check` only reads.

    python tools/shared_claims.py [--ledger FILE] status
    python tools/shared_claims.py [--ledger FILE] claim SLOT --owner NAME --reason TEXT (--pid N | --session-claim)
    python tools/shared_claims.py [--ledger FILE] touch --owner NAME
    python tools/shared_claims.py [--ledger FILE] check SLOT --owner NAME
    python tools/shared_claims.py [--ledger FILE] release SLOT --owner NAME [--give-up]
    python tools/shared_claims.py [--ledger FILE] release-stale SLOT --by NAME
    python tools/shared_claims.py [--ledger FILE] bind-play --owner NAME --pid GAME_PID   (a user's play session)
    python tools/shared_claims.py [--ledger FILE] await-user --owner NAME [--staged] [--note TEXT]
    python tools/shared_claims.py [--ledger FILE] queue | dequeue --owner NAME   (launch queue; see take_turn)
    python tools/shared_claims.py run --owner NAME --reason TEXT --desktop background|current [--approved-at WHEN]
        [--test-file P]... [--game-file P]... [--undisturbed] [--queue-timeout MIN] [--no-launch-holds] -- COMMAND...
        (a whole test run: waits for its turn, holds it while COMMAND runs, puts the files back, releases; run_command)
    python tools/shared_claims.py [--ledger FILE] seal --owner NAME      (a test's files, just before launch)
    python tools/shared_claims.py [--ledger FILE] restore --owner NAME   (after the game closed; see TEST FILES)

Which ledger: --ledger when given. Otherwise, on a machine with a launch-ledger pin
(%LOCALAPPDATA%/modding-agent-harness/shared-claims/machine-ledger.json), the pinned ledger for claim, check,
touch, release, release-stale, status, queue, seal, restore and the queue's own writes (enqueue, take_turn,
dequeue and bind-play REFUSE any other ledger there). Without a pin: $SHARED_CLAIMS_LEDGER, else the
`ledger = PATH` line of the machine-local <toolkit>/.claude/shared-claims.conf (a relative PATH is taken from the
toolkit folder), else the one ledger of this PC and user, shared-claims.json in the pin's folder: every toolkit with
this core uses it without any setup, so a Skyrim and an X4 session wait for each other. What an older version left in
<toolkit>/.claude/shared-claims.json still counts until it is released: nobody starts beside it, and its owner's
`touch`, `release` and `restore` find it there. KNOWN LIMITS: a toolkit of an older version sees only its own ledger, and
the others do not see a run that is still in it; the
Microsoft Store's Python may keep a private copy of %LOCALAPPDATA%, so use one kind of Python for all toolkits.
Lock: $SHARED_CLAIMS_LOCK, else the ledger with its suffix replaced by
`.gateway.lock` (one lock for every cooperating writer of the file).
Exit codes: 0 ok, 3 refused (the JSON on stdout says why), 2 usage, unreadable ledger or unknown state.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOLKIT_ROOT = Path(__file__).resolve().parents[2]       # the toolkit this core is vendored in (tools/modding_harness)
CONF = TOOLKIT_ROOT / ".claude" / "shared-claims.conf"
OWN_LEDGER = TOOLKIT_ROOT / ".claude" / "shared-claims.json"     # the default before every PC had one (_older_ledger)
STANDING_FILES = TOOLKIT_ROOT / ".claude" / "headless-game-files.txt"     # the user's own list (standing_game_files)
SLOTS = ("active_shared_config_owner", "active_live_test_owner")
DETAILS, RELEASES, WRITTEN = "claim_details", "claim_releases", "_written_updated"
OVERTAKES = "claim_overtakes"   # "<prior owner>|<slot key>": what a queued test did to a holder awaiting the user
QUIET_MINUTES = 30
HOLDS_SUFFIX = ".launch-holds.json"     # beside the ledger: the install's declared launch holds (launch_holds)
HOLD_GRACE = datetime.timedelta(minutes=5)   # how long a queued launcher stays under a hold no slot claim covers
LOCK_TIMEOUT = 15.0
# User rulings 2027-01-01: an approval does not wait for ever, and no run demands an amount of free memory of its own.
APPROVAL_LIMIT = datetime.timedelta(hours=8)   # from when a test began to wait
MEMORY_FLOOR_GIB = 4.0                   # "nearly gone" on a PC with 32 GiB or more; an eighth of the memory on a smaller one
RESTART_GRACE_S = 300                    # the user's game may come back after a crash or a changed setting
PLAYED = ("x4.exe", "skyrimse.exe", "skyrimvr.exe")      # the games among GAME_IMAGES
TURN_OWNER = "SHARED_CLAIMS_TURN_OWNER"  # set by `run` for its command: whose turn it runs under
RUN_POLL_S = 1.0
# Shared launches wait for X4, Skyrim (SE/AE and VR) with their SKSE loaders, and the SteamVR runtime.
GAME_IMAGES = ("x4.exe", "skyrimse.exe", "skse64_loader.exe", "skyrimvr.exe", "sksevr_loader.exe", "vrserver.exe", "vrmonitor.exe", "vrcompositor.exe",
               "vrstartup.exe", "vrwebhelper.exe", "vrdashboard.exe", "steamvr_room_setup.exe")
CREATE_NO_WINDOW = 0x08000000


def key(slot: str) -> str:
    """The details key for a slot. Never the slot name itself: other tools match '"<slot>":' and need one hit."""
    return "slot:" + slot


class Refused(Exception):
    """The claim operation is not allowed; the message says why."""


class Unknown(Exception):
    """A fact the rule needs could not be read. Never treated as 'dead' or 'not running'."""


def now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).isoformat()


def parse(value: str) -> datetime.datetime:
    moment = datetime.datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


# --------------------------------------------------------------------------- processes

def process_start(pid: int):
    """The creation time of a running PID as a string, or None when it is not running. Unknown raises."""
    if sys.platform != "win32":
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return None
        except OSError as error:
            raise Unknown("process {} could not be checked: {}".format(pid, error)) from error
        try:
            ticks = Path("/proc/{}/stat".format(int(pid))).read_text().rsplit(")", 1)[1].split()[19]
            return "ticks:" + ticks
        except (OSError, IndexError) as error:
            raise Unknown("process {} start could not be read: {}".format(pid, error)) from error
    return _windows_start(int(pid))


def _windows_start(pid: int):
    """Self-contained (the toolkit's process helpers differ between installs): OpenProcess + GetProcessTimes."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)   # QUERY_LIMITED_INFORMATION | SYNCHRONIZE
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:                                                # ERROR_INVALID_PARAMETER: no such PID
            return None
        raise Unknown("process {} could not be opened (error {})".format(pid, error))
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            raise Unknown("process {} times could not be read (error {})".format(pid, ctypes.get_last_error()))
        state = kernel32.WaitForSingleObject(handle, 0)
        if state == 0:                                                 # signalled: it has exited
            return None
        if state != 0x102:                                             # not WAIT_TIMEOUT: cannot tell
            raise Unknown("process {} state could not be read".format(pid))
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        created = datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(
            microseconds=ticks // 10)
        return stamp(created)
    finally:
        kernel32.CloseHandle(handle)


def process_image(pid: int):
    """The lower-case image name of a running PID (e.g. "x4.exe"), or None when it is not running. Unknown raises."""
    if sys.platform != "win32":
        try:
            return Path("/proc/{}/comm".format(int(pid))).read_text().strip().casefold() or None
        except FileNotFoundError:
            return None
        except OSError as error:
            raise Unknown("process {} name could not be read: {}".format(pid, error)) from error
    try:
        result = subprocess.run(["tasklist", "/FI", "PID eq {}".format(int(pid)), "/FO", "CSV", "/NH"],
                                capture_output=True, text=True, check=True, timeout=20, stdin=subprocess.DEVNULL,
                                creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unknown("the name of process {} could not be read: {}".format(pid, error)) from error
    import csv
    import io
    for row in csv.reader(io.StringIO(result.stdout)):
        if len(row) >= 2 and row[1].strip() == str(int(pid)):
            return row[0].casefold()
    return None


def process_alive(pid: int, start: str) -> bool:
    """Same PID AND same start time as recorded. Unknown raises -- including a start recorded on another platform."""
    current = process_start(pid)
    if current is None:
        return False
    if current.startswith("ticks:") != start.startswith("ticks:"):
        raise Unknown("process {} was recorded on another platform; its life cannot be checked here".format(pid))
    if current.startswith("ticks:"):
        return current == start
    return abs((parse(current) - parse(start)).total_seconds()) <= 0.001


def _parent_pids() -> dict:
    """{pid: parent pid} of every running process, from one look. {} when it cannot be read."""
    found = {}
    if sys.platform != "win32":
        try:
            entries = [entry for entry in os.scandir("/proc") if entry.name.isdigit()]
        except OSError:
            return {}
        for entry in entries:
            try:
                found[int(entry.name)] = int(Path(entry.path, "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):   # it ended meanwhile, or is not ours to read
                continue
        return found
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):                      # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)               # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def _started(pid: int):
    """When a running PID started, as a number that orders processes; None when it is not running or cannot be read."""
    try:
        start = process_start(pid)
        if start is None:
            return None
        return float(start[len("ticks:"):]) if start.startswith("ticks:") else parse(start).timestamp()
    except (Unknown, OSError, ValueError):
        return None


def ancestor_pids(pid=None, parents=None, started=_started, depth=32) -> list:
    """The pids of the processes that started PID (this process by default), nearest first. The system keeps a
    process's parent pid after that parent has exited, and the number can be given to a new process: so the chain
    ends at a 'parent' that started after its child, since it never started it. It also ends at a process that is
    not running or cannot be read, so an answer is never longer than what was seen."""
    child = os.getpid() if pid is None else int(pid)
    parents = _parent_pids() if parents is None else parents
    chain, seen, child_started = [], {child}, started(child)
    while child_started is not None and len(chain) < depth:
        parent = parents.get(child)
        if not parent or parent in seen:
            break
        parent_started = started(parent)
        if parent_started is None or parent_started > child_started:
            break
        chain.append(parent)
        seen.add(parent)
        child, child_started = parent, parent_started
    return chain


def turn_parent(owner, path=None, alive=process_alive, pid=None, ancestors=ancestor_pids):
    """The pid of the live process holding OWNER's turn when it started PID (this process by default), directly or
    through other processes; else None. That is a runner which took the turn itself and runs a launcher as its
    child: the turn, its listed files and its slots are that runner's to restore and release (issue #95). A turn
    held by PID itself, by a process that has exited, or by a live process that is no ancestor is not a parent's.
    Unknown propagates, as for any liveness question."""
    pid = os.getpid() if pid is None else int(pid)
    ledger = Ledger(Path(path) if path else _queue_ledger(owner))
    holders = set()
    for slot in SLOTS:
        details = ledger.details(slot) or {}
        held = details.get("pid")
        if (ledger.value.get(slot) == owner and _queued_turn(details) and held is not None and int(held) != pid
                and alive(int(held), str(details.get("pid_start") or ""))):
            holders.add(int(held))
    if not holders:
        return None
    return next((ancestor for ancestor in ancestors(pid) if ancestor in holders), None)


def _child_run(details) -> dict:
    """The run recorded on a turn by join_parent_turn ({"pid", "pid_start"}), or {} (also for a value that is not
    such a record: a ledger edited by hand must not end in a traceback)."""
    run = (details or {}).get("child_run")
    pid = run.get("pid") if isinstance(run, dict) else None
    return run if isinstance(pid, int) and not isinstance(pid, bool) else {}


def _refuse_second_run(ledger, owner, pid, alive) -> None:
    """Refuse process PID while a turn of the same OWNER runs in another process, by itself or as a run under it. Its slots
    are this owner's already, so PID would get a turn at once and could start a second game."""
    for slot in SLOTS:
        details = ledger.details(slot) if ledger.value.get(slot) == owner else None
        for row in (details, _child_run(details)) if _queued_turn(details) else ():
            holder = row.get("pid")
            if holder is not None and int(holder) != int(pid) and alive(int(holder), str(row.get("pid_start") or "")):
                raise Refused("{!r} already has a turn that still runs in process {}; give this run its own owner name, or, "
                              "when that process started this run, start it with --parent-turn instead of --queue".format(
                                  owner, holder))


def _queued_turn(details) -> bool:
    """True for a slot row written by a queue turn (not a claim made by hand)."""
    return bool(details) and details.get("kind") == "process" and str(details.get("reason", "")).startswith(
        "queued launch:")


def join_parent_turn(owner, pid, parent, path=None, now=None, alive=process_alive) -> list:
    """Record that process PID runs under OWNER's queued turn, which its parent process PARENT holds and keeps
    (issue #95). One run at a time: refused while another recorded run is alive, since two children of one parent
    would otherwise both prepare and launch. While the recorded run lives nobody restores the turn's files, the
    parent included, so a parent that died does not leave a running test unprotected. Returns the slots."""
    ledger_file = Path(path) if path else _queue_ledger(owner)
    now = now or now_utc()
    start = process_start(pid)
    if start is None:
        raise Refused("the process {} is not running".format(pid))
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        rows = [(slot, ledger.details(slot)) for slot in SLOTS if ledger.value.get(slot) == owner]
        rows = [(slot, d) for slot, d in rows if _queued_turn(d) and int(d.get("pid") or 0) == int(parent)]
        if not rows:
            raise Refused("{!r}'s turn is not held by process {}".format(owner, parent))
        for slot, details in rows:
            run = _child_run(details)
            if run.get("pid") is not None and int(run["pid"]) != int(pid) and alive(
                    int(run["pid"]), str(run.get("pid_start") or "")):
                raise Refused("{!r}'s turn already has a run in progress (process {}); one run at a time".format(
                    owner, run["pid"]))
        for slot, details in rows:
            details["child_run"] = {"pid": int(pid), "pid_start": start}
            details["last_activity"] = stamp(now)
        ledger.save(now)
        _log(ledger_file, {"at": stamp(now), "event": "join-parent-turn", "owner": owner, "pid": pid,
                           "parent": parent, "slots": [slot for slot, _ in rows]})
    return [slot for slot, _ in rows]


def leave_parent_turn(owner, pid, path=None, now=None) -> list:
    """Take process PID's run record off OWNER's turn (the end of a run that joined it). Another run's record stays."""
    ledger_file = Path(path) if path else _queue_ledger(owner)
    now = now or now_utc()
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        rows = [slot for slot in SLOTS if ledger.value.get(slot) == owner
                and int(_child_run(ledger.details(slot)).get("pid") or 0) == int(pid)]
        for slot in rows:
            del ledger.details(slot)["child_run"]
        if rows:
            ledger.save(now)
            _log(ledger_file, {"at": stamp(now), "event": "leave-parent-turn", "owner": owner, "pid": pid,
                               "slots": rows})
    return rows


def running_games() -> list:
    """Image names of running game/VR/loader processes. A failed read raises Unknown, never returns []."""
    if sys.platform != "win32":
        raise Unknown("the Windows game processes cannot be seen from here")
    try:
        result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=True,
                                timeout=20, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unknown("the process list could not be read: {}".format(error)) from error
    import csv
    import io
    names = [row[0].casefold() for row in csv.reader(io.StringIO(result.stdout)) if row]
    if not names:
        raise Unknown("the process list came back empty")
    return sorted({name for name in names if name in GAME_IMAGES})


def free_memory():
    """(available, total) physical memory in GiB, or None when it cannot be read: then it decides nothing."""
    if sys.platform != "win32":
        return None
    import ctypes

    class Status(ctypes.Structure):                     # MEMORYSTATUSEX
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [(name, ctypes.c_ulonglong) for name in (
            "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual",
            "ullAvailExtendedVirtual")]
    status = Status(dwLength=ctypes.sizeof(Status))
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)) or not status.ullTotalPhys:
        return None
    return status.ullAvailPhys / 2**30, status.ullTotalPhys / 2**30


def memory_floor(total) -> float:
    return min(MEMORY_FLOOR_GIB, total / 8)


def memory_holders(top=3) -> list:
    """What holds most of the memory, in words. What an agent program started counts for that program. [] when unreadable."""
    try:
        result = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=True, timeout=20,
                                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    import csv
    import io
    names, sizes, parents = {}, {}, _parent_pids()
    for row in csv.reader(io.StringIO(result.stdout)):
        digits = "".join(c for c in row[4] if c.isdigit()) if len(row) >= 5 else ""     # "12,345 K" in any language
        if digits and row[1].strip().isdigit():
            names[int(row[1])], sizes[int(row[1])] = row[0].casefold(), int(digits) / 2**20
    held = {}
    for pid, name in names.items():
        above, seen = pid, set()
        while above in names and above not in seen and names[above] not in ("claude.exe", "codex.exe", "opencode.exe"):
            seen.add(above)
            above = parents.get(above)
        agent = names.get(above) if above not in seen else None
        size, count = held.get(agent or name, (0.0, 0))
        held[agent or name] = size + sizes[pid], count + 1
    rows = sorted(held.items(), key=lambda item: -item[1][0])[:top]
    return ["{}{} about {:.1f} GiB".format(name, " ({} processes)".format(count) if count > 1 else "", size) for name, (size, count) in rows]


# --------------------------------------------------------------------------- ledger file

def _conf_ledger():
    """The `ledger = PATH` of the machine-local conf file, or None. A conf without that line raises."""
    if not CONF.is_file():
        return None
    for line in CONF.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == "ledger" and value.strip():
            path = Path(value.strip().strip('"'))
            return path if path.is_absolute() else TOOLKIT_ROOT / path
    raise ValueError("{} has no `ledger = PATH` line".format(CONF))


def machine_ledger() -> Path:
    """The ledger every toolkit on this PC shares when nothing else is configured. Made by the first claim or ticket."""
    return machine_pin_path().with_name("shared-claims.json")


def _older_ledger():
    """This toolkit's own ledger, the default of older versions, while it holds a claim or a live ticket; else None. New
    claims and tickets never go into it. What is in it still counts (older_claims) until it is released. One that
    cannot be read raises: it proves nothing."""
    if not OWN_LEDGER.is_file() or _pinned_ledger() is not None:
        return None
    try:
        ledger = Ledger(OWN_LEDGER)
        return ledger if any(ledger.value.get(slot) is not None for slot in SLOTS) or _queue(ledger) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("this toolkit's older ledger {} cannot be read ({}); it may hold a claim".format(
            OWN_LEDGER, error)) from error


def _older_way_out(owner, slots=()) -> str:
    """How OWNER ends what it has in the older ledger. The commands name that file: without it they would look in the PC's
    ledger first, where another toolkit may use the same owner name."""
    tool = 'python tools/shared_claims.py --ledger "{}" '.format(OWN_LEDGER)
    ends = ["release {}".format(slot) for slot in slots] or ["dequeue"]
    return ("`{}restore --owner \"{}\"` if it listed files, then ".format(tool, owner) if slots else "") + ", ".join(
        '`{}{} --owner "{}"`'.format(tool, end, owner) for end in ends)


def older_claims(slots=SLOTS, except_for=None) -> list:
    """[text] for each of SLOTS that is held, and each queued run, in the older ledger: a run of this toolkit that began
    before it used the ledger of this PC. Nobody starts beside it, its own owner neither: a session uses one name for all
    its runs, and other toolkits do not see that ledger. EXCEPT_FOR: an owner that only ends its run."""
    ledger = _older_ledger()
    if ledger is None:
        return []
    rows = [("{} = {!r}".format(slot, ledger.value.get(slot)), ledger.value.get(slot), [slot]) for slot in slots
            if ledger.value.get(slot) not in (None, except_for)]
    rows += [("queued: {!r}".format(ticket["owner"]), ticket["owner"], []) for ticket in _queue(ledger)
             if ticket["owner"] != except_for]
    # A waiting session reads this too. The run may still be preparing its launch: released by the waiter, both would start.
    return ["{} (in this toolkit's older ledger. That session itself ends it, nobody else does that for it: {}{})".format(
        row, _older_way_out(owner, held), ". If it is gone: `release-stale {} --by NAME`, once `status` says "
        "quiet-releasable".format(held[0]) if held else "") for row, owner, held in rows]


def _found_in_older(ledger_file: Path) -> bool:
    """LEDGER_FILE is the older ledger because a claim is still there, not because a setting or the pin names that file."""
    return ledger_file == OWN_LEDGER and _pinned_ledger() is None and not resolve_ledger()[1]


def _blocks_beside(ledger_file: Path) -> bool:
    """LEDGER_FILE is the PC's default one, so the older ledger has to be looked at as well."""
    return _same_file(ledger_file, machine_ledger())


def _default_ledger(owner=None, slot=None) -> Path:
    """The PC's ledger, or the older one for what OWNER still has only there (its claim on SLOT, when one is named)."""
    if owner is not None:
        def has(ledger):
            held = [slot] if slot else SLOTS
            return any(ledger.value.get(name) == owner for name in held) or (
                slot is None and any(ticket["owner"] == owner for ticket in _queue(ledger)))
        # The PC's first: a run in it must be able to end while the older file cannot be read.
        if OWN_LEDGER.is_file() and not has(Ledger(machine_ledger())):
            older = _older_ledger()
            if older is not None and has(older):
                return OWN_LEDGER
    return machine_ledger()


def resolve_ledger(explicit=None, owner=None, slot=None):
    """(path, configured). configured is False only for the built-in default, which may legitimately not exist. OWNER (and
    SLOT): who asks, for what is still recorded in this toolkit's older ledger (_default_ledger)."""
    if explicit:
        return Path(explicit), True
    if os.environ.get("SHARED_CLAIMS_LEDGER"):
        return Path(os.environ["SHARED_CLAIMS_LEDGER"]), True
    conf = _conf_ledger()
    if conf is not None:
        return conf, True
    pinned = _pinned_ledger()
    if pinned is not None:                                   # the machine's own choice goes before the default
        return pinned, True
    return _default_ledger(owner, slot), False


def ledger_path(explicit=None, owner=None, slot=None) -> Path:
    return resolve_ledger(explicit, owner, slot)[0]


def machine_pin_path() -> Path:
    """The per-machine file naming THE one launch ledger, outside every checkout (user ruling 2026-12-03: the only
    way to get a game open for a run is the queue). Under %LOCALAPPDATA% on Windows, else ~/.local/share."""
    if sys.platform == "win32":                             # a helper started without the variable means the same folder
        base = os.environ.get("LOCALAPPDATA") or Path(os.environ.get("USERPROFILE") or Path.home()) / "AppData" / "Local"
    else:
        base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(base) / "modding-agent-harness" / "shared-claims" / "machine-ledger.json"


def _pinned_ledger():
    """The ledger the machine pin names, None without a pin. Refused when the pin cannot be read or names none."""
    pin = machine_pin_path()
    if not pin.exists():
        return None
    try:
        named = json.loads(pin.read_text(encoding="utf-8-sig")).get("ledger")
    except (OSError, ValueError, AttributeError) as error:
        raise Refused("the machine ledger pin {} is unreadable: {}".format(pin, error)) from error
    if not isinstance(named, str) or not named.strip():
        raise Refused("the machine ledger pin {} names no ledger".format(pin))
    return Path(named)


def private_ledger_note():
    """What to tell whoever starts a launch while $SHARED_CLAIMS_LEDGER or the conf file names its ledger, else None. That
    choice holds only for toolkits set up the same way: one without it uses the ledger of this PC and starts beside the
    launch. With a pin there is nothing to say: a launch then uses the pinned ledger or is refused."""
    if _pinned_ledger() is not None:
        return None
    ledger, configured = resolve_ledger()
    if not configured or _same_file(ledger, machine_ledger()):
        return None
    return "this launch uses the queue file {}, named by {}. A toolkit without that setting uses {} and does not see it".format(
        ledger, "$SHARED_CLAIMS_LEDGER" if os.environ.get("SHARED_CLAIMS_LEDGER") else CONF, machine_ledger())


def _same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def write_ledger_path(explicit=None, owner=None) -> Path:
    """The ledger a LAUNCH-QUEUE change goes to (enqueue, dequeue, take_turn). With a machine pin, any other ledger
    is refused, whichever way it was chosen (--ledger, $SHARED_CLAIMS_LEDGER or a conf file): a private ledger gives a
    caller a turn while the real queue shows the game free (MEASURED 2026-12-03: X4 runs had used a second ledger
    since 2026-11-16). Slot claims and reads may still name any ledger EXPLICITLY (path=/--ledger: the gateway and
    tests claim slots in their own ledgers); without one, they too use the pinned ledger (_queue_ledger). No pin
    file: the usual choice (resolve_ledger)."""
    ledger, pinned = ledger_path(explicit, owner), _pinned_ledger()
    if pinned is not None and not _same_file(ledger, pinned):
        raise Refused("this machine's launch ledger is {} (pinned in {}); refusing to change {}. Use the shared "
                      "queue, not a private ledger.".format(pinned, machine_pin_path(), ledger))
    return ledger


def lock_path(ledger: Path) -> Path:
    return Path(os.environ.get("SHARED_CLAIMS_LOCK") or ledger.with_suffix(".gateway.lock"))


class _Lock:
    """Exclusive lock on byte 0 of the lock file, the same byte the other cooperating writers lock."""

    def __init__(self, path: Path, timeout: float = LOCK_TIMEOUT):
        self.path, self.timeout, self.stream = path, timeout, None

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise Refused("the folder of the launch ledger cannot be written ({}). Every toolkit on this PC shares it: {}"
                          .format(error, self.path.parent)) from error
        if self.path.is_symlink():
            raise Refused("lock file is a link: {}".format(self.path))
        self.stream = self.path.open("a+b")
        if self.stream.seek(0, 2) == 0:
            self.stream.write(b"\0")
            self.stream.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            self.stream.seek(0)
            try:
                if sys.platform == "win32":
                    import msvcrt
                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.lockf(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    self.stream.close()
                    raise Refused("the ledger lock is busy: {}".format(self.path))
                time.sleep(0.1)

    def __exit__(self, *_):
        try:
            self.stream.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.lockf(self.stream.fileno(), fcntl.LOCK_UN, 1, 0)
        finally:
            self.stream.close()


class Ledger:
    """The ledger's JSON plus the byte layout to write it back in (BOM, newline style)."""

    def __init__(self, path: Path):
        self.path = path
        if path.exists():
            raw = path.read_bytes()
            self.bom = raw.startswith(b"\xef\xbb\xbf")
            self.crlf = raw.count(b"\r\n") > raw.count(b"\n") // 2
            self.value = json.loads(raw.decode("utf-8-sig"))
        else:
            self.bom, self.crlf = False, False
            self.value = {"updated": None, **{slot: None for slot in SLOTS}}
        if type(self.value) is not dict:
            raise ValueError("the ledger is not a JSON object: {}".format(path))
        for name in (DETAILS, RELEASES, OVERTAKES):
            if name in self.value and type(self.value[name]) is not dict:
                raise ValueError("the ledger's {} is not an object: {}".format(name, path))
        if not self.trusted():
            # Another tool rewrote the file since these details were written. The trust stamp covers the whole file
            # and every save here renews it, so mark each row now: it stays untrusted through any other session's
            # write until its own owner touches or claims again (2026-12-21; the gateway rewrites slots this way).
            for slot in SLOTS:
                row = self.details(slot)
                if row is not None:
                    row.setdefault("rewritten_by_another_tool", self.value.get("updated"))

    def table(self, name) -> dict:
        return self.value.setdefault(name, {})

    def trusted(self) -> bool:
        """Whether the details were written by this module and nothing has rewritten the file since."""
        written = (self.value.get(DETAILS) or {}).get(WRITTEN)
        return written is not None and written == self.value.get("updated")

    def details(self, slot):
        row = (self.value.get(DETAILS) or {}).get(key(slot))
        return row if isinstance(row, dict) else None

    def trusted_details(self, slot) -> bool:
        """Whether SLOT's details can be believed: written here, with no other tool's rewrite since (see __init__)."""
        row = self.details(slot)
        return self.trusted() and row is not None and "rewritten_by_another_tool" not in row

    def save(self, moment) -> None:
        # Details for a free slot are always dropped; the stamp binds the remaining ones to this exact file state.
        table = self.table(DETAILS)
        for slot in SLOTS:
            if self.value.get(slot) is None:
                table.pop(key(slot), None)
        mark = moment.astimezone().isoformat(timespec="microseconds")
        self.value["updated"] = mark
        if any(key(slot) in table for slot in SLOTS):
            table[WRITTEN] = mark
        else:
            self.value.pop(DETAILS, None)     # nothing claimed: leave the file as other tools wrote it
        for name in (RELEASES, OVERTAKES):
            if not self.value.get(name):
                self.value.pop(name, None)
        text = json.dumps(self.value, indent=1, ensure_ascii=False) + "\n"
        if self.crlf:
            text = text.replace("\n", "\r\n")
        data = (b"\xef\xbb\xbf" if self.bom else b"") + text.encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix="." + self.path.name + ".")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            for attempt in range(20):        # a reader holding the file open briefly blocks a replace on Windows
                try:
                    os.replace(tmp, str(self.path))
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def _log(ledger: Path, row: dict) -> None:
    """Append to the release history. The ledger change is already made; a failed append warns, never undoes it."""
    try:
        with open(str(ledger) + ".claims-log.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as error:
        print("warning: claims log not written: {}".format(error), file=sys.stderr)


def _owner_name(owner) -> str:
    if not owner or not isinstance(owner, str) or not owner.isascii() or not owner.isprintable():
        raise Refused("an owner name must be non-empty printable ASCII")
    return owner


# --------------------------------------------------------------------------- the rule

def verdict(ledger: Ledger, slot: str, now=None, alive=process_alive, games=running_games) -> dict:
    """One slot's holder and verdict: free, live, quiet-releasable, restore-unfinished, legacy-ask-owner or
    unknown. A claim marked await-user says so in its why."""
    result = _verdict(ledger, slot, now, alive, games)
    waiting = (result.get("details") or {}).get("awaiting_user")
    if (isinstance(waiting, dict) and result["verdict"] in ("live", "quiet-releasable")
            and _not_overtakable(ledger, slot) is None):
        result["why"] = "awaiting the user since {}{}; a queued background test may take it once no game runs; {}".format(
            waiting.get("since"), " (shared files staged)" if waiting.get("staged") else "", result.get("why", ""))
    return result


def _verdict(ledger: Ledger, slot: str, now=None, alive=process_alive, games=running_games) -> dict:
    now = now or now_utc()
    owner = ledger.value.get(slot)
    row = {"slot": slot, "owner": owner}
    if owner is None:
        return dict(row, verdict="free")
    details = ledger.details(slot)
    if details is None or details.get("owner") != owner:
        return dict(row, verdict="legacy-ask-owner",
                    why="the claim records no holder or activity; ask its owner or the user")
    if not ledger.trusted_details(slot):
        return dict(row, verdict="legacy-ask-owner", details=details,
                    why="another tool rewrote the ledger since this claim was recorded; ask its owner or the user")
    row.update(details=details)
    unrestored = _unrestored(details)
    pending = _pending(details)
    if not unrestored and pending:
        # A run whose restoration failed keeps its claim until that state is cleared (`off` succeeded), even after
        # its process has exited and the quiet period has passed (user ruling 2026-12-08).
        unrestored = _not_finished(pending)
    # The holder first: a RUNNING test has not restored yet by design, and must never read as "restore-unfinished"
    # (that invites another session to restore it mid-test; 4.5.0 review A-H1). A run that joined a parent's turn is
    # that test too, whether or not the parent still lives.
    for holder, what in ((_child_run(details), "the run under this turn (process {}) is running"),
                         (details, "the holding process {} is running")):
        pid = holder.get("pid")
        if pid is None:
            continue
        try:
            if alive(int(pid), str(holder.get("pid_start") or "")):
                return dict(row, verdict="live", why=what.format(pid) + (
                    "; it restores its test files when it finishes" if unrestored else ""))
        except (Unknown, ValueError, TypeError) as error:
            return dict(row, verdict="unknown", why=str(error))
    if unrestored:
        return dict(row, verdict="restore-unfinished", why=unrestored)
    try:
        quiet = (now - parse(details["last_activity"])).total_seconds() / 60.0
    except (KeyError, TypeError, ValueError):
        return dict(row, verdict="unknown", why="the claim's last activity cannot be read")
    row["quiet_minutes"] = round(quiet, 1)
    try:
        running = games()
    except Unknown as error:
        return dict(row, verdict="unknown", why=str(error))
    if running:
        return dict(row, verdict="live", why="game or VR running: " + ", ".join(running))
    if details.get("kind") == "play" and pid is not None:
        # A user's play session restores nothing afterwards: its game closing ends it (user ruling 2026-12-04).
        return dict(row, verdict="quiet-releasable",
                    why="the play session's game {} has closed and nothing is running".format(pid))
    if quiet < QUIET_MINUTES:
        return dict(row, verdict="live", why="last activity {:.1f} min ago (< {})".format(quiet, QUIET_MINUTES))
    return dict(row, verdict="quiet-releasable",
                why="no holding process, nothing running, quiet {:.1f} min".format(quiet))


def status(path=None, now=None, alive=process_alive, games=running_games) -> list:
    ledger = Ledger(Path(path) if path else _queue_ledger())     # the queue's own ledger (4.5.0 review A-M4)
    older = _older_ledger() if _blocks_beside(ledger.path) else None
    return [dict(verdict(older, slot, now, alive, games), ledger=str(OWN_LEDGER))
            if older is not None and ledger.value.get(slot) is None and older.value.get(slot) is not None
            else verdict(ledger, slot, now, alive, games) for slot in SLOTS]


def _age(minutes: int) -> str:
    return "{} h {:02d} min".format(minutes // 60, minutes % 60) if minutes >= 60 else "{} min".format(minutes)


def _ascii(text) -> str:
    """ASCII like every other ledger text: `status` prints to consoles and pipes that cannot encode more."""
    return str(text).encode("ascii", "backslashreplace").decode("ascii")


def _is_missing(path: Path, error) -> bool:
    """Whether ERROR, from looking at PATH, proves that no such file is there: a missing file (Windows error 2) or a missing
    folder on a drive that is there (3). A share that does not answer and a drive letter this logon does not have are "not
    found" too, and prove nothing."""
    code = getattr(error, "winerror", None)
    return isinstance(error, FileNotFoundError) and (code in (None, 2) or (code == 3 and Path(path.anchor).exists()))


def _hold_markers(ledger_file: Path, now=None) -> list:
    """The declared hold files that are set, as read from disk. No ledger and no lock: callers read these BEFORE
    taking the ledger lock, because a path on a share that does not answer must not stall every other session."""
    declared = Path(str(ledger_file) + HOLDS_SUFFIX)
    if not declared.is_file():
        return []
    try:
        entries = json.loads(declared.read_text(encoding="utf-8-sig"))
        if type(entries) is not list or not all(
                type(e) is dict and isinstance(e.get("path"), str) and e["path"].strip() for e in entries):
            raise ValueError('expected a list of {"path": FILE, "note": TEXT}')
    except (OSError, ValueError) as error:
        return [{"hold": _ascii(declared), "note": "", "verdict": "unreadable",
                 "why": _ascii("the declared launch holds in {} cannot be read ({}), so no hold can be ruled out; fix "
                               "or remove that file".format(declared, error))}]
    now = now or now_utc()
    rows = []
    for entry in entries:
        marker = Path(entry["path"])
        row = {"hold": _ascii(marker), "note": _ascii(entry.get("note") or "")}
        if not marker.is_absolute():
            rows.append(dict(row, verdict="unreadable", why=_ascii(
                "the declared hold path {} is not a full path, so whether it is set would depend on who asks; "
                "declare the full path".format(marker))))
            continue
        try:
            changed = datetime.datetime.fromtimestamp(marker.stat().st_mtime, datetime.timezone.utc)
        except (OSError, ValueError) as error:
            if _is_missing(marker, error):
                continue
            rows.append(dict(row, verdict="unreadable",
                             why=_ascii("the hold file {} cannot be checked ({})".format(marker, error))))
            continue
        rows.append(dict(row, set_at=stamp(changed),
                         age_minutes=max(0, int((now - changed).total_seconds() // 60))))
    return rows


def _hold_verdicts(markers: list, ledger: Ledger, asker=None, older=None) -> list:
    """A verdict for each set hold, for `status` (ASKER None) or for ASKER's queued launch.
    - "under-claim": another session holds a slot and is not merely waiting for the user. While that lasts the hold
      cannot be told apart from that session's own, and the slot is the thing to wait for.
    - "own": ASKER holds a slot and the hold file was written after ASKER claimed it.
    - "orphaned": none of the above. Nobody is launching or writing under it and no queue wait ends it.
    Whose hold it is is never guessed from another session's claim times: only ASKER's own claim is compared, and a
    claim whose details are another owner's or have no time covers nothing. OLDER: this toolkit's older ledger, whose
    holders work too."""
    working, waiting, own_claims = set(), set(), []
    if older is not None:
        working |= {str(older.value.get(slot)) for slot in SLOTS if older.value.get(slot) not in (None, asker)}
    for slot in SLOTS:
        owner = ledger.value.get(slot)
        if not owner:
            continue
        details = ledger.details(slot) or {}
        details = details if details.get("owner") == owner else {}       # another tool's leftovers prove nothing
        if owner == asker:
            own_claims.append(details.get("claimed_at"))
        elif isinstance(details.get("awaiting_user"), dict):
            waiting.add(str(owner))
        else:
            working.add(str(owner))
    rows = []
    for marker in markers:
        row = {name: value for name, value in marker.items() if name != "set_at"}
        if row.get("verdict"):
            rows.append(row)
        elif working:
            rows.append(dict(row, verdict="under-claim", why="a slot is held by {}; while that lasts the hold counts "
                                                            "as that session's".format(", ".join(sorted(working)))))
        elif own_claims and waiting:
            rows.append(dict(row, verdict="orphaned", why="{0} holds a slot but only waits for the user, and {1} "
                             "holds one too: whose hold this is cannot be told; ask {0} or the user".format(
                                 ", ".join(sorted(waiting)), asker)))
        elif own_claims:
            set_at = parse(marker["set_at"]) + datetime.timedelta(seconds=2)      # coarse file times
            if any(_readable_time(claimed) is not None and _readable_time(claimed) <= set_at for claimed in own_claims):
                rows.append(dict(row, verdict="own", why="set while {} held its slot".format(asker)))
            else:
                rows.append(dict(row, verdict="orphaned", why="set before {0}'s current claim, so that claim does "
                                 "not cover it; if {0} set it, {0} clears it or writes it again, otherwise its owner "
                                 "or the user must clear it".format(asker)))
        elif waiting:
            rows.append(dict(row, verdict="orphaned", why="{} holds a slot but only waits for the user, so nothing "
                             "is launching or writing under the hold; ask that session or the user".format(
                                 ", ".join(sorted(waiting)))))
        else:
            rows.append(dict(row, verdict="orphaned", why="no session holds a slot, so nobody is launching or writing "
                                                          "under it; its owner or the user must clear it"))
    return rows


def _readable_time(value):
    try:
        return parse(str(value)) if value else None
    except (ValueError, TypeError):
        return None


def _hold_text(hold: dict) -> str:
    if hold["verdict"] == "unreadable":
        return hold["why"]
    return "launch hold {}{} has been set for {} and no slot claim covers it ({})".format(
        hold["hold"], " ({})".format(hold["note"]) if hold["note"] else "", _age(hold["age_minutes"]), hold["why"])


def launch_holds(path=None, now=None) -> list:
    """The declared launch holds that are set now. A launch hold is a marker file outside the two slots that tells
    sessions not to launch (a study's collector pause, an installer's do-not-start file). An install declares its
    markers in the ledger's file name plus `.launch-holds.json`: a list of {"path": FULL PATH, "note": who sets it
    and how it is cleared}. Verdicts: see _hold_verdicts ("under-claim", "orphaned", "unreadable").
    Nothing here clears a hold: only the tool that set it knows how."""
    ledger_file = Path(path) if path else _queue_ledger()
    return _hold_verdicts(_hold_markers(ledger_file, now), Ledger(ledger_file),
                          older=_older_ledger() if _blocks_beside(ledger_file) else None)


def claim(slot, owner, reason, pid=None, session=None, path=None, also_free=(), now=None) -> dict:
    """Claim SLOT for OWNER. Refuses a foreign holder (of SLOT or of any slot in also_free). Re-entrant for OWNER."""
    if slot not in SLOTS:
        raise Refused("unknown slot {!r}".format(slot))
    owner = _owner_name(owner)
    ledger_file = Path(path) if path else _queue_ledger(owner, slot)     # one default for claim and release (round-2 review)
    now = now or now_utc()
    start = process_start(pid) if pid is not None else None
    if pid is not None and start is None:
        raise Refused("the claiming process {} is not running".format(pid))
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        for name in (slot, *also_free):
            if ledger.value.get(name) not in (None, owner):
                raise Refused("{} is held by {!r}".format(name, ledger.value.get(name)))
        older = older_claims((slot, *also_free)) if _blocks_beside(ledger_file) else []
        if older:
            raise Refused("still held: " + "; ".join(older))
        if path is None and _found_in_older(ledger_file):       # renewed there: the PC's ledger has to allow it as well
            shared = Ledger(machine_ledger())
            for name in (slot, *also_free):
                if shared.value.get(name) not in (None, owner):
                    raise Refused("{} is held by {!r} in {}".format(name, shared.value.get(name), shared.path))
        previous = ledger.details(slot)
        same = (previous is not None and previous.get("owner") == owner and ledger.value.get(slot) == owner
                and previous.get("claimed_at"))
        row = {"owner": owner, "kind": "process" if pid is not None else "session", "pid": pid, "pid_start": start,
               "session": session, "reason": reason,
               "claimed_at": previous["claimed_at"] if same else stamp(now), "last_activity": stamp(now)}
        if same:
            # A re-claim keeps the turn's obligations: its backed-up files and a pending restoration stay recorded, so
            # release still refuses until they are restored, and a queued turn stays the queue's (4.5.0 review F2).
            for field in ("context", "restore_pending", "restore_pending_all", "child_run", "launch", "earlier_claim"):
                if previous.get(field):
                    row[field] = previous[field]
            if str(previous.get("reason") or "").startswith("queued launch: "):
                row["reason"] = previous["reason"]
        ledger.value[slot] = owner
        ledger.table(DETAILS)[key(slot)] = row
        ledger.table(RELEASES).pop(key(slot), None)
        overtaken = ledger.table(OVERTAKES).pop(owner + "|" + key(slot), None)
        ledger.save(now)
        _log(ledger_file, {"at": stamp(now), "event": "claim", "slot": slot, **row})
    # The note on what a queued test did while OWNER awaited the user is handed over once, here, for its restore.
    return dict(row, overtaken=overtaken) if overtaken else row


def touch(owner, path=None, now=None) -> list:
    """Record activity on every slot OWNER holds. Refuses when it holds none (it has lost its claim)."""
    ledger_file = Path(path) if path else _queue_ledger(owner)     # the queue's own ledger (re-review N6)
    now = now or now_utc()
    held = _touch_in(ledger_file, owner, now)
    if path is None and _blocks_beside(ledger_file):               # a claim from before the update ages there
        try:
            if _older_ledger() is not None:
                held += [slot for slot in _touch_in(OWN_LEDGER, owner, now) if slot not in held]
        except (Refused, OSError, ValueError):   # silent-ok: busy or unreadable; the next touch gets it, and the claim in
            pass                                 # the ledger in use is refreshed already
    if not held:
        raise Refused(_taken_message(Ledger(ledger_file), None, owner))
    return held


def _touch_in(ledger_file: Path, owner, now) -> list:
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        held = [slot for slot in SLOTS if ledger.value.get(slot) == owner and (ledger.details(slot) or {}).get(
            "owner") == owner]
        for slot in held:
            ledger.details(slot)["last_activity"] = stamp(now)
            ledger.details(slot).pop("rewritten_by_another_tool", None)     # its owner acting restores trust
        if held:
            ledger.save(now)
    return held


def bind_play(owner, game_pid, path=None, now=None) -> list:
    """Hand OWNER's queue turn to the game it started for the USER to play (user ruling 2026-12-04).

    GAME_PID must be a running game process (its image is in GAME_IMAGES), never a launcher or stub.
    OWNER must hold BOTH slots through details this module wrote (a queue turn or a claim). Each slot's holding
    process becomes GAME_PID (with its start time) and its kind "play": the claim then lives exactly as long as that
    game, and `verdict` makes it quiet-releasable as soon as the game has exited and nothing else runs, with no
    quiet period. Refuses a game process that is not running. Only for a play session: a test that must restore
    something after the game closes keeps its ordinary claim."""
    owner = _owner_name(owner)
    ledger_file = write_ledger_path(path, owner)
    now = now or now_utc()
    start = process_start(int(game_pid))
    if start is None:
        raise Refused("the game process {} is not running".format(game_pid))
    image = process_image(int(game_pid))
    if image not in GAME_IMAGES:
        # A launcher or stub that exits before the game appears would leave nothing running for a moment, and the
        # turn would read as releasable before the game started (Skyrim review 2026-12-04). Bind the game itself.
        raise Refused("process {} is {!r}, not a game process ({}); bind the game once it is running".format(
            game_pid, image, ", ".join(GAME_IMAGES)))
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        held = [slot for slot in SLOTS if ledger.value.get(slot) == owner and (ledger.details(slot) or {}).get(
            "owner") == owner]
        if held != list(SLOTS):
            raise Refused("{} must hold both slots to bind a play session; {}".format(
                owner, _taken_message(ledger, None, owner) if not held else "it holds only " + ", ".join(held)))
        for slot in SLOTS:
            row = ledger.details(slot)
            row.update(kind="play", pid=int(game_pid), pid_start=start, last_activity=stamp(now),
                       reason="play session: " + str(row.get("reason")))
            row.pop("rewritten_by_another_tool", None)     # the owner acting (checked above) restores trust
        ledger.save(now)
        _log(ledger_file, {"at": stamp(now), "event": "bind-play", "owner": owner, "pid": int(game_pid),
                           "pid_start": start})
    return held


def check(slot, owner, path=None) -> dict:
    """The holder's read-only check before an operation: refuses, naming who released it, when OWNER lost SLOT."""
    ledger = Ledger(Path(path) if path else _queue_ledger(owner, slot))
    if ledger.value.get(slot) != owner:
        raise Refused(_taken_message(ledger, slot, owner))
    return {"slot": slot, "owner": owner, "held": True}


def _taken_message(ledger, slot, owner) -> str:
    overtakes = ledger.value.get(OVERTAKES) or {}
    for name in ([slot] if slot else SLOTS):
        note = overtakes.get(owner + "|" + key(name))
        if isinstance(note, dict):
            return "{} no longer holds {}: released by {} at {} ({})".format(
                owner, name, note.get("by"), note.get("at"), note.get("why"))
    releases = ledger.value.get(RELEASES) or {}
    for name in ([slot] if slot else SLOTS):
        last = releases.get(key(name))
        if isinstance(last, dict) and last.get("prior_owner") == owner:
            return "{} no longer holds {}: released by {} at {} ({})".format(
                owner, name, last.get("by"), last.get("at"), last.get("why"))
    held = ledger.value.get(slot) if slot else None
    return "{} does not hold {}{}".format(owner, slot or "any slot", "; held by {!r}".format(held) if held else "")


def release(slot, owner, path=None, now=None, give_up=False) -> dict:
    """The owner's own release. A free slot is a no-op; a foreign holder refuses, and so does a clean-up that is not
    finished (user ruling 2027-01-01): listed files that were not put back, or a file named by mark_restore_pending that
    still exists. A runner therefore removes or renames its own file BEFORE it releases. GIVE_UP, only on the user's word:
    release although that file will never go away; it stays where it is. Listed files have a way out of their own
    (`restore --give-up`), which writes down what was not put back."""
    ledger_file = Path(path) if path else _queue_ledger(owner, slot)     # the queue's own ledger (re-review N6)
    now = now or now_utc()
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        holder = ledger.value.get(slot)
        if holder is None:
            return {"slot": slot, "released": False, "already_free": True}
        if holder != owner:
            raise Refused("{} is held by {!r}, not {!r}".format(slot, holder, owner))
        unrestored = _unrestored(ledger.details(slot))
        if unrestored:
            raise Refused(unrestored)
        _refuse_under_a_run(ledger.details(slot), slot)
        pending = _pending(ledger.details(slot))
        if pending and not give_up:
            raise Refused("{} (or with the runner that wrote that file). Only on the user's word, when it can never finish: "
                          "shared_claims.py release {} --owner {} --give-up".format(_not_finished(pending), slot, owner))
        earlier = _earlier_claim(ledger.details(slot))
        if earlier:
            ledger.table(DETAILS)[key(slot)] = dict(earlier, last_activity=stamp(now))
        else:
            ledger.value[slot] = None
        ledger.save(now)
        _log(ledger_file, {"at": stamp(now), "event": "release", "slot": slot, "owner": owner, **({"back_to": earlier.get("reason")} if earlier else {})}
             if not pending else {"at": stamp(now), "event": "release-given-up", "slot": slot, "owner": owner, "state_file": pending})
    return {"slot": slot, "released": True, **({"given_up": pending} if pending else {}), **({"back_to": earlier.get("reason")} if earlier else {})}


def _earlier_claim(details) -> dict:
    """The claim its owner held on this slot before a queue turn took it over, or {}. Releasing the turn puts it back, so a
    run never ends a claim made for other work, and meanwhile the slot says one thing: whose turn it is."""
    earlier = (details or {}).get("earlier_claim") if _queued_turn(details) else None
    return earlier if isinstance(earlier, dict) and earlier.get("owner") == details.get("owner") else {}


class StillRunning(Refused):
    """A run that joined the turn still works; the slot is released after it has ended."""


def _refuse_under_a_run(details, slot) -> None:
    run = _child_run(details)
    if run and int(run["pid"]) != os.getpid():
        try:
            alive = process_alive(int(run["pid"]), str(run.get("pid_start") or ""))
        except Unknown as error:
            raise Refused("whether process {} still runs under {} cannot be told ({})".format(run["pid"], slot, error))
        if alive:
            raise StillRunning("process {} still runs under this turn, so {} is not released".format(run["pid"], slot))


def rebind_turn(owner, pid, path=None, now=None, alive=process_alive) -> list:
    """Bind OWNER's queued turn to process PID: the run the user reconfirmed after `--hold` (exit 10), whose waiting
    process has exited. Liveness reads the recorded pid, so without this the reconfirmed run's turn reads as
    abandoned and another session could restore its files mid-test (4.5.0 re-review N2). Refused while the recorded
    process still runs; a no-op for a turn already bound to PID. Returns the slots rebound."""
    ledger_file = Path(path) if path else _queue_ledger(owner)
    now = now or now_utc()
    start = process_start(pid)
    if start is None:
        raise Refused("the process {} is not running".format(pid))
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        rows = [(slot, ledger.details(slot)) for slot in SLOTS if ledger.value.get(slot) == owner]
        rows = [(slot, d) for slot, d in rows if d is not None and d.get("kind") == "process"
                and str(d.get("reason", "")).startswith("queued launch:") and int(d.get("pid") or 0) != int(pid)]
        for slot, details in rows:
            if alive(int(details["pid"]), str(details.get("pid_start") or "")):
                raise Refused("{!r}'s turn is held by the running process {}; not taking it over".format(
                    owner, details["pid"]))
            run = _child_run(details)                   # its parent may have exited; the run is the test
            if run.get("pid") is not None and int(run["pid"]) != int(pid) and alive(
                    int(run["pid"]), str(run.get("pid_start") or "")):
                raise Refused("{!r}'s turn is not taken over while a run under it is in progress (process {})".format(
                    owner, run["pid"]))
        for slot, details in rows:
            # Keeps any rewritten_by_another_tool mark on purpose: a rebind moves the turn to the reconfirmed run's
            # process; trust comes back only when that owner touches or claims.
            details.update(pid=pid, pid_start=start, last_activity=stamp(now))
        if rows:
            ledger.save(now)
            _log(ledger_file, {"at": stamp(now), "event": "rebind", "owner": owner, "pid": pid,
                               "slots": [slot for slot, _ in rows]})
    return [slot for slot, _ in rows]


def mark_restore_pending(owner, state_file, path=None, now=None) -> list:
    """Record on every slot OWNER holds that its run's restoration is unfinished until STATE_FILE is gone: until then
    nobody releases them, OWNER included (see release). The run removes or renames STATE_FILE first, then releases.
    Several may be named, as by a runner and the launcher it starts: each has to be gone."""
    state_file = os.path.abspath(str(state_file))
    ledger_file = Path(path) if path else _queue_ledger(owner)
    now = now or now_utc()
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        held = [slot for slot in SLOTS if ledger.value.get(slot) == owner and ledger.details(slot) is not None]
        for slot in held:
            # Keeps any rewritten_by_another_tool mark on purpose: this only adds an obligation, and a row another
            # tool may have outdated stays ask-the-owner until the owner touches or claims.
            row = ledger.details(slot)
            earlier = [one for one in _obligations(row) if one != state_file]
            row["restore_pending"] = state_file                       # the newest, which older versions read
            row["restore_pending_all"] = [*earlier, state_file]
            ledger.details(slot)["last_activity"] = stamp(now)
        if held:
            ledger.save(now)
            _log(ledger_file, {"at": stamp(now), "event": "restore-pending", "owner": owner, "slots": held,
                               "state_file": str(state_file)})
    return held


def await_user(owner, staged=False, note=None, path=None, now=None) -> list:
    """Mark every slot OWNER holds as only waiting for the user (user ruling 2026-12-20). Waiting for the user to start
    or finish playing is unbounded, so it never justifies keeping a queued headless test out: while this mark stands, a
    queued TEST on a private background desktop may take the slot when no game runs (take_turn). It runs on whatever
    OWNER staged (STAGED says shared files are still swapped in), its own backup or journal puts those files back after
    it, and it leaves a note that OWNER's `check` shows and OWNER's next `claim` of the slot returns once. OWNER claims
    again for its restore; a new `claim`, or OWNER's own queued turn, clears the mark. A holder with an unfinished
    restore is never taken over, mark or not. Returns the slots marked."""
    owner = _owner_name(owner)
    ledger_file = Path(path) if path else _queue_ledger(owner)
    now = now or now_utc()
    if path is None and _found_in_older(ledger_file):
        raise Refused("{!r} holds its slot in this toolkit's older ledger, and no test starts beside that one, mark or not. "
                      "End it instead: {}".format(owner, _older_way_out(owner, [
                          slot for slot in SLOTS if Ledger(OWN_LEDGER).value.get(slot) == owner])))
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        held = [slot for slot in SLOTS if ledger.value.get(slot) == owner and ledger.details(slot) is not None
                and ledger.details(slot).get("owner") == owner]
        if not held:
            raise Refused("{!r} holds no slot with recorded details to mark as awaiting the user".format(owner))
        for slot in held:
            ledger.details(slot)["awaiting_user"] = {"since": stamp(now), "staged": bool(staged), "note": note}
            ledger.details(slot)["last_activity"] = stamp(now)
            ledger.details(slot).pop("rewritten_by_another_tool", None)     # the owner acting restores trust
        ledger.save(now)
        _log(ledger_file, {"at": stamp(now), "event": "await-user", "owner": owner, "slots": held,
                           "staged": bool(staged), "note": note})
    return held


def _not_overtakable(ledger, slot):
    """None when a queued background test may take SLOT from a holder that only awaits the user, else why not."""
    details = ledger.details(slot)
    if (details is None or details.get("owner") != ledger.value.get(slot) or not ledger.trusted_details(slot)
            or not isinstance(details.get("awaiting_user"), dict)):
        return ("not marked await-user; a holder that only waits on the user releases the slot or runs "
                "`shared_claims.py await-user --owner {}`".format(ledger.value.get(slot)))
    # Overtaking an unfinished restore would leave its originals behind the test's own backup: never.
    return _obligation(details)


def release_stale(slot, by, path=None, now=None, alive=process_alive, games=running_games) -> dict:
    """Release another session's claim, only when the rule says quiet-releasable. Logged and remembered."""
    by = _owner_name(by)
    ledger_file = Path(path) if path else _queue_ledger()     # the queue's own ledger (re-review N6)
    if _blocks_beside(ledger_file) and Ledger(ledger_file).value.get(slot) is None:       # as `status` shows it
        older = _older_ledger()
        ledger_file = OWN_LEDGER if older is not None and older.value.get(slot) is not None else ledger_file
    now = now or now_utc()
    try:                                  # the slow process list is read before the lock, which others wait on
        seen = games()
        observed = lambda: seen  # noqa: E731
    except Unknown as error:
        failure = error

        def observed():
            raise failure
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        result = verdict(ledger, slot, now, alive, observed)
        if result["verdict"] != "quiet-releasable":
            raise Refused("{} is {}: {}".format(slot, result["verdict"], result.get("why", "")))
        record = {"prior_owner": result["owner"], "by": by, "at": stamp(now), "why": result["why"],
                  "prior_details": result["details"]}
        earlier = _earlier_claim(ledger.details(slot))
        if earlier:             # only the turn has died: what its owner held before is judged by its own holder from now on
            ledger.table(DETAILS)[key(slot)] = earlier
            record["back_to"] = earlier.get("reason")
        else:
            ledger.value[slot] = None
        ledger.table(RELEASES)[key(slot)] = record
        ledger.save(now)
        _log(ledger_file, {"event": "release-stale", "slot": slot, **record})
    return dict(record, slot=slot, released=True)


# --------------------------------------------------------------------------- launch queue (2026-11-23)
#
# A FIFO of launch tickets in the same ledger, under the same lock: `ledger["launch_queue"] = [ticket, ...]`.
# A ticket is bound to the waiting process (pid + start time); a ticket whose process is gone is dropped by the next
# writer, so a dead session can never block the queue. `take_turn` claims both slots for the head ticket's owner, bound
# to that process, only when both slots are free (or already its own) and no game/VR process is running; the claim
# therefore ends by itself (quiet rule) if the process dies mid-run. Consent is recorded on the ticket (approved_at,
# desktop), never inferred: the queue decides WHEN, the user decides WHETHER.

QUEUE = "launch_queue"


def _queue(ledger: Ledger, alive=process_alive) -> list:
    """The queue with dead or malformed tickets dropped. A ticket whose life cannot be read is kept (never 'dead')."""
    raw = ledger.value.get(QUEUE) or []
    if type(raw) is not list:
        raise ValueError("the ledger's {} is not a list".format(QUEUE))
    kept = []
    for ticket in raw:
        if not isinstance(ticket, dict) or not ticket.get("owner") or ticket.get("pid") is None:
            continue
        try:
            if not alive(int(ticket["pid"]), str(ticket.get("pid_start") or "")):
                continue
        except (Unknown, ValueError, TypeError):
            pass
        kept.append(ticket)
    return kept


def _save_queue(ledger: Ledger, tickets: list) -> None:
    if tickets:
        ledger.value[QUEUE] = tickets
    else:
        ledger.value.pop(QUEUE, None)


def enqueue(owner, reason, pid, desktop, approved_at=None, session=None, path=None, now=None,
            alive=process_alive, files=None, kind="test", game_files=None, honors_holds=False, undisturbed=False) -> dict:
    """Add a ticket for OWNER bound to process PID (re-entrant for the same process: its live ticket is returned).
    HONORS_HOLDS: this launch starts the game the install's declared launch holds are about, so take_turn gives it
    no turn under a hold that no slot claim covers and refuses it after HOLD_GRACE. Every launcher of that game sets
    it, a test's own runner included: without it a runner gets its turn under someone else's hold. Other games'
    launchers and a user's play session share this queue and leave it off.
    UNDISTURBED: this run measures something (frame rates), so nothing heavy should run beside it. Beside any other test on
    a hidden desktop builds may run. Others read it from the slot's details (take_turn).
    A repeated call of the same process changes nothing on its ticket: name every file in the first one.
    A live ticket of OWNER held by ANOTHER process refuses: sharing it would hand that process's turn, bound to its
    pid, to this one, and either one's exit would remove the other's place (review 2026-12-08)."""
    owner = _owner_name(owner)
    declared = _declared_files(kind, files)
    game = _declared_files(kind, game_files or []) if kind == "test" else None
    if kind == "play" and game_files:
        raise Refused("a play session lists no test files")
    if game and len(declared) + len(game) > 1:
        try:
            _declared_module().refuse_one_file_twice(declared, game)
        except (OSError, ValueError) as error:
            raise Refused("the listed files cannot be put back after the run: {}".format(error)) from error
    ledger_file = write_ledger_path(path)
    now = now or now_utc()
    start = process_start(pid)
    if start is None:
        raise Refused("the waiting process {} is not running".format(pid))
    outer = os.environ.get(TURN_OWNER)
    if outer and turn_parent(outer, path=ledger_file, pid=pid) is not None:
        raise Refused("this process already runs under {!r}'s turn and would wait for itself; start the game with --owner {} "
                      "--parent-turn instead of queueing again".format(outer, outer))
    if _blocks_beside(ledger_file) and _default_ledger(owner) == OWN_LEDGER:
        raise Refused("{!r} still has something in this toolkit's older ledger. End it first: {}".format(
            owner, _older_way_out(owner, [slot for slot in SLOTS if Ledger(OWN_LEDGER).value.get(slot) == owner])))
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        tickets = _queue(ledger, alive)
        for position, ticket in enumerate(tickets):
            if ticket["owner"] == owner:
                if int(ticket["pid"]) != int(pid):
                    raise Refused("{!r} is already queued by process {} (ticket {}); give this run its own owner "
                                  "name".format(owner, ticket["pid"], ticket["ticket"]))
                if (ticket.get("kind", "test"), ticket.get("files") or [], ticket.get("game_files") or [],
                        bool(ticket.get("undisturbed"))) != (kind, declared or [], game or [], bool(undisturbed)):
                    raise Refused("{!r} is already queued (ticket {}) as another kind of run or with other files to put back; `dequeue "
                                  "--owner {}` first, or give this run its own owner name".format(owner, ticket["ticket"], owner))
                _save_queue(ledger, tickets)
                ledger.save(now)
                return dict(ticket, position=position + 1, of=len(tickets))
        _refuse_second_run(ledger, owner, pid, alive)
        ticket = {"ticket": "%s-%d" % (now.strftime("%Y%m%dT%H%M%S"), pid), "owner": owner, "session": session,
                  "reason": reason, "pid": pid, "pid_start": start, "desktop": desktop,
                  "approved_at": approved_at, "enqueued_at": stamp(now), "kind": kind}
        if honors_holds:
            ticket["honors_holds"] = True
        if undisturbed:
            ticket["undisturbed"] = True
        if kind == "test":
            ticket["files"] = declared
            if game:
                ticket["game_files"] = game
        tickets.append(ticket)
        _save_queue(ledger, tickets)
        ledger.save(now)
        _log(ledger_file, {"at": stamp(now), "event": "enqueue", **ticket})
    return dict(ticket, position=len(tickets), of=len(tickets))


def dequeue(owner, path=None, now=None, alive=process_alive, pid=None) -> dict:
    """Remove OWNER's ticket (a no-op when it has none). With PID, only a ticket bound to that process: a waiter
    cleaning up after itself never removes a ticket another process holds (review 2026-12-08). The CLI (a person
    cancelling a queued run) removes it whichever process holds it."""
    ledger_file = write_ledger_path(path, owner)
    now = now or now_utc()
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        tickets = _queue(ledger, alive)
        left = [t for t in tickets if t["owner"] != owner or (pid is not None and int(t["pid"]) != int(pid))]
        _save_queue(ledger, left)
        ledger.save(now)
        if len(left) != len(tickets):
            _log(ledger_file, {"at": stamp(now), "event": "dequeue", "owner": owner})
    return {"owner": owner, "removed": len(tickets) - len(left)}


def queue_status(path=None, alive=process_alive) -> list:
    ledger = Ledger(Path(path) if path else _queue_ledger())
    older = _older_ledger() if _blocks_beside(ledger.path) else None
    tickets = [dict(t, ledger=str(OWN_LEDGER)) for t in _queue(older, alive)] if older is not None else []
    return [dict(t, position=i + 1) for i, t in enumerate(tickets + _queue(ledger, alive))]


def waiting_runs(path=None, alive=process_alive, games=None) -> list:
    """queue_status, and for each run what it waits for right now and when its approval ends. Reads only: nothing of it is
    in the ledger, because a run that waits looks every few seconds for hours and must not rewrite the file each time."""
    rows = queue_status(path, alive)
    if not rows:
        return []
    try:
        running = (games or running_games)()
    except Unknown as error:
        running = None
        unread = "the process list cannot be read: {}".format(error)
    ledger = Ledger(Path(path) if path else _queue_ledger())
    memory = free_memory()
    out = []
    for row in rows:
        if out:
            why = "ticket {} ({}) is ahead".format(rows[0]["ticket"], rows[0]["owner"])
        elif running is None:
            why = unread
        else:
            why = _why_not_first(ledger, row, running)[0]
            if not why and row.get("kind", "test") == "test" and _memory_is_low(memory):
                why = _memory_text(memory)
        if row.get("honors_holds"):
            holds = [hold for hold in _hold_verdicts(_hold_markers(ledger.path), ledger, asker=row["owner"])
                     if hold["verdict"] in ("orphaned", "unreadable")]
            why = "; ".join(([why] if why else []) + [_hold_text(hold) for hold in holds])
        end = _approval_ends(row)
        out.append(dict(row, waiting_for=why or "nothing that shows from here: it looks every few seconds, and may still give the user's "
                                                "game time to come back", expires_at=stamp(end) if end else None))
    return out


def _memory_is_low(memory) -> bool:
    return memory is not None and memory[0] < memory_floor(memory[1])


def _memory_text(memory) -> str:
    """No changing numbers in it: a waiter prints every new reason."""
    return "memory: less than {:.1f} GiB is free".format(memory_floor(memory[1]))


def _approval_ends(ticket):
    """When a test that still waits loses its approval; None for the user's own session and for a time nobody can read."""
    began = _readable_time(ticket.get("enqueued_at")) if ticket.get("kind", "test") == "test" else None
    return began + APPROVAL_LIMIT if began else None


def _expired(ticket, now) -> bool:
    end = _approval_ends(ticket)
    return end is not None and now >= end


def _why_not_first(ledger, ticket, running):
    """(why the first TICKET gets no turn now, or None; the slots it would take from a holder that only awaits the user)."""
    owner = ticket["owner"]
    held = [s for s in SLOTS if ledger.value.get(s) not in (None, owner)]
    # Only a TEST on a private background desktop takes a slot whose holder awaits the user: a play ticket is
    # the user's own session, and a window on the user's desktop would disturb the user it waits for.
    test = ticket.get("kind", "test") == "test" and ticket.get("desktop") == "background"
    not_background = ("awaits the user, but only a queued test on a private background desktop may take it"
                      if ticket.get("kind", "test") == "test" else None)
    blocking = [(s, _not_overtakable(ledger, s) if test else (
        not_background if isinstance((ledger.details(s) or {}).get("awaiting_user"), dict) else None))
        for s in held]
    blocking = [(s, reason) for s, reason in blocking if reason is not None or not test]
    overtake = [s for s in held if s not in {b for b, _ in blocking}]
    why = None
    if blocking:
        why = "slot held: " + "; ".join("%s = %r" % (s, ledger.value.get(s)) + (" (%s)" % reason if reason else "")
                                        for s, reason in blocking)
    elif running:
        why = "game or VR running: " + ", ".join(running)
    elif _blocks_beside(ledger.path):
        why = "; ".join(older_claims()) or None
        why = why and "slot held: " + why             # the words by which a launcher sees a claim to look at
    return why, overtake


def take_turn(owner, path=None, now=None, alive=process_alive, games=None, not_yet=None, ticket=None) -> dict:
    """If OWNER's ticket is at the head and the install is free, claim both slots for it and drop the ticket.
    Returns {"turn": True, ...} or {"turn": False, "position": N, "waiting_for": why}. A test also gets no turn while memory
    is nearly gone (then "memory" says what holds it), and loses its ticket APPROVAL_LIMIT after it began to wait.
    NOT_YET: the caller's own reason to let a free game pass for now (wait_for_turn). Whenever a test does not use a free
    game, for lack of memory or by NOT_YET, the user's own session passes it. TICKET: the id enqueue returned. With it the
    turn can only be that ticket's, not one that another run queued under the same name after this one was cancelled."""
    ledger_file = write_ledger_path(path)
    given, now = now, now or now_utc()
    games = games or running_games        # looked up at call time (tests and callers may swap it)
    try:                                  # the slow process list is read before the lock, which others wait on
        running = games()
    except Unknown as error:
        return {"turn": False, "waiting_for": "the process list cannot be read: {}".format(error)}
    memory = free_memory()                # so are the memory and, only when it is low, what holds it
    low = None
    if _memory_is_low(memory):
        low = {"free_gib": round(memory[0], 1), "total_gib": round(memory[1], 1), "held_by": memory_holders()}
    # Hold files are read before the lock too (one may sit on a slow share), and only for a launch they apply to:
    # another game's launcher polling this queue never pays for them.
    # A look that fails, or that does not show this owner's ticket (the ledger is being replaced this instant),
    # reads nothing: under the lock an asking ticket then waits one poll instead of being judged without them.
    markers = None
    try:
        queued = Ledger(ledger_file).value.get(QUEUE)
        if type(queued) is list and any(type(t) is dict and t.get("owner") == owner and t.get("honors_holds")
                                        for t in queued):
            markers = _hold_markers(ledger_file, now)
    except (OSError, ValueError):
        pass
    with _Lock(lock_path(ledger_file)):
        ledger = Ledger(ledger_file)
        now = given or now_utc()          # the looks above and the wait for the lock took time, and an approval ends on time
        waiting = _queue(ledger, alive)
        tickets = [t for t in waiting if not _expired(t, now)]
        for old in waiting:                   # also one that no longer asks: it would hold up everybody behind it
            if _expired(old, now):
                _log(ledger_file, {"at": stamp(now), "event": "expired", "owner": old["owner"], "ticket": old["ticket"],
                                   "enqueued_at": old["enqueued_at"]})
        mine = [i for i, t in enumerate(tickets) if t["owner"] == owner and ticket in (None, t["ticket"])]
        if not mine:
            _save_queue(ledger, tickets)
            ledger.save(now)
            hours = "{:g}".format(APPROVAL_LIMIT.total_seconds() / 3600)
            over = next((t for t in waiting if t not in tickets and t["owner"] == owner and ticket in (None, t["ticket"])), None)
            if over:
                raise Refused("the approval for this run has expired: it began to wait at {}, more than {} hours ago. Ask the user "
                              "again; ticket removed".format(over["enqueued_at"], hours))
            raise Refused("{} has no live ticket in the launch queue (a test that waits longer than {} hours loses it)".format(owner, hours))
        position = mine[0]
        overtake, held_back = [], None
        if position:
            why = "ticket {} ({}) is ahead".format(tickets[0]["ticket"], tickets[0]["owner"])
        else:
            why, overtake = _why_not_first(ledger, tickets[0], running)
            if not why and tickets[0].get("kind", "test") == "test":
                held_back = _memory_text(memory) if low else not_yet
        changed = len(tickets) != len(ledger.value.get(QUEUE) or [])
        undecided = under_own = []
        if tickets[position].get("honors_holds"):
            if markers is None:
                if changed:
                    _save_queue(ledger, tickets)
                    ledger.save(now)
                return {"turn": False, "position": position + 1, "of": len(tickets),
                        "waiting_for": "the launch holds, which could not be checked this time"}
            # A declared hold that no slot claim covers has no owner to wait for, wherever this ticket stands: say so
            # and stop, never queue behind it in silence (2026-12-26: a run waited a night on one).
            verdicts = _hold_verdicts(markers, ledger, asker=owner,
                                      older=_older_ledger() if _blocks_beside(ledger_file) else None)
            undecided = [hold for hold in verdicts if hold["verdict"] in ("orphaned", "unreadable")]
            under_own = [hold for hold in verdicts if hold["verdict"] == "own"]
            # A hold under another session's claim is that claim's to end, but the waiter is told it is there: if
            # that session has died, the slot's release is not the end of the wait.
            covered = ["launch hold {}{} is set under that claim".format(
                hold["hold"], " ({})".format(hold["note"]) if hold["note"] else "")
                for hold in verdicts if hold["verdict"] == "under-claim"]
            if covered and why:
                why = "{}; {}".format(why, "; ".join(covered))
        if undecided:
            holds = "; ".join(_hold_text(hold) for hold in undecided)
            waited = _readable_time(tickets[position].get("undecided_since"))
            waited = now - waited if waited is not None else None
            if waited is None or waited < datetime.timedelta(0):     # first sight, or a stamp nobody can use
                tickets[position]["undecided_since"] = stamp(now)    # a hold cleared a moment after its slot is
                changed = True                                       # no reason to stop
            elif waited >= HOLD_GRACE:
                ticket = tickets.pop(position)
                _save_queue(ledger, tickets)
                ledger.save(now)
                _log(ledger_file, {"at": stamp(now), "event": "dequeue", "owner": owner, "ticket": ticket["ticket"],
                                   "why": "a launch hold no slot claim covers"})
                raise Refused("the launch needs a decision, not a queue wait: {}. Tell the user and the hold's owner "
                              "now; ticket removed".format(holds))
            why = ("{}; {}".format(why, holds) if why else holds) + ". This is not a queue wait"
        elif tickets[position].pop("undecided_since", None):
            changed = True
        if held_back and not why:
            why = held_back
            play = next((i for i, t in enumerate(tickets) if t.get("kind") == "play"), None)
            if play is not None:
                tickets.insert(0, tickets.pop(play))
                position, changed = 1, True
        if why:
            if changed:                           # write only on a change: a waiter polls every 10 s for hours, and
                _save_queue(ledger, tickets)      # each rewrite can collide with a reader (review 12-08)
                ledger.save(now)
            answer = {"turn": False, "position": position + 1, "of": len(tickets), "waiting_for": why}
            if why.startswith("game or VR running: "):
                answer["games"] = running
            if low and why == held_back:
                answer["memory"] = low
            return dict(answer, needs_decision=True) if undecided else answer
        ticket = tickets[0]
        _refuse_second_run(ledger, owner, ticket["pid"], alive)      # one may have taken the first turn over since
        context = None
        if ticket.get("kind", "test") == "test":
            if not isinstance(ticket.get("files"), list):
                raise Refused(NO_FILES.format(owner))
        bare = [slot for slot in SLOTS if ledger.value.get(slot) == owner and ledger.details(slot) is None]
        if bare:
            # Neither the turn nor a backup could be recorded on a name-only claim (4.5.0 review A-L1).
            raise Refused("{!r} holds {} by name only (an older claim with no details); release it with "
                          "`shared_claims.py release SLOT --owner {}` and queue again".format(owner, ", ".join(bare), owner))
        for slot in SLOTS:
            unfinished = _obligation(ledger.details(slot)) if ledger.value.get(slot) == owner else None
            if unfinished:
                # A new turn over an unrestored one would back up the test's edit as the "original" and orphan the
                # real backup (4.5.0 review F1): the previous turn is restored first.
                raise Refused("{!r} still has an unfinished earlier turn on {}: {}; restore it before queueing "
                              "again".format(owner, slot, unfinished))
        # Before the backup: one that cannot be checked delays the turn, and the next poll makes the backup folder.
        ended_play = [slot for slot in SLOTS if ledger.value.get(slot) == owner
                      and (ledger.details(slot) or {}).get("kind") == "play" and ledger.details(slot).get("pid") is not None
                      and not alive(int(ledger.details(slot)["pid"]), str(ledger.details(slot).get("pid_start") or ""))]
        if ticket.get("files") or ticket.get("game_files"):
            folder = _contexts_dir(ledger_file) / ticket["ticket"]
            try:
                _declared_module().DeclaredFiles.capture(folder, owner, ticket["ticket"], ticket["files"],
                                                         game_files=ticket.get("game_files") or [])
            except (OSError, ValueError) as error:
                raise Refused("the test's files could not be backed up, so it gets no turn: {}".format(error))
            context = str(folder)
        overtaken = []
        for slot in overtake:
            # The holder only awaited the user: the turn takes the slot and leaves a note, kept per holder until it
            # claims the slot again, that its `check` shows, so its restore can attribute what this run changed
            # (user ruling 2026-12-20, option a).
            prior = ledger.details(slot)
            staged = bool((prior.get("awaiting_user") or {}).get("staged"))
            note = {
                "prior_owner": ledger.value.get(slot), "by": owner, "at": stamp(now), "ticket": ticket["ticket"],
                "staged": staged, "context": context, "prior_details": prior,
                "why": "queued launch {} ({}) took the slot while its holder awaited the user{}; what it wrote: {}".format(
                    ticket["ticket"], ticket.get("reason"), ", running on the staged shared files" if staged else "",
                    context or "no files declared to the queue (its launcher keeps its own journal of what it changes)")}
            ledger.table(OVERTAKES)[note["prior_owner"] + "|" + key(slot)] = note
            overtaken.append({"at": stamp(now), "event": "overtake", "slot": slot, "by": owner,
                              "prior_owner": note["prior_owner"], "ticket": ticket["ticket"], "staged": staged,
                              "context": context, "why": note["why"]})
        tickets.pop(0)
        launch = {"desktop": ticket.get("desktop"), "undisturbed": bool(ticket.get("undisturbed"))}     # for who shares the PC
        for slot in SLOTS:
            earlier = None
            if slot in ended_play:                        # kept, the row would let anyone release this run
                ledger.table(DETAILS).pop(key(slot))
                ledger.value[slot] = None
            if ledger.value.get(slot) == owner:
                # Already OWNER's before this turn (a claim for other work): it comes back when the turn is released
                # (_earlier_claim; review 2026-12-08). Not its marks: OWNER's own run does not wait for the user (review
                # 2026-12-21, C1), and OWNER acting restores trust.
                row = ledger.details(slot)
                row = _earlier_claim(row) if _queued_turn(row) else row       # OWNER's own dead turn is no claim for other work
                earlier = {name: value for name, value in row.items() if name not in (
                    "awaiting_user", "rewritten_by_another_tool", "context", "child_run")}
            ledger.value[slot] = owner
            ledger.table(DETAILS)[key(slot)] = {
                "owner": owner, "kind": "process", "pid": ticket["pid"], "pid_start": ticket["pid_start"],
                "session": ticket.get("session"), "reason": "queued launch: " + str(ticket.get("reason")),
                "claimed_at": stamp(now), "last_activity": stamp(now), "launch": launch}
            if earlier:
                ledger.details(slot)["earlier_claim"] = earlier
            if context:
                ledger.details(slot)["context"] = context
            ledger.table(RELEASES).pop(key(slot), None)
        _save_queue(ledger, tickets)
        ledger.save(now)
        for row in overtaken:                   # logged once the change is saved
            _log(ledger_file, row)
        _log(ledger_file, {"at": stamp(now), "event": "turn", **ticket, "context": context,
                           **({"under_own_holds": [hold["hold"] for hold in under_own]} if under_own else {})})
    turn = dict(ticket, turn=True, context=context)
    # Said, not assumed: the hold was written while OWNER held its slot, which does not prove OWNER wrote it.
    return dict(turn, under_own_holds=under_own) if under_own else turn


def _say(**row) -> None:
    """One line of progress. Nobody reading it any more must not cost a run its ticket, its turn or its clean-up."""
    try:
        print(json.dumps(row, ensure_ascii=False), flush=True)
    except (OSError, ValueError):   # silent-ok: the output is gone, and there is nowhere else to say it
        pass


def _warn(text) -> None:
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError):   # silent-ok: as for _say
        pass


def _my_turn(owner, path) -> list:
    """The slots OWNER's turn holds for this process: another run may have the same owner name."""
    ledger = Ledger(Path(path) if path else _queue_ledger(owner))
    rows = [(slot, ledger.details(slot) or {}) for slot in SLOTS if ledger.value.get(slot) == owner]
    return [slot for slot, row in rows if _queued_turn(row) and row.get("pid") == os.getpid()]


def give_back(owner, path=None) -> list:
    """End a turn of this process that started and staged nothing -> the slots released. Its listed files stay as they are
    now: what changed in them meanwhile is not this run's, for example the user's own settings."""
    slots = _my_turn(owner, path)
    files = test_files(owner, path) if slots else None
    if files and not files["restored"]:
        changed = _owned_context(owner, path).abandon()["changed"]
        if changed:
            _say(left_as_they_are={"files": changed, "why": "changed since the turn came, and not by this run", "originals": files["folder"]})
    for slot in slots:
        release(slot, owner, path=path)
    return slots


def wait_for_turn(owner, reason, desktop, approved_at=None, timeout_min=480, files=(), game_files=(), undisturbed=False,
                  honors_holds=False, path=None, poll=10.0, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Queue this process and wait until it is first and the install is free; the turn claims both slots for OWNER, bound to
    this process. Prints {"queued"}, {"waiting"} whenever the reason changes, {"turn"}; returns the turn. Raises Refused, with
    the ticket removed, when the time is up or the queue refuses. A busy lock or a look that fails only delays. The queue
    decides WHEN a launch runs, never WHETHER: consent stays per launch.

    The user's standing list joins GAME_FILES, and {"standing_game_files"} says what came from it: a caller that puts files back
    only when it named some looks at the returned turn's "files" and "game_files" instead.

    When this waiter itself saw a game while the slots were free, that was the user's: it lets RESTART_GRACE_S pass after it
    closed, in case it is being restarted. Otherwise a free install is used at once."""
    most = int(APPROVAL_LIMIT.total_seconds() // 60)
    if not 1 <= timeout_min <= max(most, 1):
        raise Refused("a run may wait 1 to {} minutes; an approval does not last longer".format(most))
    files, game_files = ([str(Path(f).resolve()) for f in named] for named in (files, game_files))
    standing = standing_game_files(files + game_files)
    ticket = enqueue(owner, reason, os.getpid(), desktop, approved_at=approved_at, path=path, honors_holds=honors_holds, undisturbed=undisturbed,
                     files=files, game_files=game_files + standing["added"])
    deadline, last, played = clock() + timeout_min * 60.0, None, None
    try:
        private = private_ledger_note()
        if private and path is None:
            _warn("note: " + private)
        _say(queued=ticket)
        if standing["list"]:
            _say(standing_game_files=standing)
        while True:
            if last is not None and clock() >= deadline:
                raise Refused("queue wait timed out after {} min ({}); ticket removed".format(timeout_min, last))
            not_yet = None
            if played is not None and clock() - played < RESTART_GRACE_S:
                not_yet = "a game just closed; waiting {} minutes in case it is being restarted".format(RESTART_GRACE_S // 60)
            try:
                state = take_turn(owner, path=path, not_yet=not_yet, ticket=ticket["ticket"])
            except Refused as error:
                if not str(error).startswith("the ledger lock is busy"):
                    raise
                state = {"turn": False, "waiting_for": "the ledger lock (busy)"}
            except (Unknown, OSError, ValueError) as error:
                state = {"turn": False, "waiting_for": "a check that could not run this time ({})".format(error)}
            if state.get("turn"):
                _say(turn=state)
                return state
            if any(game in PLAYED for game in state.get("games", ())):
                played = clock()
            if state.get("waiting_for") != last:
                last = state.get("waiting_for")
                _say(waiting=state)
            sleep(poll)
    except BaseException:
        try:
            if not dequeue(owner, path=path, pid=os.getpid())["removed"]:
                give_back(owner, path)                          # interrupted right after the turn came
        except (Refused, Unknown, OSError, ValueError) as error:
            _warn("WARNING: the place in the queue was not given up ({0}). `python tools/shared_claims.py status` shows what is left: `dequeue "
                  "--owner {1}` removes a ticket, `restore --owner {1}` and then `release SLOT --owner {1}` end a turn".format(error, owner))
        raise


def run_command(command, owner, path=None, **queue) -> int:
    """A whole test run: wait for the turn (QUEUE: wait_for_turn's arguments), run COMMAND while this process holds it, put the
    listed files back and release. Returns COMMAND's exit code, or 3 when the turn had to be kept.

    COMMAND stages, starts and cleans up as it likes. It starts the game with the launcher's `--owner OWNER --parent-turn`:
    the launcher then finds this process as the holder. A COMMAND with a journal of its own names it with
    mark_restore_pending before its first change and removes it at the end; while it exists the turn is kept.
    Limit: if this process alone is killed, COMMAND goes on. The slots then stay taken while a game runs, and QUIET_MINUTES
    after that."""
    import shutil
    program = shutil.which(command[0])
    if program is None:
        raise Refused("the command {!r} was not found".format(command[0]))
    wait_for_turn(owner, path=path, **queue)
    code, interrupted = None, False
    env = dict(os.environ, **{TURN_OWNER: owner})
    if path:
        env["SHARED_CLAIMS_LEDGER"] = os.path.abspath(str(path))      # a launcher under this turn must look into the same file
    try:
        # Both streams are passed on by name: a hidden child gets none of its own, and its output would be lost.
        child = subprocess.Popen([program, *command[1:]], stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                                 creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0, env=env)
    except OSError as error:
        print("the command could not be started: {}".format(error), file=sys.stderr)
        code = 127
    touched = time.monotonic()
    while code is None:
        try:
            code = child.poll()
            if code is None:
                time.sleep(RUN_POLL_S)
                if time.monotonic() - touched >= 60:
                    touched = time.monotonic()
                    touch(owner, path=path)
        except KeyboardInterrupt:
            if interrupted:
                _say(finished={"exit": None, "turn": "kept"}, command_still_runs=child.pid)
                return 3
            interrupted = True
            _say(note="the command still runs and cleans up; the turn is kept until it ends. Interrupt again to leave it alone")
        except (Refused, OSError, ValueError) as error:
            print("note: the claim was not refreshed this time ({})".format(error), file=sys.stderr)
    unfinished, not_restored = _finish_run(owner, path)
    if unfinished:
        _say(restoration_unfinished={"owner": owner, "why": unfinished})
    _say(finished={"exit": code, "turn": "kept" if unfinished else "released", **({"not_restored": not_restored} if not_restored else {})})
    return code or (3 if unfinished or not_restored else 0)


def _finish_run(owner, path) -> tuple:
    """Put OWNER's listed files back and release what its queue turn claimed -> (why the turn is kept, or ""; the files that
    somebody else changed too, so that they stay as they are and their originals in the journal). Waits for a game that still
    runs and for a launcher that the command started under this turn and left behind."""
    said, not_restored = None, []

    def again(why):
        nonlocal said
        if why != said:
            said = why
            _say(waiting={"waiting_for": why})
        time.sleep(RUN_POLL_S)
    while True:
        try:
            slots = _my_turn(owner, path)
            for slot in slots:
                _refuse_under_a_run(Ledger(Path(path) if path else _queue_ledger(owner)).details(slot), slot)
            files = test_files(owner, path) if slots else None
            if files and not files["restored"]:
                running = running_games()
                if running:
                    again("{} still runs; the listed files are put back when it has closed".format(", ".join(running)))
                    continue
                report = restore(owner, path)
                not_restored = sorted(report.get("kept") or ())
                _say(restored=report)
            for slot in slots:
                release(slot, owner, path=path)
            return "", not_restored
        except StillRunning as error:
            again(str(error))
        except (Refused, Unknown, OSError, ValueError) as error:
            return str(error), not_restored


# --------------------------------------------------------------------------- test files (user ruling 2026-12-08)
#
# Every queued TEST lists the files it will change (an empty list for a run that changes none, or whose launcher
# keeps its own journal, as x4run and vr-headless do). `take_turn` backs them up before granting the turn, `seal`
# records what the test wrote just before launch, and `restore` (after the game closed) puts originals back while
# keeping other sessions' edits (modding_harness.declared_context). GAME files (game_files=[...], user ruling
# 2026-12-09) are files the test's game itself rewrites during the run (SkyrimNet settings, not saves): restore puts
# their original back whatever changed them, after keeping the live copy in the journal. A database is refused on either
# list. The turn's slots cannot be released, by the owner or as stale, until that restore has run. A play session (kind
# "play") restores nothing and lists nothing.

NO_FILES = ("{!r}: a queued test must list the files it will change (files=[...], or files=[] if it changes none) "
            "so they can be backed up and restored; refused (user ruling 2026-12-08)")


def _path_key(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _declared_files(kind, files):
    if kind == "play":
        if files:
            raise Refused("a play session lists no test files")
        return None
    if kind != "test":
        raise Refused("unknown launch kind {!r}".format(kind))
    if files is None or isinstance(files, (str, bytes)):
        raise Refused(NO_FILES.format("this test"))
    declared = []
    for item in files:
        item = Path(item)
        if not item.is_absolute():
            raise Refused("declared test files need absolute paths: {}".format(item))
        if _is_save(item):
            raise Refused("a save is never a test or game file (it would be put back after the run): {}".format(item))
        if _declared_module().is_database(item):
            raise Refused("{} {}".format(item, _declared_module().NO_DATABASE))
        declared.append(str(item))
    return declared


def standing_game_files(listed=(), path=None) -> dict:
    """The game files that go back after every queued test, because the user keeps a list of them (STANDING_FILES, or PATH):
    {"list": that file, or None without one, "added": [...], "skipped": {file: why}}. LISTED is what the run names itself; that
    choice wins. wait_for_turn adds them. A runner that calls enqueue itself passes "added" on when the list is about its game.

    One full path per line, UTF-8; quotes around it and %NAME% are allowed; empty lines and lines with # in front are left out.
    A file that does not exist is skipped. Any other line that cannot be protected refuses the run before it queues: left out in
    silence, the user would rely on a protection that is not there."""
    source = Path(path) if path else STANDING_FILES
    try:
        lines = source.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError) as error:
        if isinstance(error, OSError) and _is_missing(source, error):
            return {"list": None, "added": [], "skipped": {}}
        raise Refused("the list of files to put back after every run cannot be read; it has to be a UTF-8 text file: {} ({})".format(
            source, error)) from error
    taken = {_path_key(Path(one).resolve()) for one in listed}
    added, skipped = [], {}
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name = re.sub("%([^%]+)%", lambda found: os.environ.get(found[1], found[0]), line.strip('"'))
        try:
            file = _standing_file(Path(name))
        except (OSError, ValueError) as error:
            raise Refused("line {} of {} {}: {}".format(number, source, error, name)) from error
        if file is None:
            skipped[name] = "does not exist"
        elif _path_key(file) not in taken:
            taken.add(_path_key(file))
            added.append(str(file))
    return {"list": str(source), "added": added, "skipped": skipped}


def _standing_file(path):
    """The ordinary file at PATH, its links and short names resolved as wait_for_turn does; None when there is none. A
    ValueError says why it cannot be on the list."""
    if not path.is_absolute():
        raise ValueError("is not a full path")
    if ".." in path.parts:
        raise ValueError("has '..' in its path")
    try:
        info = path.lstat()
    except OSError as error:
        if _is_missing(path, error):
            info = None
        else:
            raise ValueError("cannot be checked ({})".format(error)) from error
    if info and (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400):      # 0x400: also a junction
        raise ValueError("is a link, as some mod managers deploy files; list the file it points to")
    file = path.resolve()
    if _is_save(path) or _is_save(file):
        raise ValueError("names a save, which is never put back after a run")
    if _declared_module().is_database(path):
        raise ValueError(_declared_module().NO_DATABASE)
    if info is None:
        if any(Path(str(path)[:note.start()]).is_file() for note in re.finditer(r'"?\s+#', str(path))):
            raise ValueError("does not exist; a note needs a line of its own")
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("is a folder or a device, not a file")
    return file


SAVE_SUFFIXES = (".ess", ".skse")
SAVE_FOLDERS = ("saves", "save")


def _is_save(path) -> bool:
    """A Skyrim save or co-save, or anything under a Saves/save folder (X4's profile save/ too): never restored by a
    test's journal (4.5.0 review B8; saves are never deleted or rolled back by a run)."""
    path = Path(path)
    return (path.suffix.lower() in SAVE_SUFFIXES
            or any(part.lower() in SAVE_FOLDERS for part in path.parts[:-1]))


def _contexts_dir(ledger_file) -> Path:
    ledger_file = Path(ledger_file)
    return ledger_file.with_name(ledger_file.stem + ".test-contexts")


def _core_module(module):
    """A module of the shared core beside this file, loaded under a private name so a caller that already imported its own
    `modding_harness` (x4run loads this file as its queue provider) cannot hand back a different copy."""
    import importlib
    import importlib.util
    name = "_shared_claims_modding_harness"
    if name not in sys.modules:
        root = Path(__file__).resolve().parent
        spec = importlib.util.spec_from_file_location(name, root / "__init__.py",
                                                      submodule_search_locations=[str(root)])
        package = importlib.util.module_from_spec(spec)
        sys.modules[name] = package
        spec.loader.exec_module(package)
    return importlib.import_module(name + "." + module)


def _declared_module():
    return _core_module("declared_context")


def _unrestored(details):
    """Why a turn's slots must stay held, or None. A turn whose test files were backed up keeps its claim until
    `restore` has run."""
    folder = (details or {}).get("context")
    if not folder:
        return None
    if (Path(folder) / "restored.json").is_file():
        return None
    if not Path(folder).is_dir():
        return ("the test's backup folder {} is gone, so its files cannot be restored; check the listed files by hand, "
                "then, on the user's word only: `shared_claims.py restore --owner {} --give-up`".format(
                    folder, details.get("owner")))
    return ("the test's files were backed up at its turn and are not restored yet ({}); after the game has closed run "
            "`shared_claims.py restore --owner {}`".format(folder, details.get("owner")))


def _obligation(details):
    """Why a held slot still owes cleanup (unrestored test files or an unfinished `off`), or None."""
    unrestored = _unrestored(details)
    if unrestored:
        return unrestored
    pending = _pending(details)
    return _not_finished(pending) if pending else None


def _obligations(details) -> list:
    """The state files of the clean-ups recorded on this row, finished or not, the newest last."""
    named = (details or {}).get("restore_pending_all")
    newest = (details or {}).get("restore_pending")
    named = [str(one) for one in named] if isinstance(named, list) else []
    return named + [str(newest)] if newest and str(newest) not in named else named


def _pending(details):
    """The state file of a clean-up that is not finished, or None. Only a file that is surely gone ends it: on a drive that
    is not there it cannot be seen, and that proves nothing."""
    for pending in _obligations(details):
        try:
            Path(pending).stat()
        except (OSError, ValueError) as error:
            if _is_missing(Path(pending), error):
                continue
        return pending
    return None


def _not_finished(pending) -> str:
    return "the run's restoration has not finished ({} exists or cannot be checked); finish it with `off`".format(pending)


def _owned_context(owner, path=None):
    ledger = Ledger(Path(path) if path else _queue_ledger(owner))
    folders = {(ledger.details(slot) or {}).get("context") for slot in SLOTS if ledger.value.get(slot) == owner}
    folders.discard(None)
    if len(folders) != 1:
        raise Refused("{!r} holds no queued test turn with backed-up files".format(owner))
    return _declared_module().DeclaredFiles(folders.pop())


def test_files(owner, path=None):
    """OWNER's backed-up test files: {"folder", "sealed", "restored"}, or None when its turn listed none."""
    ledger = Ledger(Path(path) if path else _queue_ledger(owner))
    folders = {(ledger.details(slot) or {}).get("context") for slot in SLOTS if ledger.value.get(slot) == owner}
    folders.discard(None)
    if not folders:
        return None
    if len(folders) != 1:
        raise Refused("{!r} holds turns with different backed-up test files: {}".format(owner, sorted(folders)))
    folder = Path(folders.pop())
    return {"folder": str(folder), "sealed": (folder / "sealed.json").is_file(),
            "restored": (folder / "restored.json").is_file()}


def _queue_ledger(owner=None, slot=None) -> Path:
    """The ledger the launch queue's turns live in: the machine pin's, else the usual resolution."""
    return _pinned_ledger() or ledger_path(None, owner, slot)


def held_game_files(path=None) -> dict:
    """{normcased path: owner} for every GAME file a running test turn holds: listed with game_files=, backed up at
    the turn and not restored yet. Restore resets such a file to its original whatever changed it, so an edit made
    there by any other session before then would be undone; the guard refuses those edits (user ruling 2026-12-09).
    Reads only; raises Unknown when the ledger or a turn's journal cannot be read."""
    try:
        ledger = Ledger(Path(path) if path else _queue_ledger())
        older = _older_ledger() if _blocks_beside(ledger.path) else None
    except (OSError, ValueError, Refused) as error:
        raise Unknown("the launch ledger could not be read: {}".format(error))
    held = {}
    for ledger, slot in [(one, slot) for one in (older, ledger) if one is not None for slot in SLOTS]:
        details = ledger.details(slot) or {}
        folder = details.get("context")
        if not folder or (Path(folder) / "restored.json").is_file():
            continue
        try:
            manifest = _declared_module().DeclaredFiles(folder).manifest()
        except (OSError, ValueError) as error:
            raise Unknown("a test turn's journal could not be read ({}): {}".format(folder, error))
        for row in manifest["files"]:
            if row.get("game"):
                held[os.path.normcase(os.path.abspath(row["path"]))] = details.get("owner") or ledger.value.get(slot)
    return held


def seal(owner, path=None) -> list:
    """Record what OWNER's test wrote to its declared files, just before it starts the game."""
    context = _owned_context(owner, path)
    if context.restored() is not None:
        raise Refused("{!r}'s test files were already restored; a restored run cannot be sealed for launch".format(owner))
    return context.seal()


def _holder_running(owner, path, alive, caller):
    """The pid of a live process (not CALLER) holding OWNER's turn or running under it, else None. Unknown
    propagates: never 'dead'."""
    ledger = Ledger(Path(path) if path else _queue_ledger(owner))
    for slot in SLOTS:
        details = ledger.details(slot) or {}
        pid = details.get("pid")
        if ledger.value.get(slot) != owner:
            continue
        # The run that joined a parent's turn comes first: it is the test, whether or not the parent still lives.
        for row in (_child_run(details), details):
            pid = row.get("pid")
            if pid is not None and int(pid) != caller and alive(int(pid), str(row.get("pid_start") or "")):
                return int(pid)
    return None


def restore(owner, path=None, games=None, alive=process_alive, caller=None, give_up=False) -> dict:
    """After the game has closed: undo OWNER's test changes to its declared files, keeping other sessions' edits.
    Refused while the process holding OWNER's turn still runs (unless it is the caller): restoring a running test from
    another session would put originals back mid-test and lift its game-file hold early (4.5.0 review A-H1)."""
    running = (games or running_games)()
    if running:
        raise Refused("a game or VR process is still running ({}); restore after it has closed".format(", ".join(running)))
    holder = _holder_running(owner, path, alive, os.getpid() if caller is None else caller)
    if holder is not None:
        raise Refused("{!r}'s test is still running (process {}); it restores its own files when it finishes"
                      .format(owner, holder))
    context = _owned_context(owner, path)
    module = _declared_module()
    try:
        return context.restore(give_up=give_up)
    except ValueError as error:                     # DeclaredConflict, or a manifest that is not JSON / not ASCII
        # The last two clauses are defensive: with give_up a file error is recorded, not retried, and a restored turn
        # returns early; neither can be reached today.
        if not give_up or isinstance(error, module.DeclaredRetry) or context.restored() is not None:
            raise
        try:
            context.manifest()
            readable = True
        except ValueError:                          # never OSError: a file in use is temporary, not lost
            readable = False
        if readable:
            raise                                   # the backup is readable: the refusal stands
        # The backup itself is gone or unreadable, so nothing can be restored and nothing else could ever free the
        # turn (4.5.0 nit review): on the user's word the turn is closed with the loss recorded, never silently.
        context.folder.mkdir(parents=True, exist_ok=True)
        report = {"owner": owner, "run": None, "sealed": False, "unchanged": [], "restored": [], "merged": [],
                  "removed": [], "reset": [], "after_run": {}, "before_restore": {}, "left_directories": [],
                  "kept": {str(context.folder): "the backup was lost ({}); the listed files were not restored, given "
                                                "up by the user".format(error)}}
        context._record("restored", report)
        return report


# --------------------------------------------------------------------------- frame-rate tests
#
# Heavy work that may run beside any other test waits for these. Whatever measures frame rates holds measuring() from the
# first measurement to the last, whether or not its game was started through the queue. It is an operating system lock, so a
# program that crashes or is killed stops measuring.

def measuring_file() -> Path:
    return machine_ledger().with_name("frame-rate-test.lock")


def _check_it_is_held(busy, file) -> None:
    if not _core_module("locking").is_held(busy):
        raise Unknown("whether a frame-rate test runs cannot be seen: {} ({})".format(file, busy.__cause__ or busy)) from busy


@contextlib.contextmanager
def measuring(wait=5.0):
    """Tell every program of this PC and user that frame rates are being measured, while the block runs. Refused when another
    measurement lasts longer than WAIT seconds; one inside another is refused too. Raises Unknown where locks do not work."""
    file = measuring_file()
    with contextlib.ExitStack() as held:
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            held.enter_context(_core_module("locking").exclusive(file, wait=wait))
        except TimeoutError as busy:
            _check_it_is_held(busy, file)
            raise Refused("another frame-rate test is running") from None
        except OSError as error:
            raise Unknown("other programs cannot be told that frame rates are measured: {} ({})".format(file, error)) from error
        yield


def is_measuring() -> bool:
    """Whether somebody holds measuring() right now. Another program that only looks holds the lock for an instant, so a busy
    one is asked again for half a second. Raises Unknown when it cannot be looked at."""
    file = measuring_file()
    try:
        file.stat()
        with _core_module("locking").exclusive(file, wait=0.5):
            return False
    except TimeoutError as busy:
        _check_it_is_held(busy, file)
        return True
    except OSError as error:
        if _is_missing(file, error):
            return False
        raise Unknown("whether a frame-rate test runs cannot be seen: {} ({})".format(file, error)) from error


# --------------------------------------------------------------------------- CLI

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--ledger")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    p = sub.add_parser("claim")
    p.add_argument("slot", choices=SLOTS)
    p.add_argument("--owner", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--session")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--pid", type=int, help="the process whose life bounds the claim")
    group.add_argument("--session-claim", action="store_true", help="no process; released only by owner or quiet rule")
    p = sub.add_parser("touch")
    p.add_argument("--owner", required=True)
    for name in ("check", "release"):
        p = sub.add_parser(name)
        p.add_argument("slot", choices=SLOTS)
        p.add_argument("--owner", required=True)
    p.add_argument("--give-up", action="store_true",
                   help="ONLY on the user's word: free the slot although the clean-up never finished; the state file stays")
    p = sub.add_parser("release-stale")
    p.add_argument("slot", choices=SLOTS)
    p.add_argument("--by", required=True)
    p = sub.add_parser("bind-play", help="hand both slots to the game a user's play session started")
    p.add_argument("--owner", required=True)
    p.add_argument("--pid", type=int, required=True, help="the game process the play session started")
    p = sub.add_parser("await-user", help="your claim only waits for the user: a queued background test may take it")
    p.add_argument("--owner", required=True)
    p.add_argument("--staged", action="store_true", help="shared files are still swapped in for the user's session")
    p.add_argument("--note", help="what is staged, for the run that may take the slot")
    sub.add_parser("queue", help="list the launch queue (dead tickets are not shown)")
    p = sub.add_parser("dequeue")
    p.add_argument("--owner", required=True)
    p = sub.add_parser("run", help="a whole test run: wait for the turn, hold it while COMMAND runs, put files back, release")
    p.add_argument("--owner", required=True)
    p.add_argument("--reason", required=True, help="shown to the user and to other sessions")
    p.add_argument("--desktop", choices=("background", "current"), required=True,
                   help="where the game's windows are; only a background test may take the place of a claim that awaits the user")
    p.add_argument("--approved-at", help="when the user approved this launch")
    p.add_argument("--test-file", action="append", default=[], help="a file COMMAND changes; other sessions' edits are kept")
    p.add_argument("--game-file", action="append", default=[], help="a file the game rewrites; reset to what it was")
    p.add_argument("--undisturbed", action="store_true", help="it measures frame rates: nothing heavy should run beside it")
    p.add_argument("--queue-timeout", type=int, default=480, metavar="MIN", help="1 to 480 (default)")
    p.add_argument("--no-launch-holds", action="store_true", help="the install's launch holds are about another game")
    p.add_argument("run", nargs=argparse.REMAINDER, metavar="-- COMMAND")
    for name in ("seal", "restore"):
        p = sub.add_parser(name, help="a queued test's declared files: " + (
            "record what the test wrote, just before launch" if name == "seal" else "undo the test's changes after exit"))
        p.add_argument("--owner", required=True)
    p.add_argument("--give-up", action="store_true",
                   help="ONLY on the user's word: a file that keeps failing with an OS error (in use, denied) is left "
                        "as it is and reported under kept, so the turn can be released")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            result = status(args.ledger)
            tickets = waiting_runs(args.ledger)
            if tickets:
                result = result + [{"launch_queue": tickets}]
            holds = launch_holds(args.ledger)
            if holds:
                result = result + [{"launch_holds": holds}]
        elif args.command == "queue":
            result = waiting_runs(args.ledger)
        elif args.command == "run":
            command = args.run[1:] if args.run[:1] == ["--"] else args.run
            if not command:
                parser.error("run needs a command after --")
            return run_command(command, args.owner, path=args.ledger, reason=args.reason, desktop=args.desktop, approved_at=args.approved_at,
                               timeout_min=args.queue_timeout, files=args.test_file, game_files=args.game_file, undisturbed=args.undisturbed,
                               honors_holds=not args.no_launch_holds)
        elif args.command == "dequeue":
            result = dequeue(args.owner, args.ledger)
        elif args.command == "seal":
            result = seal(args.owner, args.ledger)
        elif args.command == "restore":
            result = restore(args.owner, args.ledger, give_up=args.give_up)
        elif args.command == "claim":
            result = claim(args.slot, args.owner, args.reason, pid=args.pid, session=args.session, path=args.ledger)
        elif args.command == "touch":
            result = touch(args.owner, args.ledger)
        elif args.command == "check":
            result = check(args.slot, args.owner, args.ledger)
        elif args.command == "release":
            result = release(args.slot, args.owner, args.ledger, give_up=args.give_up)
        elif args.command == "await-user":
            result = await_user(args.owner, staged=args.staged, note=args.note, path=args.ledger)
        elif args.command == "bind-play":
            result = bind_play(args.owner, args.pid, args.ledger)
        else:
            result = release_stale(args.slot, args.by, args.ledger)
    except Refused as error:
        print(json.dumps({"refused": str(error)}, ensure_ascii=False))
        return 3
    except (OSError, ValueError, Unknown, KeyError, TypeError, AttributeError) as error:
        print(json.dumps({"error": "{}: {}".format(type(error).__name__, error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
