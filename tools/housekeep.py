#!/usr/bin/env python3
"""housekeep -- disk retention for agent output: report, plan, then apply exactly the plan.

Agent work piles up bytes that carry no information: copies of game files made as test fixtures, build
intermediates, the same log copied into ten evidence folders, launch logs nobody prunes, snapshot folders
that repeat the one before. The policy this tool implements is docs/RETENTION.md; read that first.

    python tools/housekeep.py [report]            what is where, by class (changes nothing)
    python tools/housekeep.py plan -o plan.json   every action it would take, with the hash it was planned on
            [--only CLASS[,CLASS]]               (skips the scans no listed class needs)
    python tools/housekeep.py apply plan.json     re-check each action, then do exactly those
            [--only CLASS[,CLASS]]               (derived, recreatable, build, link, gzip, launch, snapshot, scratch,
                                                  superseded, archive, expire)
    python tools/housekeep.py sweep-temp          recycle the toolkit's own stale temp dirs (see "temp sweep")
    python tools/housekeep.py restore STUB.md   restore a verified task archive
    python tools/housekeep.py session STATE.txt   sweep-temp, recycle settled .claude/retired batches (what the guard
                                                  pruned from its own stores), then write the session note to STATE.txt
    python tools/housekeep.py hourly STATE.txt    the same, started by the Windows task that a yes sets up
                                                  (housekeep_task.py) instead of by a session
    python tools/housekeep.py recycle PATH...     send exactly these paths to the Recycle Bin (OK/FAILED per path)
                                                  (only what retention may remove: see recycle_refusal)
    python tools/housekeep.py restore RECORD.json.gz [FOLDER]
                                                  the libraries of an old build again, where they were or in FOLDER
    python tools/housekeep.py drive [FOLDER]      what the drive of FOLDER holds, in a file; it only looks
    --config FILE   default <toolkit>/.claude/housekeep.json (.claude/housekeep.json.example ships)

Two passes, never one: `plan` decides, `apply` re-verifies. An action whose file changed since it was planned
(size, hash, a newer write in its task folder) is REFUSED, not re-decided -- run `plan` again.

What it never touches, whatever the config says: saves (.ess/.skse), anything under a folder whose name contains
"backup", known-good* baselines and AUDIT_LOG.txt; git-tracked files; every file a project doc links to; and any task folder written to within
`active_hours` (another session is probably still working there). When git cannot say which files are tracked in a
root that is in a work tree, `report`, `plan` and `apply` refuse (exit 1) instead of planning without that protection.

Cross-run retirement uses the Recycle Bin (Windows: the shell's per-item recycle, each destination verified). Unrecyclable items stay in place;
there is no automatic permanent fallback. Same-run owned staging may be cleaned by its creator.
The bin frees no disk space until it is emptied; that is the user's call. A file the bin refuses is reported
FAILED and left in place; off Windows there is no Recycle Bin implementation, so every removal is reported that way.
The whole-folder classes (launch, snapshot, scratch, superseded) keep a folder whole when any file in it is protected. Duplicates are not removed at all: they become NTFS hard links to one copy, marked
read-only so an in-place edit cannot silently change every path at once. A file that already has another name (a mod
manager's hard-link deployment shares the inode with a live Data/ file) is never linked or made read-only.

Accounting: `report` and `plan` print every scanned byte in exactly one row, the rows sum to the total, and the
row of bytes it leaves alone prints even at zero.

Exit: 0 ok · 1 an action was refused or failed · 2 bad usage or config.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zlib
from contextvars import ContextVar
from urllib.parse import unquote
from pathlib import Path
import importlib.util
_BACKUP_SPEC = importlib.util.spec_from_file_location('housekeep_cold_helper', Path(__file__).with_name('housekeep_backups.py'))
certainty = importlib.util.module_from_spec(_BACKUP_SPEC)
_BACKUP_SPEC.loader.exec_module(certainty)
_DESTINATION_SPEC = importlib.util.spec_from_file_location('housekeep_destination', Path(__file__).with_name('housekeep_destination.py'))
destination = importlib.util.module_from_spec(_DESTINATION_SPEC)
_DESTINATION_SPEC.loader.exec_module(destination)
_READS_SPEC = importlib.util.spec_from_file_location('housekeep_reads', Path(__file__).with_name('housekeep_reads.py'))
housekeep_reads = importlib.util.module_from_spec(_READS_SPEC)
_READS_SPEC.loader.exec_module(housekeep_reads)
_CONSENT_FILE = Path(__file__).with_name('housekeep_consent.py')
_PACE_SPEC = importlib.util.spec_from_file_location('housekeep_pace', Path(__file__).with_name('housekeep_pace.py'))
housekeep_pace = importlib.util.module_from_spec(_PACE_SPEC)
_PACE_SPEC.loader.exec_module(housekeep_pace)
consent = sys.modules.get('housekeep_consent')       # one copy for housekeep and its daily run, but never another toolkit's
if consent is None or Path(consent.__file__) != _CONSENT_FILE:
    _CONSENT_SPEC = importlib.util.spec_from_file_location('housekeep_consent', _CONSENT_FILE)
    consent = sys.modules['housekeep_consent'] = importlib.util.module_from_spec(_CONSENT_SPEC)
    _CONSENT_SPEC.loader.exec_module(consent)
_TASK_SPEC = importlib.util.spec_from_file_location('housekeep_task', Path(__file__).with_name('housekeep_task.py'))
housekeep_task = importlib.util.module_from_spec(_TASK_SPEC)
_TASK_SPEC.loader.exec_module(housekeep_task)

TOOLKIT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = TOOLKIT_ROOT / ".claude" / "housekeep.json"

# The guard's own list (tools/skyguard/writes.py SAVE_EXTS). Copied, not imported, so this tool also runs in an
# install that predates the guard package; tests/test_housekeep.py fails if the two drift.
SAVE_EXTS = (".ess", ".skse")

CLASSES = ("derived", "recreatable", "build", "link", "gzip", "launch", "snapshot", "scratch", "superseded", "archive",
           "expire")
# Every child process is started without a console window. 2026-10-29: the daily task runs under pythonw (no
# console), so each PowerShell recycle call opened its own visible window -- one per archived folder, hundreds of
# them flashing on the user's desktop.
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}      # CREATE_NO_WINDOW
FOLDER_FACTS = os.name == "nt"      # one walk of a folder answers all planning questions about it; qualified on Windows only
RECYCLE_BATCH = 500                                                        # paths per recycle call
DEFAULTS = {
    "obsolete_items": {},            # exact bytes + explicit reason/evidence; never age alone
    "backup_archive": {},            # opt-in cold backups; docs/BACKUP-ARCHIVE.md
    "agent_output": [],               # task-folder roots (relative to the toolkit root, or absolute)
    "nested_task_roots": [],          # roots one level down whose children are task folders of their own
    "live_roots": ["Data"],           # a byte-identical copy of a file here is "recreatable"
    "state_exts": [".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".json", ".jsonl", ".ini", ".toml",
                   ".yaml", ".yml", ".xml", ".cfg", ".log", ".txt"],   # live files that change: never a reference
    "launch_logs": [],                # folders of launch-YYYYMMDD-HHMMSS/ log captures
    "legacy_snapshots": [],           # folders of YYYYMMDD_HHMMSS/ snapshot copies (the 3.x snapshot hook)
    "scratch": [],                    # whole folders to recycle, named one by one
    "staging_roots": [],              # direct versioned children only; rollback sources always stay
    "superseded_after_days": 30,
    "evidence_docs": ["CLAUDE.md", "AGENTS.md", "KNOWLEDGEBASE.md", "KNOWLEDGEBASE.local.md"],
    "protected_globs": [],
    "build_dir_names": ["build", "build-sdk", "build-vcpkg", "native-bootstrap", "native-prebuilt",
                        "CMakeFiles", "vcpkg_installed", "buildtrees"],
    "build_exts": [".obj", ".pch", ".ilk", ".iobj", ".ipdb", ".tlog", ".idb"],
    "active_hours": 48,
    # code fingerprint (housekeep_daily.code_sha256 over every file in housekeep_daily.CODE_FILES) whose
    # dry-run output the user has reviewed. housekeep_daily.py APPLIES only
    # when the code still matches; otherwise it dry-runs and writes REVIEW-NEEDED.md (2026-10-28: a new rule acted
    # on its first run, unreviewed, and took a library a live build needed).
    "approved_sha256": "",
    # The same fingerprint, for old builds only. Their list takes minutes and the whole plan hours, and on a busy day new builds
    # take 70 GB: so the user can let a new version clean builds while its plan is still being made.
    "approved_builds_sha256": "",
    # ---- archive: a DONE task folder is zipped to archive_root, verified there, then its payload recycled.
    # No extra storage is assumed: the default destination is a LOCAL folder on the same drive (text evidence
    # compresses ~5-10x), and archive review never treats age as obsolescence. A NAS is optional.
    "archive_enabled": True,
    "archive_root": "",               # empty = <root>/.claude/archive (local); or another drive / NAS share
    "after_archive": "delete",        # the original, once its zip was compared: "delete" as the user is told before agreeing
    #                                   (housekeep_consent.py), or "recycle", which frees nothing until the Bin is emptied
    "archive_named": None,            # set by load_config: did the user name archive_root, or is it the default place?
    "archive_retention_days": 90,     # legacy setting; age never authorizes archive removal
    "archive_review_days": 30,       # read-only session review, including retention=0; 0 disables reminders
    "archive_review_seconds": 15,    # bounded archive inventory/content proof; incomplete means held
    "archive_roots": {},              # {folder: idle_days}: its child folders are archived once done
    "archive_backups": [],            # those of archive_roots that hold old backups of mods, which may leave this drive as well
    #                                   once archived on another one; everywhere else a backup folder stays (Forever)
    "archive_after_days": 14,         # agent_output task folders: done and idle this long
    "min_idle_days": 7,               # no WRITE for this long; sooner only via .housekeep-closed
    "read_veto_hours": 48,            # a READ this recent blocks archiving, a search through all folders aside (housekeep_reads.py)
    "builds": {},                     # old compiler output: housekeep_builds.py and docs/RETENTION.md
    "watched": [],                    # more folders our work writes to, for the size limit below
    "limit_gib": 0,                   # all of them together (agent_output, builds.roots, temp, watched): soft, 0 = none
    "budget_gib": 0,                  # agent output above this: done folders idle >= min_idle_days go, oldest first
    "pin_warn_gib": 1,                # a .housekeep-keep folder this big is named in the session note
    "fast_while_away_minutes": 10,    # nobody at the PC this long and no game: the background run works 10x faster; 0 = never
    "look_minutes": 60,               # one walk over all these folders, at most this long a day; it goes on the next day
    "low_space_warn_gib": 25,         # the drive has less than this left: the user is told
    "loss_warn_gib": 30,              # the drive lost this much within three days: the user is told
    "growth_warn_gib": 5,             # agent output grew more than this since the previous daily run: session note
    # The daily run (tools/housekeep_daily.py) starts with a session or, after a yes, from an hourly Windows task.
    "daily_enabled": True,
    "daily_every_hours": 20,          # at most one run per this many hours
    "daily_plan_minutes": 10,         # separate limit for the background inventory and plan
    "daily_plan_max_minutes": 80,     # a plan cut off at its limit gets double the time next run, up to this
    "daily_minutes": 10,              # time box: no new action starts after this; the rest waits for the next run
    "pause_while_running": ["SkyrimVR.exe", "SkyrimSE.exe", "vrserver.exe", "vrcompositor.exe"],
    "min_bytes": 1048576,             # recreatable / link candidates below this are not worth a hash
    "gzip_after_days": 7,
    "recycle_after_days": 90,
    "free_goal_gib": 0,               # keep this much of each drive free; 0 = worked out per drive (housekeep_space.goal)
    "free_floor_gib": 0,              # report warns within 20 GiB of it; 0 = no floor
    # The toolkit's OWN temp dirs: immediate children of the system temp dir whose name starts with one of these.
    # tests/test_temp_hygiene.py fails when a prefix the code creates is missing here.
    "temp_prefixes": ["skyrim-harness-", "python-free-path-", "toolkit-nojq-", "toolkit-plugins-",
                      "toolkit-localappdata-", "toolkit-loadorder-", "toolkit-precedence-", "t11-nohome-",
                      "p6t11-nohome-", "p6t12-nohome-", "p6fixA-nohome-", "p6fixA-i1-", "p6fixA-b1-",
                      "hc-xedit-", "modinst_", "codehair-dec-", "codehair-hash-", "codehair-mif-",
                      "codehair-mut-", "codehair-papyrus-", "codehair-pkg-", "codehair-sec-",
                      "codehair-spriggit-", "codehair-test-", "mod-issue-finder-selftest-"],
    "temp_after_hours": 24,           # nothing in the dir or its direct children newer than this
    "sweep_every_hours": 6,           # session start launches a sweep at most this often
    "codex_sessions_warn_gib": 5,     # session note when ~/.codex/sessions passes this
    "worktrees_warn": 10,             # session note when the toolkit repo has more worktrees than this
    "recycle_bin_warn_gib": 10,       # session note when the Recycle Bin passes this; queried once a day; 0 = off
}
LAUNCH_RE = re.compile(r"^launch-(\d{8})-(\d{6})$")
STAMP_RE = re.compile(r"^(\d{8})_(\d{6})$")
GIB = 1024 ** 3


# --------------------------------------------------------------------------- config and paths

def load_config(path: Path | None) -> dict:
    cfg = dict(DEFAULTS)
    p = Path(path) if path else DEFAULT_CONFIG
    if p.is_file():
        data = json.loads(p.read_text(encoding="utf-8"))
        unknown = sorted(set(data) - set(DEFAULTS) - {"root", "_comment"})
        if unknown:
            raise ValueError("unknown config key(s) in {}: {}".format(p, ", ".join(unknown)))
        cfg.update(data)
    elif path:
        raise ValueError("config not found: {}".format(p))
    cfg["root"] = Path(cfg.get("root") or TOOLKIT_ROOT)
    minutes = cfg["daily_plan_minutes"]
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not math.isfinite(minutes) or minutes <= 0:
        raise ValueError("daily_plan_minutes must be finite and positive")
    cap = cfg["daily_plan_max_minutes"]
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(cap) or cap < minutes:
        raise ValueError("daily_plan_max_minutes must be a finite number no smaller than daily_plan_minutes")
    days = cfg["superseded_after_days"]
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not math.isfinite(days) or days < 0:
        raise ValueError("superseded_after_days must be a finite nonnegative number")
    if not isinstance(cfg["staging_roots"], list) or any(not isinstance(p, str) or not p for p in cfg["staging_roots"]):
        raise ValueError("staging_roots must be a list of nonempty paths")
    stage_roots = [_real(_abs(cfg, p)) for p in cfg["staging_roots"]]
    if any(a == b or _strictly_inside(a, b) or _strictly_inside(b, a)
           for i, a in enumerate(stage_roots) for b in stage_roots[i + 1:]):
        raise ValueError("staging_roots must not overlap")
    if not isinstance(cfg["archive_backups"], list) or any(not isinstance(p, str) or not p for p in cfg["archive_backups"]) or \
            not {_key(_abs(cfg, p)) for p in cfg["archive_backups"]} <= {_key(_abs(cfg, p)) for p in cfg["archive_roots"]}:
        raise ValueError("archive_backups must be a list of folders that are in archive_roots too")
    own = _real(cfg["root"] / ".claude")
    if any(a == own or _strictly_inside(a, own) or _strictly_inside(own, a) for a in (_real(_abs(cfg, p)) for p in cfg["archive_backups"])):
        raise ValueError("archive_backups must not name the toolkit's own folder or one around it: {}".format(own))
    cfg["archive_named"] = bool(cfg["archive_root"])
    if not cfg["archive_root"]:
        cfg["archive_root"] = str(cfg["root"] / ".claude" / "archive")
    cfg["archive_root"] = str(_abs(cfg,cfg["archive_root"]))
    cfg["settings_file"], cfg["settings_file_there"] = str(p), p.is_file()
    return cfg


def settings_changed(cfg) -> str:
    """Why the settings this run started with no longer hold, or "". A run can wait for hours while the user is at the PC, and
    an approval they withdraw or a rule they add meanwhile must count for it too."""
    if "settings_file" not in cfg:                          # made by hand: a test, or a caller with its own
        return ""
    path = Path(cfg["settings_file"])
    try:
        if not cfg["settings_file_there"] and not path.exists():
            return ""                                       # it runs on the defaults, as it did at the start
        return "" if load_config(path) == cfg else "the settings were changed while it ran"
    except (OSError, ValueError) as exc:
        return "the settings cannot be read ({})".format(exc)


def on_another_drive(folder, place) -> bool:
    """PLACE is on another drive than FOLDER. One that cannot be asked counts as the same: nothing may leave for it."""
    try:
        return os.stat(folder).st_dev != os.stat(place).st_dev
    except OSError:
        return False


def _changed(path) -> float:
    """When anything about PATH itself last changed: made, written, moved or renamed, whatever its other dates say. Reading does
    not count. Only Windows has to be asked separately."""
    if os.name != "nt":
        return os.lstat(path).st_ctime
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    # Attributes only, shared with everybody. FILE_FLAG_BACKUP_SEMANTICS opens folders too, OPEN_REPARSE_POINT a link itself.
    handle = k32.CreateFileW(str(path), 0x80, 7, None, 3, 0x02200000, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        basic = (ctypes.c_longlong * 5)()                   # FILE_BASIC_INFO: created, read, written, changed, attributes
        if not k32.GetFileInformationByHandleEx(handle, 0, basic, ctypes.sizeof(basic)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(handle)
    # Many programs copy with a function that carries the last change of the original along: then only "created" is new.
    return max(basic[0], basic[3]) / 10 ** 7 - 11644473600  # 100 ns steps since 1601


def put_here(folder: Path) -> float:
    """When the newest part of FOLDER came to its place. A copy keeps the times of the file it was made from, so by those a
    backup of yesterday can look years old."""
    newest = _changed(folder)
    for dp, dirs, files in os.walk(folder, onerror=_raise):
        planning_rest()
        newest = max([newest, *(_changed(os.path.join(dp, name)) for name in dirs + files)])
    return newest


def _raise(error):
    raise error


def _abs(cfg, p) -> Path:
    q = Path(p)
    return q if q.is_absolute() else cfg["root"] / q


def _key(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


# Scoped to the daily planning pass. Interactive planning and all apply-time proofs read fresh data.
daily_planning = ContextVar("daily_planning", default=None)


def planning_checkpoint():
    """Stop here when a game starts or the time is up. The daily plan does the piece it is in over after the game."""
    control = daily_planning.get()
    if control is not None:
        control.check()


def planning_rest():
    """planning_checkpoint for a place where no file and no folder is open: the daily plan waits here while a game runs."""
    control = daily_planning.get()
    if control is not None:
        control.rest()


def planning_unit(work):
    """WORK(), which opens files or folders: see PlanningControl.unit."""
    control = daily_planning.get()
    return work() if control is None else control.unit(work)


def planning_phase(name):
    control = daily_planning.get()
    if control is not None:
        control.phase(name)


def planning_timeout(limit):
    control = daily_planning.get()
    return limit if control is None else min(limit, control.remaining())


def blake(path, chunk=1 << 20) -> str:
    """A current content proof; never rewind a concurrent writer's timestamps."""
    control = daily_planning.get()
    if control is None:
        return _archive_module()._retirement_hash(Path(path), float('inf'), chunk)
    return control.hash_file(Path(path), lambda: _archive_module()._retirement_hash(
        Path(path), float('inf'), chunk, checkpoint=planning_checkpoint))



def activity(folder: Path) -> tuple:
    """(newest write, newest read) of any file under `folder`. NTFS keeps last-access times on this machine (fsutil
    disablelastaccess = 2, verified 2026-10-28), so a build linking a library or a session reading its staging shows
    up. 2026-10-28: a write-only signal let a cleanup take a .lib a live build was linking. Reads are noisy too
    (a disk scan reads whole trees), so a read only VETOES for read_veto_hours; idleness is measured on writes."""
    w = r = 0.0
    for p in walk_files(folder):
        st = p.stat()
        w, r = max(w, st.st_mtime), max(r, st.st_atime)
    return w, r


def newest_activity(folder: Path) -> float:
    """Newest write or read of any file (activity), or newest directory write (newest_mtime; uncertain = active)."""
    if FOLDER_FACTS and daily_planning.get() is not None:
        return _daily_task_activity(folder)
    return max(*activity(folder), newest_mtime(folder))


def _daily_task_activity(folder: Path) -> float:
    return _daily_task_facts(folder)["latest"]


TASK_FACTS_GOOD_FOR = 3 * 86400     # a plan cut short goes on with them the next day; an older one looks at the folder again


def _daily_task_facts(folder: Path) -> dict:
    """What planning asks about a work folder, from one walk, and kept until the plan is complete: these walks are most of a
    plan's time, and a game or the time limit made every run start over. Good enough for the list only. An archive action
    reads its folder again before it is planned, and apply proves everything anew."""
    control = daily_planning.get()
    if control is None:
        return _scan_task(folder)
    return control.remember("task-facts", folder, control.identity(folder), lambda: _scan_task(folder),
                            validate=lambda facts: isinstance(facts, dict) and 0 <= time.time() - facts.get("at", 0) < TASK_FACTS_GOOD_FOR)


def _scan_task(folder: Path) -> dict:
    """{files, bytes, wrote, read, latest, at, windows} from Windows directory-entry metadata; LATEST counts folders as well,
    and WINDOWS says when the files were last read (housekeep_reads.window)."""
    count = size = 0
    windows = set()
    wrote = read = latest = 0.0
    at = time.time()
    pending = [folder]
    while pending:
        planning_checkpoint()
        directory = pending.pop()
        info = directory.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError(f"symbolic link or reparse point is not a cleanup target: {directory}")
        latest = max(latest, info.st_mtime)
        with os.scandir(directory) as entries:
            for entry in entries:
                planning_checkpoint()
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise OSError(f"symbolic link or reparse point inside cleanup target: {entry.path}")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                else:
                    count, size = count + 1, size + info.st_size
                    wrote, read = max(wrote, info.st_mtime), max(read, info.st_atime)
                    if info.st_atime > at - housekeep_reads.KEPT_S:
                        windows.add(housekeep_reads.window(info.st_atime))
    return {"files": count, "bytes": size, "wrote": wrote, "read": read, "latest": max(latest, wrote, read), "at": at,
            "windows": sorted(windows)}


_READS_RECORDED = {}


def reads_recorded(folder: Path) -> bool:
    """Measure using owned scratch on the same volume; never backdate source files."""
    return _archive_module().reads_recorded(folder, _READS_RECORDED)



def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def newest_mtime(folder: Path) -> float:
    """Uncertain activity is active; directory writes count even when no file was added."""
    try:
        newest = folder.stat().st_mtime
        for dp, dirs, files in os.walk(folder, onerror=walk_error):
            for name in dirs + files:
                planning_rest()
                newest = max(newest, os.stat(os.path.join(dp, name)).st_mtime)
        return newest
    except OSError:
        return float("inf")


def fingerprint(folder: Path):
    """(file count, total bytes, newest mtime) -- the cheap 'has this folder changed' check for whole-folder
    actions. Hashing 245k snapshot files twice would cost minutes for no extra safety on a folder nothing writes."""
    n = size = 0
    newest = 0.0
    for p in walk_files(folder):
        st = p.stat()
        n += 1
        size += st.st_size
        newest = max(newest, st.st_mtime)
    return [n, size, round(newest, 3)]


class ProtectionUnavailable(OSError):
    """A Forever rule could not be evaluated. Nothing is planned or applied: a rule that silently evaluates to "nothing
    is protected" is the one failure this tool must never have."""


def _in_git_work_tree(root: Path) -> bool:
    p = Path(os.path.abspath(str(root)))
    return any((q / ".git").exists() for q in (p, *p.parents))


def tracked_files(root: Path) -> set:
    """Every git-tracked file under root. Fails CLOSED (ProtectionUnavailable) when git cannot answer for a root that
    is in a work tree -- dubious ownership, a broken index, a timeout, no runnable git -- instead of returning an empty
    set that switches the git-tracked protection off without a word (sweep 2026-10-25; X4 679bc4a)."""
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, timeout=planning_timeout(120),
                             **NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        planning_rest()
        if isinstance(e, OSError) and not _in_git_work_tree(root):
            return set()                         # no git, and no repository either: nothing here is tracked
        raise ProtectionUnavailable("git tracked-file protection unavailable ({}: {})".format(type(e).__name__, e)) from e
    if out.returncode != 0:
        err = out.stderr.decode("utf-8", "replace").strip()
        if "not a git repository" in err.lower():
            return set()                         # a plain folder: nothing here is tracked
        raise ProtectionUnavailable("git tracked-file protection unavailable (git ls-files exit {}: {})".format(
            out.returncode, err[:300] or "no message"))
    return {_key(root / p) for p in out.stdout.decode("utf-8", "replace").split("\0") if p}


def evidence_links(cfg) -> set:
    """Every agent-output path a project doc links to (written relative to the root, as docs link them). A linked
    file is never planned for anything."""
    links = set()
    prefixes = []                                # root-relative spellings (resolved against the root)
    roots = [_abs(cfg, r) for r in [*cfg["agent_output"], *cfg["staging_roots"], *cfg.get("archive_roots", {})]]
    for root in roots:
        try:
            rel = os.path.relpath(os.path.abspath(str(root)), os.path.abspath(str(cfg["root"])))
        except ValueError:                       # another drive: docs cannot link it root-relatively
            continue
        if rel.split(os.sep)[0] != "..":
            prefixes.append(re.escape(rel.replace("\\", "/")))
    if not roots:
        return links
    flags = re.I if os.name == "nt" else 0
    start_re = re.compile("(?:{})/".format("|".join(prefixes)), flags) if prefixes else None
    # Root and document patterns, decoded views and repeated log entries can all yield the same
    # suffix. Bound the matching text visited separately from the candidate prefixes we expand.
    seen = set()
    work = budget = 8 * 1024 * 1024
    for doc in cfg["evidence_docs"]:
        p = _abs(cfg, doc)
        if not p.is_file():
            continue
        doc_prefixes = []                        # absolute and doc-relative spellings (resolved against the doc)
        for root in roots:
            doc_prefixes.append(re.escape(str(root).replace("\\", "/")))
            try:
                doc_prefixes.append(re.escape(os.path.relpath(root, p.parent).replace("\\", "/")))
            except ValueError:
                pass                             # cross-drive documents can still use the absolute spelling
        doc_re = re.compile("(?:{})/".format("|".join(doc_prefixes)), flags)
        text = p.read_text(encoding="utf-8", errors="replace")
        # Conservative reference discovery, not a Markdown parser (sweep 2026-10-25; X4 34133b7, c6d4760). A link may
        # hold spaces and parentheses (`_CLAUDE_OUTPUT/Mod (v2) notes/x.md`), so every cut of the rest of the line at a
        # delimiter is a candidate: stopping at the FIRST space or ')' silently lost evidence. Literal, %-escaped and
        # backslash-escaped spellings can all name a real file. Too many candidates refuses rather than truncates.
        views = {text, unquote(text)}
        views |= {re.sub(r"\\([!\"#$%&'()*+,./:;<=>?@\[\]^_`{|}~\\-])", r"\1", s) for s in tuple(views)}
        for view in views:
            for number, line in enumerate(view.splitlines(), 1):
                planning_rest()
                for pattern, base in ((start_re, cfg["root"]), (doc_re, p.parent)):
                    if pattern is None:
                        continue
                    for start in pattern.finditer(line):
                        length = len(line) - start.start()
                        if length > 32768:
                            raise ProtectionUnavailable(
                                "an evidence reference line in {}:{} is too long to read safely".format(doc, number))
                        work -= length
                        if work < 0:
                            raise ProtectionUnavailable(
                                "too much matching text for evidence discovery in {}:{}".format(doc, number))
                        tail = line[start.start():]
                        # The base matters even for identical text. Keep the tail case-sensitive so
                        # distinct literal spellings still get exactly the same cuts as before.
                        identity = (base, tail)
                        if identity in seen:
                            continue
                        seen.add(identity)
                        ends = [i for i, ch in enumerate(tail) if ch.isspace() or ch in ")]\"'`<>|.,;:*"]
                        for end in ends + [len(tail)]:
                            planning_rest()
                            candidate = tail[:end]
                            if candidate:
                                budget -= len(candidate)
                                q = Path(candidate)
                                links.add(_key(q if q.is_absolute() else base / q))
                            if budget < 0 or len(links) > 50000:
                                raise ProtectionUnavailable(
                                    "evidence references in {}:{} exceed the safe discovery bound".format(doc, number))
    return links


class Guard:
    """The Forever class and the per-run exclusions, in one place: plan and apply both ask it."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.tracked = tracked_files(cfg["root"])
        for r in cfg["staging_roots"]:
            root = _abs(cfg, r)
            if not staging_root_refusal(root, cfg) and root.is_dir():
                self.tracked.update(tracked_files(root))
        seen = {_key(cfg["root"])}
        roots = [*cfg["agent_output"], *cfg["launch_logs"], *cfg["legacy_snapshots"],
                 *cfg["scratch"], *cfg.get("archive_roots", {})]
        for value in roots:
            root = _abs(cfg, value)
            if _key(root) in seen or root.is_relative_to(cfg["root"]):
                continue
            seen.add(_key(root))
            try:
                info = root.lstat()
            except FileNotFoundError:
                continue
            if root.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                continue
            if root.is_dir():
                self.tracked.update(tracked_files(root))
        self.nested = {}                      # folder -> why everything in it stays ("" = judged file by file)
        self.links = evidence_links(cfg)
        # A doc line naming the output root itself (`out/*.log`, `out/<task>/README.md`) protects no file under it: every
        # finished task would otherwise read as linked evidence, forever, with nothing said.
        self.output_roots = {_key(_abs(cfg, r)) for r in cfg["agent_output"]}
        self.globs = [g.lower() for g in cfg["protected_globs"]]
        self.leaving_backups = [_key(_abs(cfg, r)) for r in cfg["archive_backups"]
                                if _archive_named(cfg) and on_another_drive(_abs(cfg, r), _abs(cfg, cfg["archive_root"]))]

    def lets_go(self, folder) -> bool:
        """FOLDER itself is a backup that may leave: a direct subfolder of a root of archive_backups."""
        return os.path.dirname(_key(folder)) in self.leaving_backups

    def too_new(self, folder, now) -> str:
        """Why the backup FOLDER may not leave yet, or "": the days of its root count from when it was put here."""
        if not self.lets_go(folder):
            return ""
        days = {_key(_abs(self.cfg, r)): d for r, d in self.cfg["archive_roots"].items()}[os.path.dirname(_key(folder))]
        return "" if (now - put_here(Path(folder))) / DAY >= max(days, self.cfg["min_idle_days"]) else "a backup made or moved here lately"

    def _leaving_backup(self, path) -> bool:
        """PATH is in one of the folders below a root of archive_backups, not loose in that root itself."""
        parent = os.path.dirname(_key(path))
        return any(parent.startswith(root + os.sep) for root in self.leaving_backups)

    def why_protected(self, path, archived=False) -> str:
        """Why PATH stays, or "". ARCHIVED: asked for the original of a verified archive, the one case in which a backup the
        user named in archive_backups may go; every other rule holds for it too."""
        p = str(path)
        low = p.replace("\\", "/").lower()
        if low.endswith(SAVE_EXTS):
            return "save"
        if low.endswith(".etl"):
            return "source measurement (ETL)"
        # Folder names BELOW the configured root only: a root that itself sits under ".../backups/..." must not
        # make every file look protected (or, read the other way, make the rule meaningless).
        try:
            rel = os.path.relpath(os.path.abspath(p), os.path.abspath(str(self.cfg["root"])))
        except ValueError:                       # another drive: no relative form, judge the whole path
            rel = p
        rel_parts = rel.replace("\\", "/").lower().split("/")
        # docs/RETENTION.md's Forever names, in code: a known-good baseline (a folder or file named known-good*) and the
        # toolkit's audit log. Judged below the root, like "backup", so a root named that way does not protect all.
        named = rel_parts if not rel.startswith("..") else low.split("/")
        if any(part.startswith("known-good") for part in named):
            return "known-good baseline"
        if named[-1] == "audit_log.txt":
            return "audit log"
        if archived and self._leaving_backup(p):
            pass
        elif not rel.startswith(".."):
            if any("backup" in part for part in rel_parts[:-1]):
                return "backup folder"
        elif any("backup" in part for part in low.split("/")[:-1]):
            return "backup folder"
        k = _key(p)
        whole = self._nested_repository(os.path.dirname(k))
        if whole:
            return whole
        if k in self.tracked:
            return "git-tracked"
        if self._linked(k, archived):
            return "linked evidence"
        if any(fnmatch.fnmatch(low, g) for g in self.globs):
            return "protected_globs"
        return ""


    def _linked(self, key, archived=False) -> bool:
        """A project doc links to KEY or to a folder above it (not to an output root itself). Asked upwards from the file: a
        project's docs can hold ten thousand links, and a run asks about a hundred thousand files. ARCHIVED: a line like "the old
        backups are under <root>/" does not keep every backup in a root of archive_backups either."""
        if key in self.links:
            return True
        end = key.rfind(os.sep)
        while end != -1:
            if key[:end] in self.links and key[:end] not in self.output_roots \
                    and not (archived and key[:end] in self.leaving_backups):
                return True
            end = key.rfind(os.sep, 0, end)
        return False

    def _nested_repository(self, folder) -> str:
        """A repository inside a task folder tracks files the outer one knows nothing of: read its list on the first question
        about it. Why the whole folder stays, when the list cannot be read."""
        if folder in self.nested:
            return self.nested[folder]
        root, parent, why = _key(self.cfg["root"]), os.path.dirname(folder), ""
        if folder != root and os.path.lexists(os.path.join(folder, ".git")):
            why = "in a git repository that could not be read"
            try:
                out = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                                     timeout=planning_timeout(30), encoding="utf-8", errors="replace", **NO_WINDOW)
                if out.returncode == 0 and os.path.samefile(out.stdout.strip(), folder):
                    self.tracked.update(tracked_files(Path(folder)))
                    why = ""
            except (OSError, subprocess.SubprocessError, ProtectionUnavailable):
                planning_rest()
        elif folder != root and parent != folder:
            why = self._nested_repository(parent)
        self.nested[folder] = why
        return why


# --------------------------------------------------------------------------- task folders

def task_folders(cfg, held=None):
    """[(path, state)] under every agent_output root; state is "idle", "active" or "loose".

    A folder directly in a root is a task folder, judged active as a whole. A folder named in nested_task_roots
    is a root of its own (recursively). A LOOSE file -- one sitting directly in a root, not inside a task folder --
    is never a candidate: that is where shared live state lives (a service's events.jsonl, a status JSON a session
    rewrites). Making an append-only log read-only would break its next write, and a log appended once a week
    walks straight through the activity gate."""
    out = []
    held = [] if held is None else held
    cutoff = time.time() - cfg["active_hours"] * 3600
    nested = {_key(_abs(cfg, n)) for n in cfg["nested_task_roots"]}

    def visit(folder: Path):
        for e in sorted(os.scandir(folder), key=lambda e: e.name):
            planning_rest()
            p = Path(e.path)
            try:
                info = p.lstat()
                if p.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise OSError("symbolic link or reparse point is not a cleanup target: {}".format(p))
                if e.is_dir(follow_symlinks=False) and _key(p) in nested:
                    visit(p)
                elif e.is_dir(follow_symlinks=False):
                    out.append((p, "active" if newest_activity(p) > cutoff else "idle"))
                else:
                    out.append((p, "loose"))
            except OSError as exc:
                held.append({"path": str(p), "reason": str(exc), "bytes": None})

    for r in cfg["agent_output"]:
        root = _abs(cfg, r)
        try:
            info = root.lstat()
            if root.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                raise OSError("configured root is a symbolic link or reparse point")
            if not root.is_dir():
                raise OSError("configured root is not a directory")
            visit(root)
        except OSError as exc:
            held.append({"path": str(root), "reason": str(exc), "bytes": None})
    return out


# --------------------------------------------------------------------------- archive: is this work DONE?
DAY = 86400
KEEP_PIN, CLOSED_MARK = ".housekeep-keep", ".housekeep-closed"


class _SpanWord(str):
    """A path-like word split out of a backticked span: a quoted path with spaces splits into fragments
    (`"C:/GOG Games/The Elder..."` gives `games/the`), so a word holds a task only by whole path components, never as
    a substring of the task's path (release review: such a fragment held every task under the install)."""


def live_state_tokens(cfg) -> set:
    """Backticked names in the `## Live state` block of the instruction files: work a session is still holding."""
    toks = set()
    for doc in ("CLAUDE.md", "AGENTS.md"):
        try:
            text = (cfg["root"] / doc).read_text(encoding="utf-8")
        except OSError:
            continue
        m = re.search(r"^## Live state.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
        if m:
            for span in re.findall(r"`([^`\n]+)`", m.group(1)):
                toks.add(span.replace("\\", "/").rstrip("/").lower())
                # A line often names its task only inside a command (an undo or revert line), so each path-like
                # word of the span holds too (review 2026-11-29: such a task was not held).
                for word in span.split():
                    word = word.strip("\"'(),;").replace("\\", "/").rstrip("/").lower()
                    if "/" in word:
                        toks.add(_SpanWord(word))
    # The block's own instructions may name a whole output root as an example; that holds no one task. A session's
    # line need not be a bullet (release review 2026-11-02: the install's block only asks for "one line per session").
    whole = {str(r).replace("\\", "/").rstrip("/").lower() for r in cfg.get("agent_output", ())}
    return toks - whole


def rb_job_cwds() -> list:
    p = Path(os.path.expanduser("~")) / ".claude" / "tools" / "resource-budget" / "ledger.json"
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []                               # no budget tool here: no jobs to hold for
    except OSError:
        return None
    try:
        return [_key(e["cwd"]) for e in json.loads(text).get("entries", []) if e.get("cwd")]
    except (ValueError, AttributeError, TypeError):
        return None                             # unreadable is not "nothing is running": is_done holds the work


def names_build(tokens: set, build: Path, root: Path) -> bool:
    """A Live state token names this build folder, something in it, or a folder above it up to ROOT itself. A token for
    something beside it (another worktree, another task) does not."""
    inside = "/{}/{}/".format(build.parent.name, build.name).lower()
    if any(inside in "/" + t for t in tokens):
        return True
    folder = build
    while True:
        name, path = folder.name.lower(), str(folder).replace("\\", "/").lower()
        if any(t == name and folder != build or path.endswith("/" + t) and "/" in t or path == t for t in tokens):
            return True
        if folder == root or folder == folder.parent:
            return False
        folder = folder.parent


# By name only, nothing opens them. The archive may be a share that others can open. The YAML files are SkyrimNet's.
KEY_FILES = (".env", ".env.*", "*.pem", "*.pfx", "*.key", "id_rsa*", "id_ed25519*", "*api_key*", "credentials*", "auth.json",
             "openrouter.yaml", "providers.yaml", "auth.yaml")


def named_in_live_state(task: Path, tokens: set) -> bool:
    """A Live state token names this task folder, or something in it."""
    name = task.name.lower()
    path = str(task).replace("\\", "/").lower()
    parent = task.parent.name.lower()
    # A path token also holds the task it starts with or names as <parent>/<task>/ (an absolute path under the task
    # names it that way too).
    return any(t == name or path.endswith("/" + t) or t.endswith("/" + name)
               or (len(t) > 8 and t in path and not isinstance(t, _SpanWord))
               or ("/" in t and (t.startswith(name + "/") or "/{}/{}/".format(parent, name) in "/" + t + "/"))
               for t in tokens)


PACKED = (".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".zst", ".bak")


def is_done(task: Path, idle_days: float, tokens: set, cwds: list, guard) -> str:
    """'' when `task` is finished work; otherwise why it is still in use or must stay. idle_days is measured by the
    caller. Written-recently is the weakest signal (a read leaves no mtime), so every other gate is independent."""
    if marked(task):
        return "pinned (.housekeep-keep)"
    if cwds is None:
        return "the rb ledger could not be read, so a running job may work here"
    if named_in_live_state(task, tokens):
        return "named in the Live state block"
    k, leaving = _key(task), guard.lets_go(task)
    if any(c == k or c.startswith(k + os.sep) for c in cwds):
        return "a running rb job works here"
    for dp, dirs, files in os.walk(task):
        planning_rest()
        if ".git" in dirs or ".git" in files:
            return "a git repository"
        for f in files:
            if leaving and f.lower().endswith(PACKED):
                return "a backup with an archive file, and saves could be in that"
            if fnmatch.fnmatch(f.lower(), 'owned-session*.json') or fnmatch.fnmatch(f.lower(), '*ownership*.json'):
                # Legacy receipts have no common release schema. A dead/reused PID, age or an
                # unqualified `released` field cannot prove that the owner's work is finished.
                return "holds an ownership receipt without qualified release proof"
            if f.lower().endswith(SAVE_EXTS):
                return "holds a save"
            if any(fnmatch.fnmatch(f.lower(), name) for name in KEY_FILES):
                return "holds a file of keys or passwords"
            if guard.globs and guard.why_protected(os.path.join(dp, f), archived=leaving) == "protected_globs":
                return "holds a protected_globs file"
    return ""


def archive_facts(folder, windows=None):
    """One bounded-memory metadata pass for fingerprint and write/read activity. WINDOWS, a set, gets when files were read."""
    n = size = 0
    wrote = read = 0.0
    for p in walk_files(folder):
        st = p.stat()
        n += 1
        size += st.st_size
        wrote, read = max(wrote, st.st_mtime), max(read, st.st_atime)
        if windows is not None:
            windows.add(housekeep_reads.window(st.st_atime))
    return [n, size, round(wrote, 3)], wrote, read


def _run_from(users, folder) -> str:
    who = users.running(folder)
    return who and "{} names it".format(who)


def _folder_users(cfg, folders):
    """Who may be using one of FOLDERS without writing there: housekeep_reads.Users, with the builds the last walk found."""
    daily = _daily_module()
    builds = daily.known_builds(cfg)
    if builds is None:
        print("  NOTE every recent read keeps its folder, a search's too: the last walk through the work folders is missing, older than "
              "3 days or did not cover them all, so builds that use them are not known")
    return housekeep_reads.Users(cfg["root"], folders, builds, daily.housekeep_builds._config_texts,
                                 planning_rest)


def _archive_named(cfg) -> bool:
    return bool(cfg["archive_root"]) if cfg["archive_named"] is None else cfg["archive_named"]


def archive_place(cfg, folder, size) -> dict:
    """Where FOLDER may be archived: housekeep_destination.choose for this install."""
    root = str(_abs(cfg, cfg["archive_root"] or ".claude/archive"))
    return destination.choose(folder, size, archive_root=root if _archive_named(cfg) else "", local_root=root,
                              floor=max(cfg["free_floor_gib"], 1) * GIB,
                              saving=lambda work: destination.saving(work, _archive_module().open_unrecorded))


def flush_to_disk(path) -> None:
    """The file is on the disk, not only in memory: after a power cut a zip that was only written would be damaged, and the
    original gone."""
    with open(path, "r+b") as stream:
        os.fsync(stream.fileno())


def archive_and_delete(cfg, action, extra, ha, taken_back=lambda: "") -> dict:
    """Zip one finished folder, prove the zip, then delete the original -> what stayed, {path: why}. Folder by folder, so
    that each one's space is free before the next is zipped. A zip that cannot be proven leaves the folder as it was, and so
    does a user who took the permission back: TAKEN_BACK() says why, since a large folder is zipped for half an hour and more."""
    record = ha.archive_folder(Path(action["path"]), Path(action["nas"]), None, extra)
    place, proven = _abs(cfg, cfg["archive_root"] or ".claude/archive"), "not proven"
    try:
        if _archive_named(cfg) and destination.stranger(place):
            raise OSError("{} went away while it was used".format(place))
        flush_to_disk(record["zip"])
        ha.verify_source(Path(action["path"]), record)
        why, proven = taken_back(), "proven, but not used"
        if why:
            raise OSError(why)
    except (OSError, ValueError, ha.ArchiveError) as exc:
        os.unlink(Path(action["path"]) / ha.STUB)       # written a moment ago; it would say that this folder is archived
        raise OSError("the original stays, its zip is {}: {} ({})".format(proven, record["zip"], exc)) from exc
    return {path: why for path, why in delete_archived(action["path"], record, ha._hash).items() if why}


ARCHIVED_STAYS = "kept: stays here when its folder is archived (backups, notes, evidence)"


def archive_selection(cfg, guard, tasks, now, held=None, inventory=None) -> tuple:
    """([action], rows) for every done folder due: closed first, then by age; over budget, down to min_idle_days."""
    tokens, cwds = live_state_tokens(cfg), rb_job_cwds()
    held = [] if held is None else held
    inventory = {} if inventory is None else inventory
    inventory.update(roots=[str(_abs(cfg, r)) for r in cfg["archive_roots"]], roots_held=0,
                     candidates_inspected=0, candidates_held=0)
    # from_root: the folder lives under archive_roots, which the file-level loop never scans, so its kept bytes are
    # counted here; agent_output folders that stay are counted by that loop instead (rows must sum to the scan).
    cands = [(t, cfg["archive_after_days"], False) for t, s in tasks if s != "loose"]
    for root, days in cfg["archive_roots"].items():
        r = _abs(cfg, root)
        try:
            st = r.lstat()
            if r.is_symlink() or getattr(st, "st_file_attributes", 0) & 0x400:
                raise OSError("archive root is a symbolic link or reparse point")
            if not r.is_dir():
                raise OSError("archive root is not a directory")
            cands += [(Path(e.path), days, True) for e in os.scandir(r) if e.is_dir(follow_symlinks=False)]
        except OSError as exc:
            inventory["roots_held"] += 1
            held.append({"path": str(r), "reason": str(exc), "bytes": None, "scope": "archive"})
    inventory["candidates_requested"] = len(cands)
    info, total = [], 0
    actions, rows, pins = [], {}, []
    held_back = inventory.setdefault("done_but_nowhere_to_go", {})       # {why: bytes}: these stay counted by the caller

    def keep(row, n, from_root):
        if from_root:
            rows[row] = rows.get(row, 0) + n

    hinted = FOLDER_FACTS and daily_planning.get() is not None
    recent = now - cfg["read_veto_hours"] * 3600
    users, searched = None, set()
    if hinted and cfg["read_veto_hours"] * 3600 <= housekeep_reads.KEPT_S:      # else a read could be older than is remembered
        users, seen = _folder_users(cfg, [t for t, _, _ in cands]), []
        for t, _, _ in cands:
            try:
                seen.append(_daily_task_facts(t)["windows"])
            except OSError:
                continue                                    # the loop below asks again and says why
        searched = housekeep_reads.searches(seen)

    def used(folder, windows, read):
        """When FOLDER was last read, searches through all folders aside when nobody else can have read it meanwhile."""
        if read <= recent or users is None or users.building(folder):
            return read
        return housekeep_reads.last_use(windows, searched, read)
    for t, days, from_root in cands:
        planning_rest()
        try:
            if hinted:
                facts = _daily_task_facts(t)
                windows = facts["windows"]
                fp, wrote, read = [facts["files"], facts["bytes"], round(facts["wrote"], 3)], facts["wrote"], facts["read"]
            else:
                windows = set()
                fp, wrote, read = archive_facts(t)
        except OSError as exc:
            inventory["candidates_held"] += 1
            held.append({"path": str(t), "reason": str(exc), "bytes": None, "scope": "archive"})
            continue
        inventory["candidates_inspected"] += 1
        total += fp[1]
        if (t / "ARCHIVED.md").exists():        # any size: linked evidence or a pin can keep more than a stub
            keep("kept: already archived", fp[1], from_root)
            continue
        idle = (now - wrote) / DAY if wrote else 0.0           # idleness: writes
        if used(t, windows, read) > recent:                     # but anybody reading here right now blocks it
            keep("kept: archive folder read within read_veto_hours", fp[1], from_root)
            continue
        closed = (t / CLOSED_MARK).exists()
        if not closed and not reads_recorded(t.parent):        # no read signal on this drive: only explicit "done"
            keep("kept: archive needs .housekeep-closed (this drive does not record reads)", fp[1], from_root)
            continue
        info.append((not closed, -idle, t, days, fp, idle, closed, from_root))
    info.sort(key=lambda x: (x[0], x[1]))
    measured = total
    over = cfg["budget_gib"] and total > cfg["budget_gib"] * GIB
    for _, _, t, days, fp, idle, closed, from_root in info:
        planning_rest()
        if marked(t) and fp[1] >= cfg["pin_warn_gib"] * GIB:
            pins.append((t, fp[1]))

        def due():
            # The budget lowers the bar for agent_output only; an archive_roots entry's own age is the user's number.
            return closed or idle >= cfg["min_idle_days"] and (idle >= days or bool(over) and not from_root)
        if not due():
            keep("kept: archive folder not due yet", fp[1], from_root)
            continue
        why = is_done(t, idle, tokens, cwds, guard) or (_run_from(users, t) if users else "")
        if why:
            keep("kept: archive folder not done ({})".format(why), fp[1], from_root)
            continue
        try:
            why = "" if closed else guard.too_new(t, now)
        except OSError as exc:
            why = "when it was put here cannot be read: {}".format(type(exc).__name__)
        if why:
            keep("kept: archive folder not due yet ({})".format(why), fp[1], from_root)
            continue
        if hinted:                                              # the facts can be hours old, and apply compares exactly
            size = fp[1]
            try:
                windows = set()
                fp, wrote, read = archive_facts(t, windows)
            except OSError as exc:
                inventory["candidates_held"] += 1
                inventory["candidates_inspected"] -= 1
                held.append({"path": str(t), "reason": str(exc), "bytes": None, "scope": "archive"})
                continue
            total, idle = total + fp[1] - size, (now - wrote) / DAY
            over = cfg["budget_gib"] and total > cfg["budget_gib"] * GIB
            if not due() or used(t, windows, read) > recent:
                keep("kept: archive folder used while the plan was made", fp[1], from_root)
                continue
        place = archive_place(cfg, t, fp[1])
        if place["folder"] is None:
            keep("kept: archive folder done, but {}".format(place["why"]), fp[1], from_root)
            held_back[place["why"]] = held_back.get(place["why"], 0) + (0 if from_root else fp[1])
            continue
        label = re.sub(r"[^\w.-]+", "_", t.parent.name) or "root"
        try:
            leaves = archive_worth(cfg, t, fp[1], guard)
        except OSError as exc:                                  # it changed meanwhile, or holds a link: its size is unknown now
            inventory["candidates_held"] += 1
            inventory["candidates_inspected"] -= 1
            held.append({"path": str(t), "reason": str(exc), "bytes": None, "scope": "archive"})
            continue
        if not leaves:
            keep("kept: archive folder done, but nothing of it would leave, or next to nothing (backups, notes, evidence)", fp[1], from_root)
            continue
        action = {"class": "archive", "path": str(t), "bytes": leaves, "fingerprint": list(fp),
                  "nas": str(Path(cfg["archive_root"]) / label), "idle_days": round(idle, 1),
                  "closed": closed}
        if read > recent:
            action["searched"] = read                           # apply lets this read pass, and no later one
        why = _archive_module().archive_scope(action, cfg)
        if why:
            keep("kept: archive scope ("+why+")",fp[1],from_root)
            continue
        actions.append(action)
        # Counted here for every folder: the file-level loop leaves out a folder that is archived.
        rows[ARCHIVED_STAYS] = rows.get(ARCHIVED_STAYS, 0) + fp[1] - leaves
        total -= leaves
        over = cfg["budget_gib"] and total > cfg["budget_gib"] * GIB
    return actions, rows, pins, measured


def walk_files(target: Path, strict=False):
    """Every file under target. Fails CLOSED: a symbolic link or reparse point (the target or anything inside it) and
    every walk error raise OSError. strict=True additionally stats every entry, so an unreadable one raises too."""
    def failed(error):
        raise error
    def linked(path):
        info = path.lstat()
        return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400)
    if linked(target):
        raise OSError("symbolic link or reparse point is not a cleanup target: {}".format(target))
    if target.is_file():
        yield target
        return
    for dp, dirs, fn in os.walk(target, onerror=failed):
        planning_rest()
        if strict:
            os.stat(dp)
        for name in dirs + fn:
            planning_rest()
            p = Path(dp) / name
            if linked(p):
                raise OSError("symbolic link or reparse point inside cleanup target: {}".format(p))
            if strict:
                os.stat(p)
        for f in fn:
            yield Path(dp) / f


# The 3.x snapshot-before-tool.sh store. User ruling 2026-10-20: its stamps are ROLLING (a stamp repeating the one
# before goes to the Recycle Bin), although the store sits under .claude/backups/. Only this one tool store: saves
# inside it, a backup folder inside a stamp, and every other backup folder stay Forever.
ROLLING_SNAPSHOT_STORE = "auto_snapshots"


def marked(folder) -> bool:
    """A .housekeep-keep in FOLDER or in any folder above it: a mark on a folder is meant for everything in it."""
    return any((parent / KEEP_PIN).exists() for parent in (Path(folder), *Path(folder).parents))


def marks_above(cfg) -> list:
    """A mark in or above a whole work folder keeps all of it: said every time, because it may just have been forgotten there."""
    builds = cfg["builds"] if isinstance(cfg["builds"], dict) else {}
    roots = [_abs(cfg, root) for root in dict.fromkeys([*cfg["agent_output"], *cfg["nested_task_roots"], *cfg["archive_roots"],
                                                      *builds.get("roots", []), *cfg["launch_logs"], *cfg["staging_roots"]])]
    found = {}
    for root in roots:
        mark = next((parent / KEEP_PIN for parent in (root, *root.parents) if (parent / KEEP_PIN).exists()), None)
        if mark:
            found.setdefault(str(mark), []).append(str(root))
    return ["nothing is cleaned in {}, because of the mark {}".format(", ".join(kept), mark) for mark, kept in found.items()]


def under_pin(path: Path, top: Path) -> bool:
    """A .housekeep-keep in this file's folder or any folder up to and including `top`."""
    for parent in path.parents:
        if (parent / KEEP_PIN).exists():
            return True
        if parent == top:
            return False
    return False


def archive_keeps(task: Path, guard) -> list:
    """What an archive leaves in place (user ruling 2026-11-02): every Forever name, and everything under a nested pin.
    The zip still holds a verified copy; only the local retirement skips them, so a baseline never moves from its path."""
    keep, leaving = [], guard.lets_go(task)
    for dp, ds, fs in os.walk(task):
        pinned = under_pin(Path(dp) / "x", task)
        keep += [_key(os.path.join(dp, f)) for f in fs if pinned or guard.why_protected(os.path.join(dp, f), archived=leaving)]
    return keep


def archive_extra(task: Path, guard) -> list:
    """What stays in TASK when it is archived, on top of the archive module's own README and receipts."""
    below = _key(task) + os.sep
    return [x for x in guard.tracked | guard.links if x.startswith(below)] + archive_keeps(task, guard)


def archive_leaves(task: Path, guard) -> int:
    """Bytes that leave the drive when TASK is archived: asked of the rule that later picks what is deleted."""
    ha, task = _archive_module(), Path(os.path.abspath(task))       # as archive_folder has it: what stays is known by its plain path
    victims = ha._victims(task, ha.keep_local(task, archive_extra(task, guard)))
    return sum(f.lstat().st_size for v in victims for f in ([v] if not v.is_dir() else walk_files(v)))


def archive_worth(cfg, task: Path, size: int, guard) -> int:
    """Bytes that archiving TASK of SIZE bytes frees; 0 when that is nothing, or next to nothing beside what stays here."""
    leaves = min(archive_leaves(task, guard), size)
    return 0 if leaves < min(cfg["min_bytes"], size - leaves) else leaves


def folder_protection(folder: Path, guard) -> str:
    """Master's whole-folder check at the point an action is recorded (launch, scratch): the first protected entry,
    a .housekeep-keep pin, or "". It overlaps protected_inside() on purpose (two layers, user ruling 2026-11-01);
    a named function so each layer can be switched off alone in a test and shown to keep the folder by itself."""
    for dp, ds, fs in os.walk(folder):
        for f in [Path(dp), *(Path(dp) / n for n in ds + fs)]:
            certainty.plain_path(f)
            why = guard.why_protected(f) or ('pinned' if f.name == KEEP_PIN else '')
            if why:
                return why
    return ""


def protected_inside(guard, folder: Path, cls: str = "") -> str:
    """Why a whole-folder action (launch, snapshot, scratch) may not take this folder: the first protected file in
    it, or "". A folder is recycled whole, so one save or one backup inside it keeps all of it, whatever the config
    names -- except the "backup folder" ABOVE a stamp of the rolling snapshot store (see ROLLING_SNAPSHOT_STORE)."""
    store = folder.parent if cls == "snapshot" and folder.parent.name.lower() == ROLLING_SNAPSHOT_STORE else None
    for f in walk_files(folder):
        why = guard.why_protected(f)
        if why == "backup folder" and store is not None \
                and not any("backup" in part.lower() for part in f.relative_to(store).parts[:-1]):
            continue
        if why:
            return why
    return ""


# --------------------------------------------------------------------------- planning

def _live_listing(directory, collect_rows, control):
    children, files = [], {}
    try:
        with os.scandir(directory) as listing:
            for entry in listing:
                planning_checkpoint()
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    if control is not None:
                        raise
                    is_dir = False
                if is_dir:
                    children.append(entry.name)
                else:
                    files[entry.name] = entry
    except OSError:
        if control is not None:
            raise
        return None  # An unreadable reference directory supplies no hints.
    # The daily cache batches files by name. Give direct scans the same order, and keep
    # traversal stable so fresh and resumed plans pick the same first matching reference.
    children.sort()
    rows = (collect_rows(files, sorted(files), strict=False) if control is None else
            list(control.directory(directory, files, lambda batch: collect_rows(files, batch, strict=True))))
    return children, rows


def _live_listing_valid(listing):
    def name_is_valid(name):
        if not isinstance(name, str) or name in ("", ".", "..") or chr(0) in name:
            return False
        return (os.path.basename(name) == name
                and (os.name != "nt" or (":" not in name and name == name.rstrip(" ."))))

    if not isinstance(listing, (list, tuple)) or len(listing) != 2:
        return False
    children, rows = listing
    return (isinstance(children, list) and isinstance(rows, list)
            and all(name_is_valid(name) for name in children)
            and all(isinstance(row, (list, tuple)) and len(row) == 2 and type(row[0]) is int
                    and row[0] >= 0 and name_is_valid(row[1]) for row in rows))


def _live_directory_entries(root, collect_rows, control):
    """Traverse live roots, reusing identity-checked completed listings for daily plans."""
    pending = [root]
    while pending:
        planning_rest()
        directory = pending.pop()
        if directory != root and os.path.islink(directory):
            continue  # As with os.walk, skip symlinked subdirectories.
        if control is None:
            listing = _live_listing(directory, collect_rows, None)
        else:
            try:
                listing = control.live_listing(directory, lambda: _live_listing(directory, collect_rows, control),
                                               _live_listing_valid)
            except OSError:
                # Use the available hints now, but let another run retry an incomplete listing.
                listing = control.unit(lambda: _live_listing(directory, collect_rows, None))
        if listing is not None:
            children, rows = listing
            pending.extend(directory / name for name in reversed(children))
            yield directory, rows


def _state_reference(name, state_extensions):
    return os.path.splitext(name)[1].lower() in state_extensions


def live_index(cfg):
    """{size: [paths]} of every CONTENT file under the live roots at or above min_bytes -- stat only, hashed lazily.

    A state file (a database, a config, a log) is never a reference copy: it equals its snapshot only until its
    owner next writes, and from then on the snapshot is the only record of that state. MEASURED 2026-10-18: 15
    snapshots of the live SkyrimNet memory database were byte-identical to it at plan time."""
    idx = {}
    state = {e.lower() for e in cfg["state_exts"]}
    control = daily_planning.get()

    def files(entries, names, *, strict):
        rows = []
        for name in names:
            planning_rest()
            if _state_reference(name, state):
                continue
            try:
                size = entries[name].stat().st_size
            except OSError:
                if strict:
                    raise
                continue
            if size >= cfg["min_bytes"]:
                rows.append((size, name))
        return rows

    for r in cfg["live_roots"]:
        planning_rest()
        root = _abs(cfg, r)
        if not root.is_dir():
            continue
        for directory, rows in _live_directory_entries(root, files, control):
            for size, name in rows:
                planning_rest()
                if size >= cfg["min_bytes"] and not _state_reference(name, state):
                    idx.setdefault(size, []).append(str(directory / name))
    return idx


_CMAKE_DIRS = {}
BUILD_PRODUCTS = {".lib", ".dll", ".exe", ".pdb", ".exp", ".a", ".so", ".pex", ".esp", ".esm", ".esl"}


def _cmake_tree(folder: Path) -> bool:
    k = _key(folder)
    if k not in _CMAKE_DIRS:
        _CMAKE_DIRS[k] = (folder / "CMakeCache.txt").is_file()
    return _CMAKE_DIRS[k]


def is_build(path: Path, cfg) -> bool:
    """A build intermediate (build_exts) inside a build tree: a folder named in build_dir_names, or -- whatever its
    name -- one holding a CMakeCache.txt (2026-10-28: `build-vr`, `build-ae`, `sdk14-build` held 3.7 GiB unseen).
    Build PRODUCTS are never intermediates, whatever build_exts says: another build links a .lib, a test loads a
    .dll (2026-10-28: a recycled CommonLibSSE.lib broke a live build)."""
    if path.suffix.lower() in BUILD_PRODUCTS:
        return False
    if path.suffix.lower() not in {e.lower() for e in cfg["build_exts"]}:
        return False
    names = {n.lower() for n in cfg["build_dir_names"]}
    if any(x.lower() in names for x in path.parts[:-1]):
        return True
    return any(_cmake_tree(p) for p in path.parents)


def plain_path(path: Path) -> bool:
    """New retention classes never follow a symlink, junction or reparse point, including ancestors."""
    return all(not stat.S_ISLNK(s.st_mode) and not getattr(s, "st_file_attributes", 0) & 0x400
               for s in (os.lstat(p) for p in (path, *path.parents)))


def walk_error(error):
    raise error


def derived_source(path: Path, task: Path | None = None):
    if path.suffix.lower() != ".xml" or not (path.name.lower() == "events.xml"
                                                   or path.parent.name.lower() == "xml-decoder"):
        return None
    if not plain_path(path):
        return None
    boundary = Path(task) if task is not None else path.parent
    for folder in (path.parent, path.parent.parent):
        if folder != boundary and boundary not in folder.parents:
            continue
        for source in sorted(folder.iterdir()):
            if source.suffix.lower() == ".etl" and source.is_file() and plain_path(source):
                return source
    return None


VERSIONED_STAGE = re.compile(r"^(.+)-(\d+(?:\.\d+){1,3})$")


def stage_version(name):
    match = VERSIONED_STAGE.fullmatch(name)
    if match is None:
        return None
    numbers = tuple(int(n) for n in match[2].split("."))
    return match[1].casefold(), numbers + (0,) * (4 - len(numbers))


def manifest_references(cfg):
    """Read rollback manifests, never assume an unreadable/unknown format contains no references.

    The installed mod-install writer uses *.files.txt (including operation manifests in backups/).
    JSON manifests use {"rollback_sources": [absolute paths]}.
    Relative paths and unrecognized text refuse staging cleanup until the manifest can be interpreted.
    """
    roots = [TOOLKIT_ROOT / "manual-installs", TOOLKIT_ROOT / ".claude/backups/manual-installs"]
    if os.environ.get("SKYRIM_MANUAL_INSTALLS"):
        roots.append(Path(os.environ["SKYRIM_MANUAL_INSTALLS"]))
    refs = set()

    def remember(value):
        if not Path(value).is_absolute():
            raise ValueError("relative manifest path")
        refs.add(_key(_real(value)))

    for root in roots:
        if not root.exists():
            continue
        if not root.is_dir() or not plain_path(root):
            raise ValueError("manual-installs is not a plain directory")
        for dp, dirs, files in os.walk(root, onerror=walk_error):
            if not plain_path(Path(dp)) or not all(plain_path(Path(dp) / name) for name in dirs):
                raise ValueError("manifest directory is a link")
            for name in files:
                planning_rest()
                path = Path(dp) / name
                if not plain_path(path):
                    raise ValueError("manifest is a link")
                # Backup payloads are not manifests. Only manifest files are parsed.
                if not (name.endswith(".files.txt") or path.suffix.lower() == ".json"):
                    if "backups" in Path(dp).relative_to(root).parts:
                        continue
                    raise ValueError("unknown manual-install manifest format: " + name)
                # A whole mod folder kept by `mod-install --update` is payload, whatever its files are called: a mod's
                # own manifest.json, or a config in another encoding, turned staging cleanup off for good.
                if "mod-folder" in Path(dp).relative_to(root).parts:
                    continue
                in_backups = root == TOOLKIT_ROOT / ".claude/backups/manual-installs" or "backups" in Path(dp).relative_to(root).parts
                try:
                    text = path.read_text(encoding="utf-8-sig")
                except UnicodeDecodeError:
                    if in_backups and path.suffix.lower() == ".json":
                        continue
                    raise ValueError("unreadable manual-install manifest: " + name) from None
                if path.suffix.lower() == ".json":
                    # Backup configs are payloads unless their name or top-level shape claims a manifest.
                    named_manifest = name.lower() in ("manifest.json", "rollback.json") or name.lower().endswith(".manifest.json")
                    try:
                        document = json.loads(text)
                    except ValueError:
                        if in_backups and not named_manifest and not re.search(r'"rollback_sources"\s*:', text):
                            continue
                        raise
                    if in_backups and not named_manifest and not (isinstance(document, dict) and "rollback_sources" in document):
                        continue
                    if not isinstance(document, dict) or set(document) != {"rollback_sources"} \
                            or not isinstance(document["rollback_sources"], list):
                        raise ValueError("unknown JSON manifest structure")
                    for value in document["rollback_sources"]:
                        if not isinstance(value, str):
                            raise ValueError("invalid rollback source")
                        remember(value)
                    continue
                if not text.strip():
                    raise ValueError("empty manifest")
                for line in text.splitlines():
                    if not line.strip():
                        continue
                    if line.startswith("# overwritten originals backed up under: "):
                        remember(line.split(": ", 1)[1])
                    elif line.startswith("# UPDATE: the previous mod folder "):
                        remember(line.split(" is kept whole at ", 1)[1])
                    elif line.startswith(("# installed into: ", "# format: ", "# STATUS: ")) \
                            or re.match(r"^# .* -- installed .* from .* \[group .*\]$", line) \
                            or re.match(r"^# UPDATE: \d+ file\(s\) were in the previous mod folder$", line):
                        continue
                    elif re.match(r"^[0-9a-fA-F]{64}  .+", line):
                        remember(line[66:])
                    elif re.fullmatch(r"# KEPT: [0-9a-fA-F]{64}  .+", line):
                        remember(line.split("  ", 1)[1])
                    elif line.startswith("PLANNED  "):
                        remember(line[9:])
                    else:
                        raise ValueError("unknown manual-install manifest row")
    return refs


def staging_activity(path):
    """Extraction/creation is activity even when an archive restores an old modification time."""
    info = path.stat()
    return max(info.st_mtime, info.st_ctime)


def staging_root_refusal(root, cfg):
    real = _real(root)
    if real.parent == real:
        return "unsafe staging root: drive or filesystem root"
    if real == _real(Path.home()):
        return "unsafe staging root: home folder"
    bases = [_real(cfg["root"]), _real(TOOLKIT_ROOT)]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        bases.append(_real(os.environ["CLAUDE_PROJECT_DIR"]))
    if any(real == base or _strictly_inside(base, real) for base in bases):
        return "unsafe staging root: toolkit/install root or ancestor"
    if real.name.casefold() == "mods":
        return "unsafe staging root: mod-manager mods folder"
    return ""


def superseded_reason(path, root, cfg, guard, now):
    """An empty result proves every staging eligibility clause again at apply time."""
    if path.parent != root or root not in [_abs(cfg, r) for r in cfg["staging_roots"]]:
        return "not a direct child of a configured staging root"
    unsafe = staging_root_refusal(root, cfg)  # also recheck an existing plan
    if unsafe:
        return unsafe
    version = stage_version(path.name)
    if version is None:
        return "folder has no supported numeric version"
    if not plain_path(path):
        return "staging path is a link"
    latest = staging_activity(path)
    for dp, dirs, files in os.walk(path, onerror=walk_error):
        if any(name.casefold() == ".git" for name in dirs + files):
            return "staging tree contains a Git checkout"
        for name in dirs + files:
            entry = Path(dp) / name
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
                return "staging tree contains a link"
            latest = max(latest, staging_activity(entry))
    why = guard.why_protected(path) or protected_inside(guard, path)
    if why:
        return "protected ({})".format(why)
    if latest > now - max(cfg["superseded_after_days"] * 86400, cfg["active_hours"] * 3600):
        return "staging folder is recent or active"
    listed = set()
    marker = root / "_superseded"
    if marker.exists():
        if not marker.is_file() or not plain_path(marker):
            return "unreadable _superseded list"
        listed = {line.strip() for line in marker.read_text(encoding="utf-8-sig").splitlines()
                  if line.strip() and not line.lstrip().startswith("#")}
        if any(stage_version(name) is None or "/" in name or "\\" in name for name in listed):
            return "invalid _superseded list"
    higher = any(other.is_dir() and plain_path(other) and (v := stage_version(other.name)) is not None
                 and v[0] == version[0] and v[1] > version[1] for other in root.iterdir())
    if path.name not in listed and not higher:
        return "no higher version or explicit supersession"
    refs = manifest_references(cfg)
    real = _real(path)
    if any(_key(real) == ref or _strictly_inside(Path(ref), real) or _strictly_inside(real, Path(ref)) for ref in refs):
        return "manual-install rollback source"
    return ""


def plan(cfg, guard: Guard | None = None, now: float | None = None, only=None) -> dict:
    """Every action, with the hash it was planned on. `only` (a set of CLASSES) skips the scans no requested class
    needs -- the launch watcher plans gzip/launch without hashing every agent-output file -- and counts a planned
    action of an unrequested class as kept, so the rows still sum to what was scanned."""
    cfg = dict(cfg, archive_root=str(_abs(cfg,cfg['archive_root'] or '.claude/archive')))
    now = time.time() if now is None else now
    planning_phase("protection and evidence")
    guard = guard or Guard(cfg)
    actions, rows = [], {}
    unreadable_paths = []
    wants = (lambda *classes: True) if not only else (lambda *classes: bool(set(classes) & set(only)))

    def count(row, n):
        planning_rest()
        rows[row] = rows.get(row, 0) + n

    def act(action, row):
        if action['class'] in {'launch', 'scratch'}:
            p = Path(action['path'])
            if newest_activity(p) > now - cfg['active_hours'] * 3600:
                count('kept: folder active', action['bytes'])
                return
            why = folder_protection(p, guard)
            if why:
                count('kept: protected ('+why+')', action['bytes'])
                return
        if action['class'] in {'build', 'launch', 'scratch', 'expire'}:
            why = certainty.obsolete_reason(action['path'], cfg, action.get('hash'))
            if why:
                count('kept: '+why, action['bytes'])
                return
        if only and action["class"] not in only:
            count("kept: class not requested (--only)", action["bytes"])
        else:
            actions.append(action)
            count(row, action["bytes"])

    # ---- agent output: recreatable, build, link
    planning_phase("task inventory")
    held = []
    all_tasks = task_folders(cfg, held) if wants("derived", "recreatable", "build", "link", "archive") else []
    # ---- archive first: a folder going to the NAS whole is not also picked over file by file
    archived = set()
    plan_pins, agent_total = [], None
    archive_inventory = {}
    if cfg["archive_enabled"] and wants("archive"):
        planning_phase("archive candidates")
        # A staging folder is never archived whole: the superseded rules decide it, and a rollback source stays.
        staged = [_real(_abs(cfg, r)) for r in cfg["staging_roots"]]
        archivable = [(t, s) for t, s in all_tasks
                      if not any(_real(t) == r or _strictly_inside(_real(t), r) for r in staged)]
        arch, arch_rows, plan_pins, agent_total = archive_selection(cfg, guard, archivable, now,
                                                                 held=held, inventory=archive_inventory)
        for k, v in arch_rows.items():
            count(k, v)
        for a in arch:
            act(a, "plan: done folder -> zip to the archive, compare, then " + (
                "delete the original" if cfg["after_archive"] == "delete" else "original to the Recycle Bin"))
            archived.add(_key(a["path"]))
    held_keys = [_key(item["path"]) for item in held]
    all_tasks = [(t, s) for t, s in all_tasks
                 if not any(_key(t) == k or _key(t).startswith(k + os.sep) for k in held_keys)]
    tasks = ([(t, s) for t, s in all_tasks if _key(t) not in archived]
             if wants("derived", "recreatable", "build", "link") else [])
    planning_phase("live reference inventory")
    live = live_index(cfg) if tasks else {}
    live_hash = {}
    reference_state = {ext.lower() for ext in cfg["state_exts"]}
    by_size = {}

    def queue_duplicate(f, task, size, digest=None):
        # A chmod changes every name of an inode. A file that already has another name may share it with a live
        # Data/ file a mod manager deployed by hard link (Vortex, MO2): whose file that is, nothing here can tell.
        if f.stat().st_nlink != 1:
            count("kept: already hard-linked elsewhere (ownership unknown)", size)
        else:
            by_size.setdefault(size, []).append((f, task, digest))

    planning_phase("file candidates and content proofs")
    tokens = live_state_tokens(cfg) if tasks else set()
    for task, state in tasks:
        planning_rest()
        named = named_in_live_state(task, tokens)
        if state == "active" and not cfg["staging_roots"] and FOLDER_FACTS and daily_planning.get() is not None:
            # Nothing in it is a candidate, and the walk that found it active also added up its size.
            count("kept: task folder active (written within active_hours)", _daily_task_facts(task)["bytes"])
            continue
        task_marked = marked(task)
        for f in walk_files(task):
            if wants("superseded") and any(not staging_root_refusal(_abs(cfg, r), cfg) and
                                           _strictly_inside(_real(f), _real(_abs(cfg, r)))
                                           for r in cfg["staging_roots"]):
                continue                    # staging scan accounts for these bytes exactly once
            try:
                st = f.stat()
                size = st.st_size
            except OSError as exc:
                raise OSError("candidate could not be inspected: {}".format(f)) from exc
            if state == "loose":
                count("kept: loose file in a root (shared live state)", size)
                continue
            # Nothing inside an active task is a candidate, build output included. 2026-10-28: a rule that took build
            # output from a subfolder idle 12 h recycled a CommonLibSSE.lib another build was still linking -- a read
            # leaves no mtime, so "not written lately" never meant "done". Done = the whole task idle, or closed.
            if state == "active":
                count("kept: task folder active (written within active_hours)", size)
                continue
            if named:                           # kept whole: the live file a copy equals today can change tomorrow
                count("kept: task folder named in the Live state block", size)
                continue
            why = guard.why_protected(f)
            if why:
                count("kept: protected ({})".format(why), size)
                continue
            if task_marked or under_pin(f, task):
                count("kept: pinned (.housekeep-keep)", size)
                continue
            if st.st_nlink != 1:
                count("kept: already hard-linked elsewhere (ownership unknown)", size)
                continue
            try:
                source = derived_source(f, task)
            except OSError as error:
                count("kept: trace provenance unavailable ({})".format(type(error).__name__), size)
                unreadable_paths.append(str(f))
                continue
            if source is not None:
                act({"class": "derived", "path": str(f), "bytes": size, "hash": blake(f),
                     "task": str(task), "source": str(source)}, "plan: decoded trace -> Recycle Bin")
                continue
            if is_build(f, cfg):
                act({"class": "build", "path": str(f), "bytes": size, "hash": blake(f),
                                "task": str(task)}, "plan: build output -> Recycle Bin")
                continue
            if size >= cfg["min_bytes"] and size in live:
                h = blake(f)
                match = None
                for lp in live[size]:
                    planning_rest()
                    if lp not in live_hash:
                        try:
                            resolved = Path(lp).resolve(strict=True)
                            live_hash[lp] = None if _state_reference(resolved, reference_state) else blake(resolved)
                        except OSError:
                            live_hash[lp] = None  # an unavailable reference supplies no content proof
                    if live_hash[lp] == h:
                        match = lp
                        break
                if match:
                    act({"class": "recreatable", "path": str(f), "bytes": size, "hash": h,
                                    "live": match, "task": str(task)}, "plan: copy of a live file -> Recycle Bin")
                    continue
                queue_duplicate(f, task, size, h)
                continue
            if size >= cfg["min_bytes"]:
                queue_duplicate(f, task, size)
                continue
            count("kept: below min_bytes / not duplicated", size)

    for size, group in sorted(by_size.items()):
        if len(group) < 2:
            count("kept: below min_bytes / not duplicated", size * len(group))
            continue
        hashed = {}
        for f, task, h in group:
            hashed.setdefault(h or blake(f), []).append((f, task))
        for h, files in hashed.items():
            files.sort(key=lambda x: str(x[0]).lower())
            canon, canon_task = files[0]
            count("kept: canonical copy of a duplicate set" if len(files) > 1
                  else "kept: below min_bytes / not duplicated", size)
            for f, task in files[1:]:
                try:
                    same = os.stat(f).st_ino == os.stat(canon).st_ino and os.stat(f).st_ino != 0
                except OSError:
                    same = False
                if same:
                    count("kept: already hard-linked", size)
                    continue
                act({"class": "link", "path": str(f), "bytes": size, "hash": h,
                     "canonical": str(canon), "canonical_task": str(canon_task), "task": str(task)},
                    "plan: duplicate -> hard link (bytes freed)")

    # ---- launch logs
    planning_phase("launch logs, snapshots, archives and staging")
    for r in (cfg["launch_logs"] if wants("gzip", "launch") else []):
        root = _abs(cfg, r)
        if not root.is_dir():
            continue
        for e in sorted(os.scandir(root), key=lambda e: e.name):
            p = Path(e.path)
            size = sum(f.stat().st_size for f in walk_files(p)) if e.is_dir() else e.stat().st_size
            m = LAUNCH_RE.match(e.name) if e.is_dir() else None
            if not m:
                count("kept: launch log, labelled or not a launch folder (Forever)", size)
                continue
            if marked(p):
                count("kept: pinned (.housekeep-keep)", size)
                continue
            age = (now - time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))) / 86400
            why = protected_inside(guard, p) if age >= cfg["recycle_after_days"] else ""
            if why:
                count("kept: protected ({})".format(why), size)
            elif age >= cfg["recycle_after_days"]:
                act({"class": "launch", "path": str(p), "bytes": size, "fingerprint": fingerprint(p)},
                    "plan: launch folder past recycle_after_days -> Recycle Bin")
            elif age >= cfg["gzip_after_days"]:
                for f in walk_files(p):
                    s = f.stat().st_size
                    if f.suffix.lower() == ".gz" or s < 65536:
                        count("kept: launch log, recent or already compressed", s)
                        continue
                    if not has_recycle_bin():    # the original stays, so the next plan would meet its own .gz and fail
                        count("kept: launch log (no Recycle Bin on this platform)", s)
                        continue
                    act({"class": "gzip", "path": str(f), "bytes": s, "hash": blake(f)},
                        "plan: launch log -> gzip (original to Recycle Bin)")
            else:
                count("kept: launch log, recent or already compressed", size)

    # ---- legacy snapshot stamps: recycle a stamp whose content repeats the last one kept
    for r in (cfg["legacy_snapshots"] if wants("snapshot") else []):
        root = _abs(cfg, r)
        if not root.is_dir():
            continue
        stamps = sorted((e for e in os.scandir(root) if e.is_dir() and STAMP_RE.match(e.name)),
                        key=lambda e: e.name)
        prev = None
        prev_path = None
        for i, e in enumerate(stamps):
            p = Path(e.path)
            files = sorted(walk_files(p))
            why = next((certainty.rolling_protection(f, guard) for f in [p, *files] if certainty.rolling_protection(f, guard)), '')
            if why:
                count("kept: protected ({})".format(why), sum(f.stat().st_size for f in files))
                continue
            sig = certainty.snapshot_signature(p, blake)
            size = sum(s for _, s, _ in sig)
            why = protected_inside(guard, p, "snapshot") if sig == prev and i != len(stamps) - 1 else ""
            if why:
                count("kept: protected ({})".format(why), size)
            elif sig == prev and i != len(stamps) - 1:
                act({"class": "snapshot", "path": str(p), "bytes": size, "fingerprint": fingerprint(p),
                     "duplicate_of": str(prev_path), "duplicate_signature": certainty.digest(sig)},
                    "plan: snapshot repeating the previous one -> Recycle Bin")
            else:
                count("kept: snapshot with distinct content (or the newest)", size)
                prev = sig
                prev_path = p

    # ---- ordinary archives are reviewed independently of age-based retention settings
    archive_review = planning_unit(lambda: review_archives(cfg, guard)) if wants('expire') else {}
    for row in archive_review.get('rows', []):
        if row['state']=='review retirement' and archive_review['state']=='complete':
            act({'class':'expire','path':row['path'],'bytes':row['bytes'],'mtime':row['mtime'],
                 'hash':row['content_hash']}, 'plan: archive has exact obsolete decision -> Recycle Bin')
        else:
            count('kept: archive '+row['reason'], row['bytes'])

    # ---- named scratch folders
    for s in (cfg["scratch"] if wants("scratch") else []):
        p = _abs(cfg, s)                  # relative to the toolkit folder, as the example config says
        if p.is_dir():
            fp = fingerprint(p)
            why = protected_inside(guard, p)
            if why:
                count("kept: protected ({})".format(why), fp[1])
                continue
            act({"class": "scratch", "path": str(p), "bytes": fp[1], "fingerprint": fp},
                "plan: named scratch folder -> Recycle Bin")

    # ---- direct versioned staging folders; uncertainty keeps the whole folder
    for r in (cfg["staging_roots"] if wants("superseded") else []):
        root = _abs(cfg, r)
        if staging_root_refusal(root, cfg):  # refuse staging before any root scan, without disabling other classes
            continue
        if not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            try:
                if path.name == "_superseded":
                    count("kept: staging supersession list", path.stat().st_size if path.is_file() else dir_size(path))
                    continue
                size = dir_size(path) if path.is_dir() else path.stat().st_size
            except OSError as error:
                count("kept: staging size unavailable (unknown bytes: {})".format(type(error).__name__), 0)
                unreadable_paths.append(str(path))
                continue
            try:
                why = superseded_reason(path, root, cfg, guard, now) if path.is_dir() else "not a staging folder"
            except (OSError, ValueError, IndexError) as error:
                why = "staging protection unavailable ({}: {})".format(type(error).__name__, error)
            if why:
                count("kept: " + why, size)
            else:
                act({"class": "superseded", "path": str(path), "bytes": size, "fingerprint": fingerprint(path),
                     "staging_root": str(root)}, "plan: superseded staging -> Recycle Bin")

    return {"created": now, "root": str(cfg["root"]), "actions": actions, "rows": rows,
            "unreadable_paths": unreadable_paths,
            "large_pins": [[str(p), b] for p, b in plan_pins], "agent_total": agent_total,
            "coverage": {"state": "accounted_with_holds" if held or archive_review.get("state")=="partial" else "complete",
                         "classes_requested": sorted(only or CLASSES),
                         "agent_output_requested": wants("derived", "recreatable", "build", "link", "archive"),
                         "agent_output_roots": [str(_abs(cfg, r)) for r in cfg["agent_output"]],
                         "targets_inspected": len(all_tasks), "targets_held": len(held),
                         "archive_inventory": archive_inventory,
                         "archive_review": archive_review,
                         "held": held, "unmeasured_held_bytes": bool(held or archive_review.get("state")=="partial")}}


def print_coverage(doc):
    coverage = doc.get("coverage")
    if coverage is None:
        return  # Legacy receipts do not establish an inventory denominator.
    if not coverage["agent_output_requested"]:
        print("Agent-output inspection was not requested (--only); this is a class-limited plan.")
    print("target inventory: {} inspected, {} held; {}".format(
        coverage["targets_inspected"], coverage["targets_held"], coverage["state"]))
    archive = coverage.get("archive_inventory")
    if archive:
        print("archive inventory: {} candidates inspected, {} candidates held, {} roots held".format(
            archive["candidates_inspected"], archive["candidates_held"], archive["roots_held"]))
    review = coverage.get("archive_review", {})
    if review:
        print("ordinary archive review: {}; {} ZIP(s) inspected; {} held branch(es); {}".format(
            review["state"],len(review["rows"]),len(review["held"]),review["root"]))
        for item in review["held"]:
            print("  HELD ARCHIVES {} ({})".format(item["path"],item["reason"]))
    if coverage["held"]:
        print("Byte totals exclude held targets; their sizes are unknown and they have no cleanup actions.")
        for item in coverage["held"]:
            print("  HELD {} ({})".format(item["path"], item["reason"]))


def accounting(rows: dict, actions) -> str:
    """The plan rows against the actions behind them, two totals built separately: `rows sum` used to compare a total with
    itself and could not fail."""
    planned = sum(v for k, v in rows.items() if k.startswith("plan"))
    return "OK" if planned == sum(a["bytes"] for a in actions) else "ACCOUNTING MISMATCH"


def print_rows(rows: dict, title: str, actions=None):
    total = sum(rows.values())
    print("{}: {:.2f} GiB logical file bytes scanned (hard links included)".format(title, total / GIB))
    for k in sorted(rows, key=lambda k: (not k.startswith("plan"), k)):
        print("  {:>9.2f} GiB  {}".format(rows[k] / GIB, k))
    kept = sum(v for k, v in rows.items() if not k.startswith("plan"))
    print("  {:>9.2f} GiB  (left alone, all 'kept' rows)".format(kept / GIB))
    planned = total - kept
    print("  {:>9.2f} GiB  (planned){}".format(planned / GIB, "" if actions is None else
                                               "   rows match the actions: " + accounting(rows, actions)))


# --------------------------------------------------------------------------- applying

def has_recycle_bin() -> bool:
    return os.name == "nt"


def sweep_switched_off() -> bool:
    """SKYGUARD_HOUSEKEEP_SWEEP=off: the USER's switch. It stops the session-start sweep and nothing else: `housekeep
    recycle`, `apply` and kb-guard's rotation still use the Recycle Bin (review2 B-tools L2 / C-docs L7)."""
    return os.environ.get("SKYGUARD_HOUSEKEEP_SWEEP", "").strip().lower() == "off"


def under_test_harness() -> bool:
    """A test run: pytest, or the toolkit's contained launcher without pytest (tests/run_harness_tests.py sets
    HARNESS_FIXTURE_ROOT) -- unless HOUSEKEEP_REAL_BIN_IN_TESTS, the one opt-in, lets a deliberate integration test
    through. tools/skyguard/run.py's session-sweep launch guard uses the same markers and the same opt-in. A test
    that needs a bin injects a fake recycler; the real one would show the user Windows dialogs (2026-10-20)."""
    if os.environ.get("HOUSEKEEP_REAL_BIN_IN_TESTS"):
        return False
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or bool(os.environ.get("HARNESS_FIXTURE_ROOT"))


# How long past the run deadline the payload of an already-zipped folder may still be recycled.
ARCHIVE_PAYLOAD_GRACE_S = 15 * 60


def delete_archived(folder, record, file_hash) -> dict:
    """Delete what the archive RECORD of FOLDER holds and nothing else -> {path: None or why it stayed}, per victim. Each file
    is compared with its archived hash right before it goes, and a folder goes only once it is empty: a file written since
    the comparison of the whole stays, and so does its folder."""
    folder, done = Path(folder), {}
    for victim in map(Path, record["victims"]):
        name = victim.relative_to(folder).as_posix()
        try:
            for member in sorted(record["source_hashes"]):
                if member != name and not member.startswith(name + "/"):
                    continue
                path = folder / member
                if file_hash(path) != record["source_hashes"][member]:
                    raise OSError("changed since it was archived: {}".format(path))
                try:
                    os.unlink(path)
                except PermissionError:
                    if os.name != "nt":                 # there it is the folder that refuses, not the file
                        raise
                    os.chmod(path, stat.S_IWRITE)       # a read-only file is no reason to keep half a folder
                    os.unlink(path)
            for member in sorted(record["directories"], key=len, reverse=True):
                if member.startswith(name + "/"):
                    os.rmdir(folder / member)
            done[str(victim)] = None
        except OSError as exc:
            done[str(victim)] = "{}: {}".format(type(exc).__name__, exc)
    return done


def _recycle_batch(recycler, batch, deadline=None) -> dict:
    """A shell call that outlives its timeout is every item's failure to report, never a traceback."""
    if deadline is not None and time.monotonic() >= deadline:
        return dict.fromkeys(batch, "left in place: not attempted because the recycle deadline passed")
    try:
        if recycler is recycle and deadline is not None:
            return recycle(batch, deadline=deadline)
        return recycler(batch)
    except subprocess.TimeoutExpired as exc:
        return {str(p): "unconfirmed: the Recycle Bin call timed out ({} s); check the Recycle Bin".format(exc.timeout)
                for p in batch}


def recycle(paths, *, deadline=None) -> dict:
    """Send eligible paths directly to Windows recycling and verify each destination."""
    paths = [str(p) for p in paths]
    if not paths:
        return {}
    # No test may reach the real bin; the guard sits at the one call that touches the shell, so a test that forgets
    # its fake fails loudly instead of prompting the user.
    if under_test_harness():
        raise RuntimeError("housekeep.recycle refused under the test harness (pytest or HARNESS_FIXTURE_ROOT): "
                           "inject a fake recycler (no real Recycle Bin)")
    if not has_recycle_bin():
        # No Recycle Bin implementation here (Windows only). Never a delete instead: every item stays, and says so.
        return {p: "no Recycle Bin on this platform: left in place" for p in paths}
    refused = {p: reason for p in paths if (reason := bin_refusal(p))}
    refused.update(bin_room_refusals([p for p in paths if p not in refused]))
    eligible = [p for p in paths if p not in refused]
    if eligible:
        from modding_harness.windows_recycle import recycle as recycle_items

        options = {} if deadline is None else {"deadline": deadline}
        for p, why in recycle_items(eligible, **options).items():
            # The shared helpers test each result for truth: an empty or odd failure must never read as success.
            refused[p] = why if why is None or (isinstance(why, str) and why) else \
                "the recycler reported a failure without a message ({!r})".format(why)
    return refused


REPARSE_POINT = 0x400                 # FILE_ATTRIBUTE_REPARSE_POINT (a junction is one)
ROLLING_STORES = (Path(".claude") / "retired", Path(".claude") / "backups" / "kb",
                  Path(".claude") / "backups" / ROLLING_SNAPSHOT_STORE)


def _real(p) -> Path:
    return Path(os.path.realpath(os.path.abspath(str(p))))


def _strictly_inside(child: Path, parent: Path) -> bool:
    return os.path.normcase(str(parent)) != os.path.normcase(str(child)) and \
        os.path.normcase(str(parent)) in {os.path.normcase(str(a)) for a in child.parents}


def _temp_root() -> Path:
    return _real(tempfile.gettempdir())


def recycle_refusal(cfg, path) -> str:
    """Why the `recycle` command will not send this path to the Recycle Bin, or "" when it may."""
    p = Path(os.path.abspath(str(path)))
    try:
        st = os.lstat(p)
    except OSError:
        return "does not exist"
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & REPARSE_POINT:
        return "a link or reparse point"
    real = _real(p)
    if real.parent == real:
        return "a drive or filesystem root"
    if os.path.normcase(str(real)) == os.path.normcase(str(_real(Path.home()))):
        return "the home folder"
    bases = [_real(cfg["root"]), _real(TOOLKIT_ROOT)]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        bases.append(_real(os.environ["CLAUDE_PROJECT_DIR"]))
    for b in bases:
        if os.path.normcase(str(b)) == os.path.normcase(str(real)) or _strictly_inside(b, real):
            return "the toolkit or install root, or a folder above it"
    if any(part.lower() == "saves" for part in real.parts):
        return "a Saves folder or inside one"
    try:
        files = tuple(walk_files(real, strict=True))
    except OSError:
        return "unreadable tree or file metadata (inspection incomplete)"
    for f in files:
        if f.suffix.casefold() == ".etl":
            return "a source measurement (ETL) or a folder holding one"
        if str(f).lower().endswith(SAVE_EXTS):
            return "a save or a folder holding one ({})".format(f.name)
    allowed = [(b / s, False) for b in bases for s in ROLLING_STORES]
    allowed += [(_real(_abs(cfg, r)), False) for k in ("agent_output", "launch_logs", "legacy_snapshots")
                for r in cfg[k]]
    allowed += [(_real(_abs(cfg, r)), True) for r in cfg["scratch"]]
    allowed.append((_temp_root(), False))
    home = None
    for root, itself_ok in allowed:
        if _strictly_inside(real, root) or (itself_ok and os.path.normcase(str(real)) == os.path.normcase(str(root))):
            home = root
            break
    if home is None:
        return "outside the folders housekeep may recycle from (docs/RETENTION.md)"
    rel = [x.lower() for x in real.relative_to(home).parts] if real != home else []
    if any("backup" in x for x in rel):
        return "inside a backup folder (Forever)"
    if any(x.startswith("known-good") for x in rel):
        return "a known-good baseline (Forever)"
    for f in files:
        low = f.name.lower()
        if low == "audit_log.txt" or any(x.lower().startswith("known-good") for x in f.relative_to(real).parts) \
                or any("backup" in x.lower() for x in f.relative_to(real).parts[:-1]):
            return "holds a Forever file ({})".format(f.relative_to(real).as_posix())
    return ""




def bin_refusal(p) -> str:
    """Reject nonlocal destinations before asking the dedicated Windows recycler."""
    s = os.path.abspath(str(p))
    if s.startswith("\\\\") or _drive_type(s) == 4:
        return "left in place: network location (no Recycle Bin)"
    return ""


# A drive's Recycle Bin has a maximum size. When an item would take it past that size, Windows permanently deletes
# the Bin's OLDEST items to make room, without asking. Those may be files the user deleted by hand and meant to keep
# there for a while, so a recycle that would push them out does not happen: the batch stays where it is and the user
# gets the numbers (user ruling 2026-12-21). Anything that cannot be read also leaves the batch in place.
BIN_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
# (drive root, why) for each drive whose batch was held this process. A Bin that is never emptied sits at its maximum,
# so every cleanup is held; the daily summary names each held drive, or the user sees only "N refused/failed".
BIN_HELD = []
# Windows stores a file in whole clusters; 4 KiB is the NTFS default. Counting each file rounded up to it keeps many
# small files from being undercounted against the Bin's maximum (the error then only holds more, never less).
CLUSTER = 4096


def bin_room_refusals(paths, *, volume_of=None, cap_of=None, policy_of=None, used_of=None, size_of=None) -> dict:
    """{path: why it was left in place} for every path whose drive's Bin would pass its maximum size."""
    volume_of = volume_of or _bin_volume
    cap_of = cap_of or bin_cap_bytes
    policy_of = policy_of or policy_cap_bytes
    used_of = used_of or bin_used_bytes
    size_of = size_of or tree_bytes
    refused, drives = {}, {}
    for p in paths:
        try:
            drives.setdefault(volume_of(p), []).append(p)
        except (OSError, ValueError) as exc:
            refused[p] = "left in place: could not tell which drive's Recycle Bin it would go to ({})".format(exc)
            BIN_HELD.append((os.path.splitdrive(os.path.abspath(str(p)))[0] or str(p),
                             "could not be identified ({})".format(exc)))
    for (guid, root), batch in drives.items():
        try:
            policy = policy_of(root)
            try:
                cap = cap_of(guid)
            except (OSError, ValueError):
                if policy is None:
                    raise
                cap = policy                 # a Group Policy size may leave the per-drive setting unwritten
            used = used_of(root)
            if policy is not None:
                cap = min(cap, policy)
        except (OSError, ValueError) as exc:
            why = ("left in place: could not check the room in the Recycle Bin on {} ({}), and a full Bin permanently "
                   "deletes its oldest items".format(root, exc))
            refused.update(dict.fromkeys(batch, why))
            BIN_HELD.append((root, "could not be checked ({})".format(exc)))
            continue
        sizes = {}
        for p in batch:                      # one unreadable item holds itself, never the rest of the batch
            try:
                sizes[p] = size_of(p)
            except (OSError, ValueError) as exc:
                refused[p] = "left in place: could not read its size ({})".format(exc)
        size = sum(sizes.values())
        if size > cap:
            BIN_HELD.append((root, "is too small for this cleanup ({:.1f} GiB against its {:.1f} GiB maximum): raise "
                                   "its maximum size (Recycle Bin > Properties)".format(size / GIB, cap / GIB)))
            why = ("left in place: these items ({:.1f} GiB) are more than the Recycle Bin on {} can hold (its maximum "
                   "is {:.1f} GiB), so Windows would permanently delete its oldest items and still not fit them. Raise "
                   "its maximum size (Recycle Bin > Properties), then run this again".format(size / GIB, root, cap / GIB))
            refused.update(dict.fromkeys(sizes, why))
        elif used + size > cap:
            BIN_HELD.append((root, "is full ({:.1f} of {:.1f} GiB): empty it to let cleanup run".format(
                used / GIB, cap / GIB)))
            why = ("left in place: the Recycle Bin on {} holds {:.1f} GiB of its {:.1f} GiB maximum, and these items "
                   "({:.1f} GiB) would take it past that, so Windows would permanently delete its oldest items to make "
                   "room. Empty the Recycle Bin or raise its maximum size (Recycle Bin > Properties), then run this "
                   "again".format(root, used / GIB, cap / GIB, size / GIB))
            refused.update(dict.fromkeys(sizes, why))
    return refused


def held_by_drive(entries) -> dict:
    """{drive: latest reason} from BIN_HELD entries: one line per held drive, however many batches it held."""
    return {root: why for root, why in entries}


def _bin_volume(path) -> tuple:
    """(volume GUID in braces, mount root) of the volume a path is on: the key of that volume's Bin settings. The
    mount root is the drive letter, or the folder a volume is mounted into; its Bin folder lives there."""
    if os.name != "nt":
        raise OSError("the Recycle Bin is a Windows feature")
    import ctypes
    kernel = ctypes.windll.kernel32
    mount = ctypes.create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(os.path.abspath(str(path)), mount, len(mount)):
        raise OSError("Windows could not find the volume that holds {}".format(path))
    root = mount.value if mount.value.endswith("\\") else mount.value + "\\"
    name = ctypes.create_unicode_buffer(64)
    if not kernel.GetVolumeNameForVolumeMountPointW(root, name, len(name)):
        raise OSError("Windows could not identify the volume of {}".format(root))
    start, end = name.value.find("{"), name.value.find("}")
    if start < 0 or end < start:
        raise OSError("unexpected volume name {!r}".format(name.value))
    return name.value[start:end + 1], root


def _registry_value(key, name):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as settings:
            return winreg.QueryValueEx(settings, name)[0]
    except FileNotFoundError:
        return None


def bin_cap_bytes(guid, *, read=None) -> int:
    """The maximum size, in bytes, the user set (or Windows chose) for the Bin on that volume."""
    value = (read or _registry_value)(BIN_SETTINGS + "\\" + guid, "MaxCapacity")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise OSError("the Recycle Bin's maximum size for volume {} is not recorded ({!r}); open Recycle Bin > "
                      "Properties and press OK to record it".format(guid, value))
    return value * 1024 * 1024


BIN_POLICY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"


def _policy_percent():
    """An administrator's RecycleBinSize policy (percent of each drive), machine policy first; None when not set."""
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, BIN_POLICY) as settings:
                return winreg.QueryValueEx(settings, "RecycleBinSize")[0]
        except FileNotFoundError:
            continue
    return None


def policy_cap_bytes(root, *, percent_of=None, total_of=None):
    """The Bin's maximum on that drive under a RecycleBinSize policy, or None when no policy sets one."""
    percent = (percent_of or _policy_percent)()
    if percent is None:
        return None
    if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
        raise OSError("the RecycleBinSize policy is not a percentage ({!r})".format(percent))
    total = (total_of or (lambda r: shutil.disk_usage(r).total))(root)
    return total * percent // 100


def _user_sid() -> str:
    """The current user's SID as text: the name of the user's own Bin folder on every drive."""
    import ctypes
    from ctypes import wintypes
    advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))                     # TokenUser
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        text = wintypes.LPWSTR()
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]                          # TOKEN_USER.User.Sid
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


def bin_used_bytes(root, *, sid=None) -> int:
    """Bytes in the current user's Bin on that drive, added up from its folder. Windows' own total
    (SHQueryRecycleBinW) reads every Bin record: measured 111 s for 22,634 items, against 0.23 s for this walk. The
    walk also counts the Bin's small per-item record files, so it errs high, toward leaving a batch in place."""
    folder = os.path.join(root, "$Recycle.Bin", sid or _user_sid())
    if not os.path.lexists(folder):
        return 0                                   # nothing has been recycled on this drive yet
    return tree_bytes(folder)


def tree_bytes(path) -> int:
    """Size of a file, or of every file under a folder, each counted in whole CLUSTERs; links are not followed. An
    unreadable entry raises."""
    top = os.lstat(path)
    if not stat.S_ISDIR(top.st_mode) or getattr(top, "st_file_attributes", 0) & REPARSE_POINT:
        return -(-top.st_size // CLUSTER) * CLUSTER
    total, stack = 0, [str(path)]
    while stack:
        with os.scandir(stack.pop()) as entries:
            for e in entries:
                info = e.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
                    stack.append(e.path)
                else:
                    total += -(-info.st_size // CLUSTER) * CLUSTER
    return total


def _drive_type(path: str) -> int:
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(path)[0] + "\\")
    except (OSError, AttributeError):
        return 0


def _set_readonly(path):
    os.chmod(path, stat.S_IMODE(os.stat(path).st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


class _Memo:
    """Per-apply caches: a live master is hashed once, not once per copy of it; a task folder is walked once."""

    def __init__(self):
        self.hashes, self.newest = {}, {}
        self.links = {}                   # canonical -> links THIS apply made to it (the only extra names it may have)

    def hash(self, path):
        st = os.stat(path)
        k = (_key(path), st.st_size, st.st_mtime_ns)
        if k not in self.hashes:
            self.hashes[k] = blake(path)
        return self.hashes[k]

    def task_newest(self, task):
        k = _key(task)
        if k not in self.newest:
            self.newest[k] = newest_activity(Path(task))
        return self.newest[k]


def check(action, cfg, guard: Guard, now: float, memo: _Memo | None = None) -> str:
    """'' when the action may run; otherwise why it is refused. Everything plan() decided is re-proved here."""
    memo = memo or _Memo()
    p = Path(action["path"])
    if not p.exists():
        return "gone since the plan"
    if action["class"] != "expire" and marked(p if p.is_dir() else p.parent):
        return "pinned since the plan (.housekeep-keep)"
    if action["class"] in ("derived", "recreatable", "build", "link", "gzip"):
        why = guard.why_protected(p)
        if why:
            return "protected ({})".format(why)
        if p.stat().st_size != action["bytes"] or blake(p) != action["hash"]:
            return "changed since the plan"
    if action["class"] in ("derived", "recreatable", "build", "link"):
        if memo.task_newest(action["task"]) > now - cfg["active_hours"] * 3600:
            return "task folder written to since the plan (active)"
        if named_in_live_state(Path(action["task"]), live_state_tokens(cfg)):
            return "task folder named in the Live state block"
    if action["class"] == "recreatable":
        live = Path(action["live"])
        if os.name == "nt" and (":" in live.name or live.name != live.name.rstrip(" .")):
            return "invalid live reference name"
        resolved = live.resolve()
        state_extensions = {ext.lower() for ext in cfg["state_exts"]}
        if _state_reference(live, state_extensions) or _state_reference(resolved, state_extensions):
            return "state files cannot serve as live references"
        if not resolved.is_file() or resolved.samefile(p) or memo.hash(resolved) != action["hash"]:
            return "live file no longer identical"
    if action["class"] == "derived":
        source = Path(action["source"])
        try:
            if not source.is_file() or not plain_path(source) or derived_source(p, Path(action["task"])) is None:
                return "trace source gone or no longer a decoded trace"
        except OSError as error:
            return "trace source inspection unavailable ({}: {})".format(type(error).__name__, error)
    if action["class"] == "superseded":
        try:
            why = superseded_reason(p, Path(action["staging_root"]), cfg, guard, now)
        except (OSError, ValueError, IndexError) as error:
            return "staging protection unavailable ({}: {})".format(type(error).__name__, error)
        if why:
            return why
    if action["class"] == "link":
        c = Path(action["canonical"])
        if not any(c.resolve().is_relative_to(_abs(cfg, base).resolve()) for base in cfg['agent_output']):
            return 'canonical copy is outside agent output'
        if not c.is_file() or memo.hash(c) != action["hash"]:
            return "canonical copy changed or gone"
        if guard.why_protected(c) or marked(c.parent):
            return "canonical copy is protected"
        # Both names become read-only, so nobody may be working beside the kept copy either.
        if not action.get("canonical_task") or not _strictly_inside(_real(c), _real(Path(action["canonical_task"]))) or \
                memo.task_newest(action["canonical_task"]) > now - cfg["active_hours"] * 3600:
            return "the kept copy's task folder is in use (active)"
        if p.stat().st_nlink != 1 or c.stat().st_nlink != 1 + memo.links.get(_key(c), 0):
            return "hard-linked elsewhere since the plan (ownership unknown)"
    if action["class"] == "archive":
        why = _archive_module().archive_scope(action, cfg)
        if why:
            return why
        if list(fingerprint(p)) != list(action["fingerprint"]):
            return "folder changed since the plan"
        wrote, read = activity(p)
        searched = action.get("searched", 0)
        if not isinstance(searched, (int, float)) or not 0 <= searched <= now:
            return "the plan's last read makes no sense"
        if read > max(now - cfg["read_veto_hours"] * 3600, searched):
            return "something read here since the plan"
        if (now - wrote) / DAY < cfg["min_idle_days"] and not (p/CLOSED_MARK).is_file():
            return "something wrote here since the plan"
        why = "" if (p/CLOSED_MARK).is_file() else guard.too_new(p, now)
        if why:
            return why
        why = is_done(p, action["idle_days"], live_state_tokens(cfg), rb_job_cwds(), guard) or (
            _run_from(housekeep_reads.Users(cfg["root"], [p], None, None), p) if "searched" in action else "")
        if why:
            return "no longer done ({})".format(why)
        if not cfg["archive_enabled"]:
            return "archiving is off"
        if archive_worth(cfg, p, action["fingerprint"][1], guard) < action["bytes"]:
            return "less of it would leave this drive than planned"
        return ""
    if action["class"] == "expire":
        root = Path(cfg['archive_root'] or Path(cfg['root'])/'.claude/archive')
        certainty.plain_path(p)
        if not p.resolve().is_relative_to(root.resolve()) or p.suffix.lower()!='.zip':
            return 'archive is outside configured archive root'
        if not root.is_relative_to(Path(cfg['root'])):
            guard.tracked.update(tracked_files(root))
        why = archive_protection(guard, p)
        if why:
            return 'protected ('+why+')'
        st = p.stat()
        if st.st_nlink!=1 or st.st_mtime != action["mtime"] or st.st_size != action["bytes"]:
            return "archive zip changed since the plan"
        actual = _archive_module()._retirement_hash(p,time.monotonic()+cfg['archive_review_seconds'])
        if actual!=action.get('hash'):
            return 'archive bytes changed since the plan; create a new plan'
        return certainty.obsolete_reason(p, cfg, actual)
    if action["class"] in ("launch", "snapshot", "scratch", "superseded"):
        why = protected_inside(guard, p, action["class"])
        if why:
            return "protected ({})".format(why)
        if action['class'] != 'snapshot':
            if newest_activity(p) > now - cfg['active_hours'] * 3600:
                return 'folder is active'
            for dp, ds, fs in os.walk(p):
                for f in [Path(dp), *(Path(dp)/n for n in ds+fs)]:
                    certainty.plain_path(f)
                    why = guard.why_protected(f) or ('pinned' if f.name == KEEP_PIN else '')
                    if why:
                        return 'protected ('+why+')'
        # A whole-folder action must never carry a save into the bin with it, whatever the plan or config says.
        if p.is_dir() and any(f.lower().endswith(SAVE_EXTS) for _, _, fn in os.walk(p) for f in fn):
            return "protected (folder holds a save)"
        if fingerprint(p) != action["fingerprint"]:
            return "folder changed since the plan"
    if action['class'] == 'snapshot':
        try:
            return certainty.snapshot_refusal(action, cfg, guard, blake)
        except (OSError, ValueError) as exc:
            return 'snapshot retained-copy proof failed: '+str(exc)
    if action['class'] in {'build', 'launch', 'scratch', 'expire'}:
        return certainty.obsolete_reason(p, cfg, action.get('hash'))
    return ""


def link(action, canonical_links=1):
    """`canonical_links`: the names the canonical copy may have right now -- itself plus the links this apply made.
    Any other name may be a live file elsewhere, and the read-only attribute below would change it too."""
    dup, canon = Path(action["path"]), Path(action["canonical"])
    tmp = dup.with_name(dup.name + ".housekeep-link")
    if tmp.exists():
        raise OSError("leftover {} -- inspect it by hand".format(tmp))
    if dup.stat().st_nlink != 1 or canon.stat().st_nlink != canonical_links:
        raise OSError("hard-linked elsewhere before linking (ownership unknown)")
    os.link(canon, tmp)
    if (os.stat(tmp).st_ino != os.stat(canon).st_ino or blake(tmp) != action["hash"]
            or dup.stat().st_nlink != 1 or canon.stat().st_nlink != canonical_links + 1):
        recycle([tmp])                                           # our own just-made link -- still the bin, never a delete
        raise OSError("the new link's bytes or link count are not what was planned")
    if not os.access(dup, os.W_OK):
        os.chmod(dup, stat.S_IWRITE | stat.S_IREAD)
    os.replace(tmp, dup)
    _set_readonly(canon)                                          # one attribute, shared by every link


def gzip_digest(path: Path, size: int) -> str:
    if not plain_path(path) or not path.is_file():
        raise OSError("gzip replacement is not a plain file")
    digest = hashlib.blake2b(digest_size=16)
    try:
        with gzip.open(path, "rb") as stream:
            while block := stream.read(min(1 << 20, size + 1)):
                size -= len(block)
                if size < 0:
                    return ""  # longer than the planned original
                digest.update(block)
    except (EOFError, zlib.error) as exc:
        raise OSError("gzip replacement could not be decoded") from exc
    return digest.hexdigest()


def compress(action) -> Path:
    src = Path(action["path"])
    gz = src.with_name(src.name + ".gz")
    if os.path.lexists(gz):
        # A paused run may already have verified this sibling. Leave it untouched.
        if gzip_digest(gz, action["bytes"]) == action["hash"] == blake(src):
            return gz
        raise OSError("{} already exists with different contents".format(gz.name))
    with open(src, "rb") as fi, gzip.open(gz, "xb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)
    if gzip_digest(gz, action["bytes"]) != action["hash"] or blake(src) != action["hash"]:
        recycle([gz])                                             # our own bad output -- still the bin, never a delete
        raise OSError("gzip round trip does not reproduce the original")
    st = src.stat()
    os.utime(gz, (st.st_atime, st.st_mtime))
    return gz


def archive_protection(guard, path):
    """A source-group label 'backups' is not an eternal veto on an explicitly obsolete ZIP.
    Every independent save, baseline, tracked, linked and custom protection still applies."""
    why = guard.why_protected(path)
    if why != 'backup folder':
        return why
    k = _key(path)
    if k in guard.tracked:
        return 'git-tracked'
    if k in guard.links:
        return 'linked evidence'
    if any(fnmatch.fnmatch(str(path).replace('\\','/').lower(), g) for g in guard.globs):
        return 'protected_globs'
    return ''


def review_archives(cfg, guard=None):
    guard = Guard(cfg) if guard is None else guard
    root = Path(cfg['archive_root'] or Path(cfg['root'])/'.claude/archive')
    if not root.is_absolute():
        root = Path(cfg['root'])/root
    try:
        root.lstat()
        certainty.plain_path(root)
        if not root.is_relative_to(Path(cfg['root'])):
            guard.tracked.update(tracked_files(root))
    except FileNotFoundError as exc:
        if not str(root).startswith(('\\\\','//')):
            return dict(state='absent',root=str(root),rows=[],held=[])
        return dict(state='partial',root=str(root),rows=[],held=[dict(path=str(root),reason=str(exc))])
    except (OSError, ValueError) as exc:
        return dict(state='partial',root=str(root),rows=[],held=[dict(path=str(root),reason=str(exc))])
    return _archive_module().review_archives(dict(cfg,archive_root=str(root)),
                                             protect=lambda p:archive_protection(guard,p),
                                             checkpoint=planning_checkpoint)


_ARCHIVE_MODULE = None


def _archive_module():
    """The shared archive helper, cached only for this process."""
    global _ARCHIVE_MODULE
    if _ARCHIVE_MODULE is None:
        spec = importlib.util.spec_from_file_location("housekeep_archive", Path(__file__).with_name("housekeep_archive.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _ARCHIVE_MODULE = module                    # only when it is whole: several threads may ask at once
    return _ARCHIVE_MODULE



def cleanup_code_sha256():
    return _daily_module().code_sha256()


def report_archive_leftovers(archive, action, record, left) -> None:
    print("  PARTIAL  archive     {}  ({} item(s) still need review: {}; verified zip: {})".format(
        action["path"], len(left), next(iter(left.values())), record["zip"]))
    archive.note_leftovers(Path(action["path"]), left)


def apply(plan_doc: dict, cfg, only=None, recycler=recycle, now: float | None = None, deadline: float | None = None,
          summary: bool = False, pause=None, room=None):
    """Do exactly the plan, re-checking each action. `deadline` (epoch): no new action starts after it; the rest is
    counted as deferred for the next run. summary=True returns {"gib", "failed", "deferred"} instead of an exit code.
    Archive payloads go to the bin in batches at the end of the class, not one shell call per folder.
    `room(paths) -> {path: why}` names the gzip and archive sources a Recycle Bin has no room for; their work is
    skipped, since it pays off only once the source is recycled. Default: the real check with the real recycler."""
    if cfg["after_archive"] not in ("recycle", "delete"):
        raise ValueError('after_archive is "recycle" or "delete"')
    if room is None and recycler is recycle:
        room = bin_room_refusals
    if any(a['class'] in {'archive','expire'} and (not only or a['class'] in only) for a in plan_doc['actions']):
        if cfg.get('approved_sha256') != cleanup_code_sha256():
            print('REFUSED: archive cleanup version has not been approved after first-output review: '+cleanup_code_sha256())
            return {'gib':0,'failed':1,'deferred':0} if summary else 1
    pause_reason = ""
    agreed = consent.classes(cfg["root"])

    def paused(*, force=False):
        nonlocal pause_reason
        if pause is not None and not pause_reason:
            pause_reason = pause(force=force)
        if not pause_reason and agreed and not consent.classes(cfg["root"]):
            pause_reason = "the user switched cleaning off"
        return bool(pause_reason)

    def taken_back():
        if agreed and "archive" not in consent.classes(cfg["root"]):
            return "the user switched cleaning off"
        return settings_changed(cfg) or (
            "" if cfg["approved_sha256"] == cleanup_code_sha256() else "housekeep was updated while it ran")

    def did(action):
        print("  DONE     {:<11} {}".format(action["class"], action["path"]))

    now = time.time() if now is None else now
    order = [c for c in CLASSES if not only or c in only]
    if paused():
        deferred = sum(a["class"] in order for a in plan_doc["actions"])
        return {"gib": 0, "failed": 0, "deferred": deferred, "paused": pause_reason} if summary else 1
    guard = Guard(cfg)
    memo = _Memo()
    recycle_deadline = None if deadline is None else time.monotonic() + (deadline - time.time())
    failed = deferred = 0
    totals = {}
    for cls in order:
        acts = [a for a in plan_doc["actions"] if a["class"] == cls]
        if not acts:
            continue
        to_recycle, done = [], 0
        archived = []                       # (action, record) awaiting the batched recycle of their payload
        # A .gz beside its source, or a zip on the NAS plus a stub, only frees space once the source goes to the Bin.
        # A held source would keep both copies, and an archived folder's stub stops it from ever being retried, so
        # the whole class's sources are checked first: if they all fit, every later recycle batch (a subset) fits.
        goes_to_bin = cls == "gzip" or cls == "archive" and cfg["after_archive"] == "recycle"
        held = room([a["path"] for a in acts]) if room is not None and goes_to_bin and cls in agreed else {}
        for a in acts:
            if cls not in agreed:
                print("  REFUSED  {:<11} {}  (the user has not agreed to this: housekeep.py consent)".format(cls, a["path"]))
                failed += 1
                continue
            if deadline is not None and time.time() > deadline:
                deferred += 1
                continue
            if paused():
                deferred += 1
                continue
            if a["path"] in held:
                print("  REFUSED  {:<11} {}  ({})".format(cls, a["path"], held[a["path"]]))
                failed += 1
                continue
            try:
                why = check(a, cfg, guard, now, memo)
            except (OSError, ValueError, TimeoutError) as exc:
                why = 'candidate could not be rechecked: '+str(exc)
            except Exception as exc:
                if type(exc).__name__ != 'ArchiveError':
                    raise
                why = 'archive proof failed: '+str(exc)
            if why:
                print("  REFUSED  {:<11} {}  ({})".format(cls, a["path"], why))
                failed += 1
                continue
            if paused(force=cls in ("link", "gzip")) or (deadline is not None and deadline < time.time()):
                deferred += 1
                continue
            try:
                if cls == "link":
                    ck = _key(a["canonical"])
                    link(a, 1 + memo.links.get(ck, 0))
                    memo.links[ck] = memo.links.get(ck, 0) + 1
                    did(a)
                    done += a["bytes"]
                elif cls == "gzip":
                    compress(a)
                    to_recycle.append(a)
                elif cls == "archive":
                    ha = _archive_module()
                    extra = archive_extra(Path(a["path"]), guard)
                    if paused(force=True) or (deadline is not None and deadline < time.time()):
                        deferred += 1
                        continue
                    if goes_to_bin:
                        archived.append((a, ha.archive_folder(Path(a["path"]), Path(a["nas"]), None, extra)))
                        continue
                    place = archive_place(cfg, Path(a["path"]), a["fingerprint"][1])     # the plan may be hours old
                    if place["folder"] is None:
                        raise OSError(place["why"])
                    left = archive_and_delete(cfg, a, extra, ha, taken_back)
                    if left:
                        report_archive_leftovers(ha, a, {"zip": a["nas"]}, left)
                        failed += 1
                    else:
                        did(a)
                        done += a["bytes"]
                else:
                    to_recycle.append(a)
            except Exception as e:          # OSError, or the archive module's ArchiveError: local folder untouched
                if not isinstance(e, OSError) and type(e).__name__ != "ArchiveError":
                    raise
                print("  FAILED   {:<11} {}  ({})".format(cls, a["path"], e))
                failed += 1
        if archived:
            ha = _archive_module()
            ready_archives = []
            for a, rec in archived:
                if paused():
                    left = {str(v): pause_reason for v in rec["victims"]}
                    if left:
                        report_archive_leftovers(ha, a, rec, left)
                        failed += 1
                    else:
                        done += a["bytes"]
                    continue
                try:
                    ha.verify_source(Path(a['path']), rec)
                    ready_archives.append((a, rec))
                except (OSError, ValueError, ha.ArchiveError) as exc:
                    print('  REFUSED  archive {} ({})'.format(a['path'], exc))
                    failed += 1
            archived = ready_archives
            victims = [str(v) for _, rec in archived for v in rec["victims"]]
            res = {}
            # These folders are already zipped and verified on the NAS, and a payload left behind is never retried
            # (the stub makes every later plan keep the folder as "already archived"). So the run's deadline, which
            # stops NEW actions, gets a grace period here instead of stranding the second half of a finished one; the
            # grace still caps a stalled Shell (4.4.0 release review and its fix round).
            payload_deadline = None if recycle_deadline is None else recycle_deadline + ARCHIVE_PAYLOAD_GRACE_S
            for i in range(0, len(victims), RECYCLE_BATCH):
                if paused(force=True):
                    break
                res.update(_recycle_batch(recycler, victims[i:i + RECYCLE_BATCH], payload_deadline))
            for a, rec in archived:
                left = {v: res.get(str(v), pause_reason or "no result reported") for v in rec["victims"]}
                left = {str(v): e for v, e in left.items() if e}
                if left:
                    report_archive_leftovers(ha, a, rec, left)
                    failed += 1
                else:
                    did(a)
                    done += a["bytes"]
        if to_recycle:
            ready = []
            for a in to_recycle:
                if paused():
                    deferred += 1
                    continue
                try:
                    if a['class'] == 'gzip':
                        src = Path(a['path'])
                        compressed = src.with_name(src.name + '.gz')
                        why = ('' if blake(src) == a['hash'] == gzip_digest(compressed, a['bytes'])
                               else 'gzip replacement/source changed')
                    else:
                        why = check(a, cfg, guard, time.time(), _Memo())
                    if a['class'] == 'snapshot' and any(
                            other['path'] == a.get('duplicate_of') for other in plan_doc['actions']):
                        why = 'retained snapshot is also scheduled for removal'
                except Exception as exc:
                    if not isinstance(exc, (OSError, ValueError)) and type(exc).__name__ != "ArchiveError":
                        raise
                    why = 'final replacement proof failed: '+str(exc)
                if why:
                    print('  REFUSED  {}  ({})'.format(a['path'], why))
                    failed += 1
                else:
                    ready.append(a)
            to_recycle = ready
            paths = [a["path"] for a in to_recycle]
            res = {}
            for i in range(0, len(paths), RECYCLE_BATCH):
                if paused(force=True):
                    break
                res.update(_recycle_batch(recycler, paths[i:i + RECYCLE_BATCH], recycle_deadline))
            for a in to_recycle:
                if pause_reason and a["path"] not in res:
                    deferred += 1
                    continue
                err = res.get(a["path"], "no result reported")
                if err:
                    print("  FAILED   {:<11} {}  (Recycle Bin: {})".format(cls, a["path"], err))
                    failed += 1
                else:
                    did(a)
                    done += a["bytes"]
        totals[cls] = done
        print("  {:<11} {:>4} action(s), {:.2f} GiB done".format(cls, len(acts), done / GIB))
    print("applied: {:.2f} GiB; {} refused/failed; {} deferred ({})".format(
        sum(totals.values()) / GIB, failed, deferred, pause_reason or "deadline"))
    if summary:
        result = {"gib": sum(totals.values()) / GIB, "failed": failed, "deferred": deferred}
        if pause_reason:
            result["paused"] = pause_reason
        return result
    return 1 if failed else 0


# --------------------------------------------------------------------------- temp sweep
# The toolkit's own leftover temp dirs go to the Recycle Bin like everything else -- never a permanent delete (user
# ruling 2026-10-18: "There's never a good reason to just outright delete. Never."). Three gates stand between a dir
# and the bin: the name is one the toolkit creates, nothing in it or its direct children changed for
# temp_after_hours, and the dir can be renamed (Windows refuses that while any process holds a file open inside it).
# A dir the bin will not take stays where it is and is named in the session note.

def _newest_shallow(p: Path) -> float:
    newest = p.stat().st_mtime
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    pass
    except OSError:
        pass
    return newest


def _in_use(p: Path) -> bool:
    probe = p.with_name(p.name + ".housekeep-probe")
    try:
        os.rename(p, probe)
    except OSError:
        return True
    for wait in (0.1, 0.5, 2, 5, 0):                # an indexer or a virus scan may open a file between the two renames
        try:
            os.rename(probe, p)
            return False
        except OSError as exc:
            error = exc
            time.sleep(wait)
    raise OSError("its name could not be put back, it is now {} ({})".format(probe, error))


def temp_candidates(cfg, temp: Path):
    """(path, reason) for every dir the sweep may consider: our prefixes, plus pytest's own leftovers."""
    prefixes = tuple(cfg["temp_prefixes"])
    entries = []
    # House Carl's check keeps its scratch beside the masters when they are not on the temp drive, and a failed check leaves
    # its report there. Same names, same gates; an absent folder is simply none.
    for parent in (temp, Path(cfg["root"]) / ".housecarl-tmp"):
        try:
            entries += list(os.scandir(parent))
        except OSError:
            continue
    for e in entries:
        try:
            if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                continue
            # A junction is not a symlink to os.DirEntry on Python 3.10: skip every reparse point outright.
            if getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400:
                continue
        except OSError:
            continue
        # Only names this toolkit creates. pytest-of-<user>/ is shared by every project on the machine (the X4
        # toolkit's runs, anyone's): an unattended sweep cannot tell this toolkit's runs from theirs, so it never
        # touches it. This toolkit's own test runs live under its skyrim-harness- prefix (tests/run_harness_tests.py).
        if prefixes and e.name.startswith(prefixes):
            yield Path(e.path), "toolkit temp"


SWEEP_LIMIT_S = 10 * 60               # looking through temp folders; the daily run waits behind it
SWEEP_BIN_S = 5 * 60                  # and then for the Recycle Bin to take what was found


def _temp_members(folder: Path) -> list:
    """[(path, is it a folder)] of everything below FOLDER, whose own path was checked for links. A link inside, or a part that cannot be listed, is
    an error: what was not seen is not offered to the bin."""
    out, todo = [], [folder]
    while todo:
        with os.scandir(todo.pop()) as entries:
            for e in entries:
                if e.is_symlink() or getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400:
                    raise OSError("link/reparse path: {}".format(e.path))
                folder = e.is_dir(follow_symlinks=False)
                out.append((Path(e.path), folder))
                if folder:
                    todo.append(e.path)
    return out


def _temp_kept(p: Path, cfg, guard, cutoff) -> str:
    """Why this temp folder stays, or "" when it may go. Cheapest first: the background brake allows a few hundred disk
    operations a second, so walking folders that may not go anyway kept this sweep, and the daily run behind it, busy for
    over an hour (2026-12-27)."""
    certainty.plain_path(p)
    if _newest_shallow(p) > cutoff:
        return "kept: changed recently"
    if not certainty.disposable_temp(p, cfg["root"]) and certainty.obsolete_reason(p, cfg):
        return "kept: disposability unverified"
    members = _temp_members(p)
    if any(certainty.rolling_protection(f, guard) for f in [p, *(f for f, _ in members)]) \
            or any(folder and "backup" in f.name.lower() for f, folder in members):
        return "kept: protected"
    if _newest_shallow(p) > cutoff:                 # again: looking through it can take minutes
        return "kept: changed recently"
    return "kept: in use" if _in_use(p) else ""


def sweep_temp(cfg, temp: Path | None = None, now: float | None = None, recycler=None, stop=lambda: "") -> dict:
    """Recycle every candidate that passes the gates, in one batch. What the bin refuses stays where it is, and what the
    time limit leaves waits for the next run. STOP is asked now and then and before the batch: a reason leaves the rest too."""
    temp = Path(temp or tempfile.gettempdir())
    now = time.time() if now is None else now
    cutoff = now - cfg["temp_after_hours"] * 3600
    deadline = time.monotonic() + SWEEP_LIMIT_S
    rows = {"recycled": 0, "kept: changed recently": 0, "kept: in use": 0,
            "kept: disposability unverified": 0, "kept: protected": 0, "gone meanwhile": 0,
            "left for the next run": 0, "failed": 0}
    ready = []
    failed = []
    try:
        guard = Guard(cfg)
        candidates = list(temp_candidates(cfg, temp))
    except OSError as exc:
        rows["failed"] = 1
        return {"rows": rows, "failed": [str(exc)], "temp": str(temp), "preflight_error": str(exc)}
    for number, (p, _why) in enumerate(candidates):
        if time.monotonic() >= deadline or number % 25 == 24 and stop():
            rows["left for the next run"] += len(candidates) - number
            break
        try:
            kept = _temp_kept(p, cfg, guard, cutoff)
        except Exception as exc:                    # one odd folder costs the others nothing
            if isinstance(exc, FileNotFoundError) and not os.path.lexists(p):
                rows["gone meanwhile"] += 1         # its own run removed it: nothing was left in place
                continue
            rows["failed"] += 1
            failed.append("{} ({}: {})".format(p, type(exc).__name__, exc))
            continue
        if kept:
            rows[kept] += 1
        else:
            ready.append(p)
    if ready and stop():
        rows["left for the next run"] += len(ready)
        ready = []
    for p, err in _recycle_batch(recycler or recycle, ready, deadline + SWEEP_BIN_S).items():
        if err:
            rows["failed"] += 1
            failed.append("{}  ({})".format(p, err))
        else:
            rows["recycled"] += 1
    return {"rows": rows, "failed": failed, "temp": str(temp)}


# --------------------------------------------------------------------------- retired store batches
# The guard prunes its own stores (script snapshots, recovery blobs, old session logs) by RENAMING each item into a
# batch folder under <project>/.claude/retired/ (tools/skyguard/retire.py): a hook has no time for the Recycle Bin.
# The session sweep moves every settled batch to the bin whole. Off Windows there is no bin to call, so the batches
# wait there and the session note says so; nothing is ever deleted.
RETIRED_REL = Path(".claude") / "retired"
RETIRED_SETTLE_S = 600                # a batch nothing touched for 10 minutes is finished (a prune takes seconds)


def sweep_retired(roots, now: float | None = None, recycler=None) -> dict:
    now = time.time() if now is None else now
    rows = {"recycled": 0, "kept: changed recently": 0, "kept: in use": 0, "waiting: no Recycle Bin here": 0,
            "failed": 0}
    ready, failed, seen = [], [], set()
    for root in roots:
        base = Path(root) / RETIRED_REL
        if not base.is_dir() or _key(base) in seen:
            continue
        seen.add(_key(base))
        try:
            entries = list(os.scandir(base))
        except OSError:
            continue
        for e in entries:
            try:
                reparse = getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400
                if e.is_symlink() or reparse or not e.is_dir(follow_symlinks=False):
                    continue                           # retire.py makes plain folders only; a link is not ours
                p = Path(e.path)
                settling = _newest_shallow(p) > now - RETIRED_SETTLE_S
            except OSError:
                continue
            try:
                in_use = not settling and _in_use(p)
            except OSError as exc:
                rows["failed"] += 1
                failed.append("{} ({})".format(p, exc))
                continue
            if settling:
                rows["kept: changed recently"] += 1
            elif in_use:
                rows["kept: in use"] += 1
            else:
                ready.append(p)
    if recycler is None and os.name != "nt":
        rows["waiting: no Recycle Bin here"] += len(ready)
        return {"rows": rows, "failed": failed, "waiting_bytes": sum(dir_size(p) for p in ready)}
    for p, err in (recycler or recycle)(ready).items():
        if err:
            rows["failed"] += 1
            failed.append("{}  ({})".format(p, err))
        else:
            rows["recycled"] += 1
    return {"rows": rows, "failed": failed, "waiting_bytes": 0}


def _project_of(state: Path):
    """The project a session note belongs to: run.py writes it at <project>/.claude/diag/housekeep-session.txt."""
    state = Path(state).absolute()
    if state.parent.name == "diag" and state.parent.parent.name == ".claude":
        return state.parents[2]
    return None


def worktree_count(root: Path) -> int | None:
    try:
        out = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True,
                             text=True, timeout=30, **NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError("could not count worktrees") from exc
    if out.returncode:
        if "not a git repository" in out.stderr:
            return None
        raise OSError("git worktree inventory failed (exit {})".format(out.returncode))
    return max(0, sum(1 for line in out.stdout.splitlines() if line.startswith("worktree ")) - 1)


DISK_TAIL = " -- python tools/housekeep.py report\n"


URGENT = "DISK SPACE, TELL THE USER NOW, before other work (it comes back until it is settled): "


def _urgent_line(text) -> tuple:
    """(the line that needs the user, with its line break, or "", the rest of the session note)"""
    head, _, rest = text.partition("\n")
    return (head + "\n", rest) if head.startswith(URGENT) else ("", text)


def add_bin_note(cfg, state: Path) -> None:
    """The Recycle Bin warning, added to the session note AFTER the capped sweep has released the worker lock: Windows'
    total can take minutes with a large Bin (one query a day, cached; user ruling 2026-11-29), and a command the user
    asked for waits on that lock. Never raises: a failure is itself the note."""
    if not consent.may_look(cfg["root"]):
        return
    try:
        note = certainty.recycle_bin_note(cfg)
    except Exception as exc:                          # the note says it; session start must still get its line
        note = "Recycle Bin check failed ({}: {})".format(type(exc).__name__, str(exc)[:200])
    try:
        sense = certainty.storage_sense_note()
    except Exception as exc:
        sense = "Storage Sense check failed ({}: {})".format(type(exc).__name__, str(exc)[:200])
    note = "; ".join(n for n in (note, sense) if n)
    if note:
        _add_to_note(state, note)


def _add_to_note(state: Path, note) -> None:
    """NOTE as well, in what the next session is shown. The file keeps its date: that is the clock of the temp sweep."""
    try:
        text, dates = state.read_text(encoding="utf-8"), state.stat()
    except OSError:
        text, dates = "", None
    if note in text:
        return
    first, text = _urgent_line(text)
    old = text[len("DISK: "):-len(DISK_TAIL)] if text.startswith("DISK: ") and text.endswith(DISK_TAIL) else ""
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(first + "DISK: " + "; ".join(n for n in (old, note) if n) + DISK_TAIL, encoding="utf-8")
        if dates:
            os.utime(state, ns=(dates.st_atime_ns, dates.st_mtime_ns))
    except OSError:
        pass  # silent-ok: the note is a convenience; a later run says it again


UNREAD = Path(".claude") / "diag" / "housekeep" / "unread.json"
UNREAD_KEPT = 5                         # what earlier runs without a session did; the log has all of it


def _unread(cfg) -> list:
    try:
        lines = json.loads((Path(cfg["root"]) / UNREAD).read_text(encoding="utf-8"))
        return [line for line in lines if isinstance(line, str)] if isinstance(lines, list) else []
    except (OSError, ValueError):
        return []


def _keep_unread(cfg, lines) -> None:
    path = Path(cfg["root"]) / UNREAD
    os.makedirs(path.parent, exist_ok=True)
    part = path.with_name("{}.{}".format(path.name, os.getpid()))
    for wait in (0.1, 0.5, 0):
        try:
            part.write_text(json.dumps(lines[-UNREAD_KEPT:]), encoding="utf-8")
            os.replace(part, path)
            return
        except OSError:                                     # held for a moment; the log has it all, so no work waits for this
            time.sleep(wait)


def session_has_read(cfg, state: Path) -> None:
    """A session starts, and its hook has just shown the note in STATE: what stands there is told, and nothing else."""
    lines = _unread(cfg)
    try:
        shown = state.read_text(encoding="utf-8")
    except OSError:
        shown = ""
    if any(line in shown for line in lines):
        _keep_unread(cfg, [line for line in lines if line not in shown])


@contextlib.contextmanager
def _told(cfg, part):
    """Around PART, which may delete things: did(line) keeps what it did until a session has read it, whoever started this run
    and whatever ends it. A run that is killed in the middle leaves a line that says so."""
    cut_off = "housekeep started its {} on {} and was cut off; what it had done by then: {}".format(
        part, time.strftime("%Y-%m-%d %H:%M"), Path(".claude") / "diag" / "housekeep" / "daily.log")
    lines, killed = [], True
    _keep_unread(cfg, [*_unread(cfg), cut_off])
    try:
        yield lines.append
        killed = False
    except Exception:                                       # the part failed, and session() says so itself
        killed = False
        raise
    finally:
        if not killed:
            told = _unread(cfg)
            if cut_off in told:
                del told[len(told) - 1 - told[::-1].index(cut_off)]         # this run's own, not one of a killed run
            _keep_unread(cfg, [*told, *(line for line in lines if line not in told)])


def _moved_temp(rows) -> str:
    return "moved {} leftover temp dir(s) to the Recycle Bin{}".format(
        rows["recycled"], "; {} could not be recycled and were LEFT IN PLACE (ask the user before any permanent "
                          "delete)".format(rows["failed"]) if rows["failed"] else "")


def _moved_retired(rows) -> str:
    return "moved {} batch(es) of pruned guard-store files to the Recycle Bin{}".format(
        rows["recycled"], "; {} could not be recycled and were LEFT IN PLACE in .claude/retired (ask the user "
                          "before any permanent delete)".format(rows["failed"]) if rows["failed"] else "")


def _builds_alone(cfg, state: Path, daily) -> None:
    """Old builds between two daily runs. What stands in the note stays there."""
    try:
        with _told(cfg, "cleanup of old builds") as did:
            note = daily.clean_builds(cfg)
            if note.startswith("deleted "):
                did(note)
        daily.worked(cfg, "build cleanup")
    except daily.DailyDeferred:
        return                                              # a game or a compiler started; the next hour is soon enough
    except Exception as e:
        daily.failed(cfg, "build cleanup", e)               # the daily run tells the user when it goes on failing
        return
    if note.startswith("deleted ") or note and not daily.builds_approved(cfg):
        _add_to_note(state, note)


LATEST_START_S = 3.5 * 3600     # the look and the builds can take 3 h, and Windows ends the hourly task after 6 (housekeep_task.py)


def session(cfg, state: Path, *, hourly=False) -> int:
    """The session-start job: sweep the toolkit's temp dirs, then write a one-line note for the next banner when
    something needs the user (free space near the floor, Codex sessions or worktrees past their threshold).
    The sweep runs at most once per sweep_every_hours (the state file's age is the clock). The daily run has its own
    clock (housekeep_daily.due) and is announced by the session-start hook before this process starts; its summary
    becomes the next session's note. HOURLY: started by Windows (housekeep_task.py) and not by a session. What was deleted
    is kept until a session has read it. SKYGUARD_HOUSEKEEP_SWEEP=off: nothing, and no hourly start either: Windows would
    not know about that switch."""
    now, no_task, began = time.time(), "", time.monotonic()
    off = sweep_switched_off() or hourly and not housekeep_task.may_run(cfg["root"], now)
    try:
        if off:
            if hourly:                                      # started by the task of this toolkit, whatever root its settings name
                housekeep_task.remove(cfg["root"] if housekeep_task.possible(cfg["root"]) else housekeep_task.TOOLKIT)
            else:
                housekeep_task.end(cfg["root"])
        else:
            housekeep_task.keep(cfg["root"], now, session=not hourly)
    except OSError as exc:
        no_task = str(exc)
    if off:
        return 0
    if not consent.may_look(cfg["root"]):                 # no answer yet, or "off": it does not even look
        if state.is_file():
            state.write_text("", encoding="utf-8")        # what an earlier run had to say is not repeated either
        return 0
    try:
        # A negative age (clock set back, or Windows' coarse time.time() a tick behind the file's mtime) is due.
        sweep_due = not (0 <= time.time() - state.stat().st_mtime < cfg["sweep_every_hours"] * 3600)
    except OSError:
        sweep_due = True
    daily = _daily_module()
    daily_due = daily.due(cfg) == ""

    def game():
        return ", ".join(daily.running_games(cfg["pause_while_running"]))

    def in_time():
        hours = (time.monotonic() - began) / 3600
        if hours * 3600 > LATEST_START_S:
            raise daily.DailyDeferred("this run has already taken {:.1f} hours".format(hours))

    def gives_way():
        return game() or ("" if consent.may(cfg["root"], "temp") else "the user switched it off")
    if game():
        return 0
    if hourly and daily.builds_unlisted(cfg):             # a new version: this list first, the plan with the next start
        _builds_alone(cfg, state, daily)
        if not daily.builds_unlisted(cfg):                # a list that cannot be made holds nothing else up
            return 0
    if not sweep_due and not daily_due:
        if hourly and daily.builds_due(cfg):
            _builds_alone(cfg, state, daily)
        return 0
    notes, urgent, temp_raised, measured = [], [], False, True
    if no_task:
        notes.append("housekeep only runs when a session starts: " + no_task)
    r = {"recycled": 0, "failed": 0}
    res = {"rows": r, "failed": []}
    ret = {"rows": {"recycled": 0, "failed": 0, "waiting: no Recycle Bin here": 0}, "waiting_bytes": 0}
    try:
        housekeep_backups = certainty
        note = housekeep_backups.periodic_note(cfg)
        if note:
            notes.append(note)
    except (OSError, ValueError) as exc:
        notes.append("cold backup review unavailable: {}".format(exc))
    try:
        note = _archive_module().periodic_note(cfg, lambda:review_archives(cfg))
        if note:
            notes.append(note)
    except (OSError, ValueError) as exc:
        notes.append('task archive review unavailable: {}'.format(exc))
    notes += marks_above(cfg)
    held_from = len(BIN_HELD)
    sweep_held = {}
    if sweep_due and consent.may(cfg["root"], "temp") and daily.approved(cfg):      # its plan comes first
        try:
            with _told(cfg, "cleanup of temp folders") as did:
                res = sweep_temp(cfg, stop=gives_way)
                if res["rows"]["recycled"]:
                    did(_moved_temp(res["rows"]))
        except Exception as e:                # the state file must still be written, or the throttle never engages
            res, temp_raised = {"rows": {"recycled": 0, "failed": 1}, "failed": []}, True
            notes.append("temp sweep failed ({}: {})".format(type(e).__name__, str(e)[:200]))
        try:
            if not res.get("preflight_error") and not gives_way():      # a protection that could not be evaluated: no recycling
                with _told(cfg, "cleanup of the guard's old files") as did:
                    ret = sweep_retired([cfg["root"]] + [p for p in [_project_of(state)] if p is not None])
                    if ret["rows"]["recycled"]:
                        did(_moved_retired(ret["rows"]))
        except Exception as e:                # same rule: the state file is still written
            notes.append("retired-store sweep failed ({}: {})".format(type(e).__name__, str(e)[:200]))
        r = res["rows"]
        sweep_held = held_by_drive(BIN_HELD[held_from:])   # read before the daily run clears the list
    if daily_due:
        try:                                      # first: the parts below can take an hour, and it saves what it did
            with _told(cfg, "daily run") as did:
                notes.append(daily.run(cfg))
                if re.search(r" (?!0\.00 )[0-9.]+ GiB done", notes[-1]):
                    did(notes[-1])
            stuck = daily.never_finishes(cfg)
            if stuck:
                urgent.append(stuck)
            else:
                daily.worked(cfg, "daily run")
        except Exception as e:                    # never cost the next session its note; say what broke instead
            notes.append("housekeep: today's run FAILED ({}: {}) -- {}".format(
                type(e).__name__, e, daily.f(cfg, "LOG")))
            urgent.append(daily.failed(cfg, "daily run", e))
        try:                                      # each part on its own: one that fails does not stop the next
            in_time()
            note = daily.look(cfg)
            daily.worked(cfg, "look at the work folders")
            if note:
                notes.append(note)
        except daily.DailyDeferred as e:
            notes.append("the look at the work folders goes on later ({})".format(e))
            urgent.append(daily.put_off(cfg, "look at the work folders", e))
        except Exception as e:
            notes.append("housekeep: the look at the work folders FAILED ({}: {})".format(type(e).__name__, e))
            urgent.append(daily.failed(cfg, "look at the work folders", e))
        urgent.append(daily.look_overdue(cfg))
        try:
            in_time()
            with _told(cfg, "cleanup of old builds") as did:
                note = daily.clean_builds(cfg)
                if note.startswith("deleted "):
                    did(note)
            daily.worked(cfg, "build cleanup")
            if note:
                notes.append(note)
        except daily.DailyDeferred as e:
            notes.append("housekeep: the build cleanup waits ({})".format(e))
            urgent.append(daily.put_off(cfg, "build cleanup", e))
        except Exception as e:
            notes.append("housekeep: the build cleanup FAILED ({}: {})".format(type(e).__name__, e))
            urgent.append(daily.failed(cfg, "build cleanup", e))
        try:
            urgent.append(daily.space_note(cfg))
            daily.worked(cfg, "message about disk space")
        except daily.DailyDeferred as e:
            notes.append("disk space not judged ({})".format(e))
            urgent += [daily.low_space(cfg), daily.put_off(cfg, "message about disk space", e)]
            measured = False
        except Exception as e:
            notes.append("disk space not judged ({}: {})".format(type(e).__name__, e))
            urgent += [daily.low_space(cfg), daily.failed(cfg, "message about disk space", e)]
            measured = False
    if res.get("preflight_error"):
        notes.append("temp cleanup skipped; no recycling attempted")
    # Its own flag, not "no note yet": a retired-store failure note must not hide dirs the temp sweep LEFT IN PLACE.
    elif r["recycled"] or (r["failed"] and not temp_raised):
        notes.append(_moved_temp(r))
    notes.extend(res.get("failed", [])[:3])
    rr = ret["rows"]
    if rr["recycled"] or rr["failed"]:
        notes.append(_moved_retired(rr))
    for root, why in sweep_held.items():
        notes.append("cleanup held because the Recycle Bin on {} {}".format(root, why))
    if rr["waiting: no Recycle Bin here"]:
        notes.append("{} batch(es) of pruned guard-store files ({:.1f} MiB) wait in .claude/retired: there is no "
                     "Recycle Bin to send them to here, so move them to your trash when you choose".format(
                         rr["waiting: no Recycle Bin here"], ret["waiting_bytes"] / 1048576))
    home = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
    codex = dir_size(home / ".codex" / "sessions") / GIB
    if codex > cfg["codex_sessions_warn_gib"]:
        notes.append("~/.codex/sessions is {:.1f} GiB and Codex does not prune it".format(codex))
    try:
        wt = worktree_count(cfg["root"])
        if wt is not None and wt > cfg["worktrees_warn"]:
            notes.append("{} git worktrees (git worktree list)".format(wt))
    except OSError as exc:
        notes.append("worktree inventory unavailable: {}".format(exc))
        r["failed"] += 1
    review = cfg["root"] / ".claude" / "diag" / "housekeep" / "REVIEW-NEEDED.md"
    note = None if daily_due else _review_note(cfg, review)              # a run just now said so already
    if note:
        notes.append(note)
    alerts = cfg["root"] / ".claude" / "diag" / "housekeep" / "alerts.txt"
    try:
        if time.time() - alerts.stat().st_mtime < 36 * 3600:
            notes += [a for a in alerts.read_text(encoding="utf-8").splitlines() if a.strip()]
    except OSError:
        pass
    floor = cfg["free_floor_gib"]
    free = shutil.disk_usage(str(cfg["root"])).free / GIB
    if floor and free - floor < 20:
        notes.append("{:.0f} GiB free, floor {} GiB".format(free, floor))
    notes += ["earlier: " + line for line in _unread(cfg) if line not in notes]
    state.parent.mkdir(parents=True, exist_ok=True)
    # What needs a person goes first, as an instruction: for two weeks a "FAILED" inside the long line below reached nobody.
    urgent = " ".join(" ".join(text.split()) for text in urgent if text)
    try:                                          # only the daily run measures; a session between two of them repeats it
        before = "" if daily_due and measured or not cfg["daily_enabled"] else _urgent_line(state.read_text(encoding="utf-8"))[0]
    except OSError:
        before = ""
    state.write_text((URGENT + urgent + "\n" if urgent else before) +
                     ("DISK: " + "; ".join(notes) + " -- python tools/housekeep.py report\n" if notes else ""),
                     encoding="utf-8")
    return 1 if r["failed"] or rr["failed"] else 0


def _daily_module():
    """tools/housekeep_daily.py, loaded from beside this file."""
    import importlib.util
    # Share THIS module only when it is registered. Loaded by path (spec_from_file_location, as the tests and the
    # session hook do), it is not in sys.modules, and `sys.modules[__name__]` raised KeyError: session() then crashed
    # whenever no other code had imported housekeep first (order-dependent; found 2026-11-01 when single-test mutation
    # twins failed their pristine baseline). housekeep_daily loads its own copy when none is registered.
    me = sys.modules.get(__name__)
    if me is not None:
        sys.modules.setdefault("housekeep", me)
    spec = importlib.util.spec_from_file_location("housekeep_daily", Path(__file__).with_name("housekeep_daily.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------- report

def _review_note(cfg, review):
    """The session-start line about unapproved housekeep code, or None. The review file is kept after approval and
    names the code it planned with (review 2026-12-08: a review written for older code was offered as the current
    one, and approving the sha in it approved nothing new)."""
    if not cfg.get("daily_enabled") or _code_approved(cfg) or consent.read(cfg["root"])["answer"] != "clean":
        return None
    try:
        daily = _daily_module()
        current = daily.code_sha256()
        planned = review.is_file() and "`{}`".format(current) in review.read_text(encoding="utf-8")
    except Exception:
        planned, current = False, None
    if planned:
        return "housekeep code changed: the daily run only PLANNED; read {} and approve it".format(review)
    return "housekeep code changed since you approved it; the next daily run will only plan and write {}".format(review)


def _code_approved(cfg) -> bool:
    """Whether the housekeep code matches its approval. Unknown counts as not approved, so the note still shows."""
    try:
        return _daily_module().approved(cfg)
    except Exception:
        return False


def dir_size(p: Path) -> int:
    """Report only, so unlike walk_files it steps over a link or a file another program just removed."""
    def linked(path):
        try:
            st = os.lstat(path)
        except OSError:
            return True
        return stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400    # os.walk follows a junction
    total = 0
    for folder, dirs, files in os.walk(str(p)):
        dirs[:] = [d for d in dirs if not linked(os.path.join(folder, d))]
        for name in files:
            try:
                st = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            total += st.st_size if stat.S_ISREG(st.st_mode) else 0
    return total


def user_level(cfg):
    home = Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
    temp = Path(tempfile.gettempdir())
    rows = [("~/.claude/projects (transcripts)", home / ".claude" / "projects"),
            ("~/.codex/sessions", home / ".codex" / "sessions"),
            ("<temp>/claude (scratchpads)", temp / "claude")]
    print("user level (report only -- these are the agents' own stores):")
    for label, p in rows:
        print("  {:>9.2f} GiB  {}".format(dir_size(p) / GIB, label))
    for label, sp in (("user", home / ".claude" / "settings.json"),
                      ("project", cfg["root"] / ".claude" / "settings.json"),
                      ("project local", cfg["root"] / ".claude" / "settings.local.json")):
        try:
            v = json.loads(sp.read_text(encoding="utf-8")).get("cleanupPeriodDays")
        except (OSError, ValueError):
            continue
        if v is not None:
            note = "" if label == "user" else \
                "  <- WARNING: the sweep deletes EVERY project's transcripts at this value (docs/RETENTION.md)"
            print("  cleanupPeriodDays = {} ({} settings){}".format(v, label, note))


def report(cfg) -> int:
    doc = plan(cfg)
    print_coverage(doc)
    print_rows(doc["rows"], "agent output + rolling stores", doc["actions"])
    by = {}
    for a in doc["actions"]:
        by[a["class"]] = by.get(a["class"], 0) + a["bytes"]
    print("planned by class: " + ", ".join("{} {:.2f} GiB".format(c, by.get(c, 0) / GIB) for c in CLASSES))
    user_level(cfg)
    floor = cfg["free_floor_gib"]
    free = shutil.disk_usage(str(cfg["root"])).free / GIB
    if floor:
        print("free space: {:.1f} GiB, floor {} GiB{}".format(
            free, floor, "  <- within 20 GiB of the floor" if free - floor < 20 else ""))
    return 0


def main(argv, *, cli=False) -> int:
    args = list(argv)
    cfg_path = None
    if "--config" in args:
        i = args.index("--config")
        if i + 1 >= len(args):
            print("--config needs a file", file=sys.stderr)
            return 2
        cfg_path = args[i + 1]
        del args[i:i + 2]
    try:
        cfg = load_config(cfg_path)
    except (OSError, ValueError) as e:
        print("housekeep: {}".format(e), file=sys.stderr)
        return 2
    cmd = args.pop(0) if args else "report"
    try:
        if cli and cmd == "session" and args:
            session_has_read(cfg, Path(args[0]))
        if cli and cmd in ("session", "hourly"):
            # The session sweep is background work nobody asked for: it runs under the resource caps, and skips
            # quietly when another worker is active.
            if sweep_switched_off() or cmd == "hourly" and not housekeep_task.may_run(cfg["root"], time.time()):
                return _run(cmd, args, cfg)                 # it only takes the hourly task away
            from modding_harness import housekeep_budget
            games = functools.partial(_daily_module().running_games, cfg["pause_while_running"], strict=True)
            with housekeep_pace.faster_while_away(cfg, housekeep_budget, games):
                code = housekeep_budget.run(cfg["root"], lambda: _run(cmd, args, cfg), busy_code=0)
            if len(args) == 1:
                add_bin_note(cfg, Path(args[0]))
            return code
        if cli and cmd not in ("announce", "version", "consent", "accept", "archive-to"):     # these clean nothing
            # A command the user asked for (user, 2026-11-29): it waits for a running background job, saying so,
            # then runs at below-normal priority with no hard caps and no pacing.
            from modding_harness.housekeep_budget import DIRECTED_WAIT, run as run_budgeted
            # A session start asks for "recycle --by-itself" and may take only two minutes: it never waits for the slot.
            wait = 0 if args[:1] == ["--by-itself"] else DIRECTED_WAIT
            return run_budgeted(cfg["root"], lambda: _run(cmd, args, cfg), directed=True, wait=wait)
        return _run(cmd, args, cfg)
    except Exception as e:                           # fail closed: a protection that cannot be evaluated refuses
        if not isinstance(e, (ProtectionUnavailable, OSError, ValueError, KeyError)) \
                and type(e).__name__ != "ArchiveError":
            raise
        print("housekeep: REFUSED, nothing planned or applied: {}".format(e), file=sys.stderr)
        return 1


def _run(cmd, args, cfg) -> int:
    refusals = ["{} ({})".format(reason, root) for root in (_abs(cfg, r) for r in cfg["staging_roots"])
                if (reason := staging_root_refusal(root, cfg))]
    if refusals:
        print("housekeep: staging cleanup REFUSED: " + "; ".join(refusals), file=sys.stderr)
    if cmd == "version" and not args:
        print(cleanup_code_sha256())
        return 0
    if cmd == "backups":
        housekeep_backups = certainty
        guard = Guard(cfg)
        def protect_backup(path):
            k = _key(path)
            if k in guard.tracked or k in guard.links:
                return "tracked/linked evidence"
            if any(fnmatch.fnmatch(str(path).replace('\\', '/').lower(), g) for g in guard.globs):
                return "protected_globs"
            why = guard.why_protected(path)
            return "" if why in {"backup folder", "known-good baseline"} else why
        return housekeep_backups.main(args, cfg, recycle, protect_backup)
    if cmd == "restore" and len(args) in (1, 2) and args[0].endswith(".json.gz"):       # libraries of an old build, there or in a folder
        print("restored into", _daily_module().housekeep_libraries.restore(*args))
        return 0
    if cmd == "restore" and len(args) == 1:
        print("restored into", _archive_module().restore_archive(Path(args[0])))
        return 0
    if cmd == "report" and not args:
        return report(cfg)
    if cmd == "consent" and len(args) <= 1:
        if args:
            try:
                consent.record(cfg["root"], args[0])
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 2
            try:
                housekeep_task.keep(cfg["root"], time.time(), session=True, asked=True)
            except OSError as exc:
                print("housekeep: {}".format(exc), file=sys.stderr)
        told = consent.read(cfg["root"])
        print("housekeep: {}".format("the user answered: " + told["answer"] if told["answer"] else "no answer yet"))
        if not args and consent.unanswered(cfg["root"]):
            print(consent.question(cfg))
        return 0
    if cmd == "archive-to" and len(args) == 1:
        try:
            destination.mark(args[0])
        except (OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 2
        print("Marked. Set archive_root to this folder in .claude/housekeep.json: {}".format(args[0]))
        return 0
    if cmd in ("sweep-temp", "apply") and consent.read(cfg["root"])["answer"] != "clean":
        print("housekeep: REFUSED. The user has not agreed to any cleaning: python tools/housekeep.py consent", file=sys.stderr)
        return 1
    if cmd == "sweep-temp" and not args:
        res = sweep_temp(cfg)
        rows = res["rows"]
        print("toolkit temp dirs under {}: {} considered".format(res["temp"], sum(rows.values())))
        for k, v in rows.items():                     # every row prints, zeros included; they sum to the total
            print("  {:>6}  {}".format(v, k))
        for p in res["failed"]:
            print("  FAILED   " + p)
        return 1 if res["failed"] else 0
    if cmd in ("session", "hourly") and len(args) == 1:
        return session(cfg, Path(args[0]), hourly=cmd == "hourly")
    if cmd == "recycle" and args:                     # for shell callers (kb-guard's rotation): one line per path
        by_itself = args[0] == "--by-itself"          # a tool's own idea, not a person's request: it needs the yes
        args = args[by_itself:]
        if by_itself and not consent.may(cfg["root"], "temp"):
            for p in args:
                print("FAILED\t{}\tthe user has not agreed to cleaning (housekeep.py consent)".format(p))
            return 1
        refused = {p: recycle_refusal(cfg, p) for p in args}
        res = recycle([p for p in args if not refused[p]])
        for p in args:
            err = "refused: " + refused[p] if refused[p] else res[p]
            print("OK\t" + p if err is None else "FAILED\t{}\t{}".format(p, err))
        return 1 if any(refused.values()) or any(res.values()) else 0
    if cmd == "drive" and len(args) <= 1:        # the user wants to know what a drive holds
        return _daily_module().drive(cfg, args[0] if args else str(cfg["root"]))
    if cmd == "accept" and len(args) == 1:       # the user keeps this folder as it is: not brought up again until it grows
        try:
            print(_daily_module().accept(cfg, args[0]))
            return 0
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    if cmd == "announce" and not args:            # the session-start hook prints this BEFORE launching `session`
        line = _daily_module().announcement(cfg)
        if line:
            print(line)
        return 0
    only = None
    if "--only" in args:
        i = args.index("--only")
        only = set(args[i + 1].split(",")) if i + 1 < len(args) else set()
        del args[i:i + 2]
        if not only or only - set(CLASSES):
            print("--only takes: {}".format(",".join(CLASSES)), file=sys.stderr)
            return 2
    if cmd == "plan" and len(args) == 2 and args[0] == "-o":
        doc = plan(cfg, only=only)
        Path(args[1]).write_text(json.dumps(doc, indent=1), encoding="utf-8")
        print_coverage(doc)
        print_rows(doc["rows"], "plan", doc["actions"])
        print("{} action(s) written to {}".format(len(doc["actions"]), args[1]))
        return 0
    if cmd == "apply" and args:
        if len(args) != 1:
            print("usage: housekeep.py apply PLAN.json [--only CLASS,...]", file=sys.stderr)
            return 2
        return apply(json.loads(Path(args[0]).read_text(encoding="utf-8")), cfg, only)
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], cli=True))
