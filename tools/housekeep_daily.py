"""The daily housekeep run: started by a session, which announces it first, or by the hourly Windows task.

A session start: the hook asks `announcement()` -- a fast check that prints one line into the session BEFORE anything
starts -- and then `housekeep.py session` (background, no window, low priority) calls `run()`. Without a session it runs
only for a user who agreed to that (housekeep_task.py, user ruling 2026-12-29; it replaced "never unattended" of
2026-10-29), and the next session is told what it did. `run()` is time-boxed (daily_minutes),
at most once every daily_every_hours, skipped while a process in pause_while_running runs, and it APPLIES only when
the housekeep code matches approved_sha256; otherwise it only plans and writes REVIEW-NEEDED.md. Its summary is the
next session's start note. Policy: docs/RETENTION.md.

    python tools/housekeep.py announce      # the line the hook prints (empty when nothing is due)
    python tools/housekeep_daily.py --dry-run   # plan and report only, by hand
"""
import collections
import ctypes
import datetime
import hashlib
import importlib.util
import io
import json
import math
import os
import sqlite3
import uuid
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("housekeep", Path(__file__).with_name("housekeep.py"))
housekeep = sys.modules.get("housekeep") or importlib.util.module_from_spec(_spec)
if "housekeep" not in sys.modules:
    sys.modules["housekeep"] = housekeep
    _spec.loader.exec_module(housekeep)
_space_spec = importlib.util.spec_from_file_location("housekeep_space", Path(__file__).with_name("housekeep_space.py"))
housekeep_space = importlib.util.module_from_spec(_space_spec)
_space_spec.loader.exec_module(housekeep_space)
_builds_spec = importlib.util.spec_from_file_location("housekeep_builds", Path(__file__).with_name("housekeep_builds.py"))
housekeep_builds = importlib.util.module_from_spec(_builds_spec)
_builds_spec.loader.exec_module(housekeep_builds)
housekeep_libraries = housekeep_builds.housekeep_libraries
housekeep_libraries.open_to_read = housekeep_builds.open_to_read = lambda path: housekeep._archive_module().open_unrecorded(path)

# Every file lives under the CONFIG's root, never this module's: a test with its own config can never touch -- or
# trigger a run against -- the real install's state. last-plan.json is overwritten each run, never a series.
NAMES = {"LOG": "daily.log", "PLAN": "last-plan.json", "REVIEW": "REVIEW-NEEDED.md", "ALERTS": "alerts.txt",
         "SIZES": "agent-output-size.json", "BUILDS": "OLD-BUILDS.md", "STAMP": "last-daily.json", "PROGRESS": "daily-inventory.sqlite3"}


def f(cfg, name) -> Path:
    return Path(cfg["root"]) / ".claude" / "diag" / "housekeep" / NAMES[name]
GIB = 1024 ** 3
CODE_FILES = ("housekeep.py", "housekeep_archive.py", "housekeep_archive_policy.py", "housekeep_daily.py",
              "housekeep_backups.py", "housekeep_builds.py", "housekeep_delete.py", "housekeep_libraries.py", "housekeep_destination.py",
              "housekeep_space.py", "housekeep_consent.py",
              "housekeep_task.py", "housekeep_pace.py", "housekeep_reads.py", "modding_harness/housekeep_budget.py", "modding_harness/windows_recycle.py")


class DailyDeferred(RuntimeError):
    """The daily run must yield at the next safe boundary."""


class GameRunning(DailyDeferred):
    """A game runs. While planning, PlanningControl waits for its end; a run that applies its plan stops."""


class PlanningTimeLimit(DailyDeferred):
    """The plan ran out of its time budget; the next run gets more (see next_plan_minutes)."""


RETRY_AFTER_DEFERRAL_HOURS = 0.25       # then the next hourly start does it; a full hour here made that start come too early
WAIT_FOR_GAMES_S = 2 * 3600     # for all games of one run together: Windows ends the hourly task after 6 h (housekeep_task.py)
LOOK_FOR_GAMES_EVERY_S = 60     # while waiting; each look starts a (hidden) program beside the game
QUIET_AFTER_GAMES_S = 120       # a test closes one game and starts the next within a minute
PUBLISH_WITHIN_S = 600          # for writing a complete plan down, however long reading took
INCOMPLETE = "housekeep plan incomplete"


def last_stamp(cfg):
    try:
        stamp = json.loads(f(cfg, "STAMP").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return stamp if isinstance(stamp, dict) else {}


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _plan_setting(cfg, name):
    """A plan-budget setting, defaulted: a config built by hand (an older caller or a test) may lack the newer keys."""
    return cfg.get(name, housekeep.DEFAULTS[name])


def plan_budget(cfg, stamp):
    """Minutes for this run's plan. Every unit a cut-off plan finished is cached, but one unit (a large hash, a
    full scan of a big task tree) can need more than the default limit; without more time it would be cut off at
    the same point on every run and no plan would ever be published."""
    base, cap = _plan_setting(cfg, "daily_plan_minutes"), _plan_setting(cfg, "daily_plan_max_minutes")
    wanted = _number(stamp.get("next_plan_minutes")) or base
    return max(base, min(cap, wanted))


def next_budget(cfg, minutes, *, cut_off, needed_seconds=None):
    if cut_off:
        return min(_plan_setting(cfg, "daily_plan_max_minutes"), minutes * 2)
    if needed_seconds is not None:
        # Start the next run with what this plan needed plus room, so a slow install does not climb up again daily.
        return max(_plan_setting(cfg, "daily_plan_minutes"),
                   min(_plan_setting(cfg, "daily_plan_max_minutes"), math.ceil(needed_seconds / 60 * 1.5)))
    return minutes


class GameProbeUnavailable(RuntimeError):
    pass


def _running_elsewhere(names, proc=Path("/proc")) -> list:
    """Windows programs under Proton or Wine: their .exe is in the command line of a Linux process."""
    running = set()
    for path in proc.glob("[0-9]*/cmdline"):
        try:
            words = path.read_bytes().decode("utf-8", "replace").lower().split("\0")
        except OSError:
            continue
        running.update(re.split(r"[\\/]", word)[-1] for word in words)
    return [name for name in names if name.lower() in running]


#: A compiler that runs may be writing or reading any build folder.
COMPILERS = ["cl.exe", "clang-cl.exe", "link.exe", "lld-link.exe", "ninja.exe", "MSBuild.exe", "cmake.exe", "vcpkg.exe"]
if sys.platform != "win32":
    COMPILERS = ["cc", "cc1", "cc1plus", "gcc", "g++", "clang", "clang++", "ld", "ld.lld", "make", "ninja", "cmake", "vcpkg"]
QUEUED_LAUNCH = "a queued game launch"


def launch_coming() -> bool:
    """A game launch waits in the shared queue, or a live test has its turn. A game reads thousands of files while it starts, and
    one start took eight minutes instead of half a minute for that right after a search through all work folders (2026-12-31).
    What cannot be read is no launch: the look at the running games is still there."""
    try:
        spec = importlib.util.spec_from_file_location("housekeep_shared_claims", Path(__file__).with_name("shared_claims.py"))
        claims = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(claims)
        if claims.queue_status():
            return True
        ledger = claims.Ledger(claims._queue_ledger())
        slot = "active_live_test_owner"
        holder = ledger.value.get(slot) and ledger.details(slot) or {}
        if holder.get("pid"):
            return claims.process_alive(holder["pid"], holder.get("pid_start", ""))
        # Claimed by a session and not by a program: as long as it says that it is still at it.
        last = holder.get("last_activity") and claims.parse(holder["last_activity"])
        return bool(last) and (claims.now_utc() - last).total_seconds() < claims.QUIET_MINUTES * 60
    except Exception:                                       # noqa: BLE001 - another tool's file: nothing in it may stop housekeep
        return False


def running_games(names, *, strict=False):
    """Those of NAMES that run now, and QUEUED_LAUNCH when a game is about to start."""
    found = _running(names, strict=strict)
    return found or ([QUEUED_LAUNCH] if set(names) - set(COMPILERS) and launch_coming() else [])


def _running(names, *, strict=False):
    if not names:
        return []
    if sys.platform != "win32":
        return _running_elsewhere(names)
    # A failed process query never grants permission to start an action.
    try:
        running = {name.lower() for name in _windows_programs()}
    except OSError as exc:
        if strict:
            raise GameProbeUnavailable("game status could not be checked") from exc
        return list(names)
    return [name for name in names if name.lower() in running]


class _Program(ctypes.Structure):
    """PROCESSENTRY32W of tlhelp32.h."""
    _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("heap", ctypes.c_size_t),
                ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32), ("parent", ctypes.c_uint32), ("priority", ctypes.c_long),
                ("flags", ctypes.c_uint32), ("name", ctypes.c_wchar * 260)]


def _windows_programs() -> list:
    """The file names of all running programs; OSError when Windows does not say. Asked of Windows itself: tasklist writes its
    answer in thousands of pieces, each of them counts against the brake's 400 operations a second, and every question cost half
    a minute. One is asked every ten seconds, so planning was cut off at its time limit each time."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    for step in (kernel.Process32FirstW, kernel.Process32NextW):
        step.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Program)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    listing = kernel.CreateToolhelp32Snapshot(0x2, 0)                       # TH32CS_SNAPPROCESS
    if listing in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        found, program = [], _Program(size=ctypes.sizeof(_Program))
        more = kernel.Process32FirstW(listing, ctypes.byref(program))
        while more:
            found.append(program.name)
            more = kernel.Process32NextW(listing, ctypes.byref(program))
        if not found or ctypes.get_last_error() != 18:                      # ERROR_NO_MORE_FILES: the list is complete
            raise ctypes.WinError(ctypes.get_last_error())
        return found
    finally:
        kernel.CloseHandle(listing)


def game_check(cfg):
    """A function that raises DailyDeferred once a game runs. It is called at every folder, from several threads, and asks
    Windows at most every ten seconds."""
    names, lock = cfg["pause_while_running"], threading.Lock()
    state = {"next": float("-inf"), "why": "", "unanswered": 0}

    def check():
        with lock:
            if not state["why"] and time.monotonic() >= state["next"]:
                try:
                    games = running_games(names, strict=True)
                    state["why"] = "game or VR runtime running: " + ", ".join(games) if games else ""
                    state["unanswered"] = 0
                except GameProbeUnavailable as exc:         # one slow answer in an hour is no game
                    state["unanswered"] += 1
                    state["why"] = str(exc) if state["unanswered"] >= 3 else ""
                state["next"] = time.monotonic() + 10
        if state["why"]:
            raise DailyDeferred(state["why"])
    return check


def atomic_text(path, text):
    part = path.with_name(".{}-{}.tmp".format(path.name, uuid.uuid4().hex))
    try:
        with part.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        housekeep_space._replace(part, path)
    finally:
        part.unlink(missing_ok=True)


class PlanningControl:
    """Persist inventory hints after complete units. The apply pass never sees these hints."""

    def __init__(self, cfg, sha, *, dry=False, minutes=None):
        self.games = [] if dry else cfg.get("pause_while_running", housekeep.DEFAULTS["pause_while_running"])
        self.root = None if dry else cfg["root"]
        self.cfg, self.code = cfg, sha
        if minutes is None:
            minutes = _plan_setting(cfg, "daily_plan_minutes")
        self.minutes = minutes
        self.started = time.monotonic()
        self.deadline = self.started + minutes * 60
        self.next_probe = 0
        self.unanswered = 0
        self.reason = ""
        self.game = False       # REASON is a game, and not something else
        self.waited = 0.0       # seconds, for games; they are no planning time
        self.working = 0        # how deep in unit(): a file or a folder may be open
        self.scope = hashlib.sha256((sha + "\0" + json.dumps(cfg, sort_keys=True, default=str)).encode()).hexdigest()
        self.path = None if dry else f(cfg, "PROGRESS")
        self.cache = None
        self.saved = self.reused = 0
        self.phase_name = "preflight"
        self.phase_start = time.monotonic()
        self.timings = []

    def phase(self, name):
        now = time.monotonic()
        self.timings.append((self.phase_name, now - self.phase_start))
        self.phase_name = name
        self.phase_start = now
        self.rest()

    def timing_note(self):
        entries = self.timings + [(self.phase_name, time.monotonic() - self.phase_start)]
        waited = ["waited {:.0f} min for games".format(self.waited / 60)] if self.waited else []
        return ", ".join(["{} {:.1f}s".format(phase, seconds) for phase, seconds in entries] + waited)

    def spent(self):
        """Seconds this run has planned, without the waiting."""
        return time.monotonic() - self.started - self.waited

    def pause(self, *, force=False):
        """Why to stop, or "". FORCE asks Windows now and is used before anything is written, moved or deleted: there one
        unanswered question stops the run. While planning only reads, one slow answer in an hour is no game."""
        if self.root is not None and not self.reason and (force or time.monotonic() >= self.next_probe):
            try:
                games = running_games(self.games, strict=True)
                self.reason = self.outdated()
                if games and not self.reason:
                    self.reason, self.game = "game or VR runtime running: " + ", ".join(games), True
                self.unanswered = 0
            except GameProbeUnavailable as exc:
                self.unanswered += 1
                if force or self.unanswered >= 3:
                    self.reason = str(exc)
            self.next_probe = time.monotonic() + 10
        return self.reason

    def outdated(self):
        """Why this run must not go on as it started, or "": what the user or an update changed since then."""
        if not housekeep.consent.may_look(self.root):
            return "the user switched housekeep off"
        why = housekeep.settings_changed(self.cfg)
        try:
            return why or ("" if code_sha256() == self.code else "housekeep was updated while it ran")
        except OSError as exc:                              # an update that is being copied right now
            return "housekeep's own files cannot be read ({})".format(exc)

    def complete(self):
        """Everything is read. The time limit is for reading: from here on only a game, "off", or a change of the settings or the
        code stops the run. A complete plan was thrown away for being two seconds late (2026-12-31)."""
        self.deadline = max(self.deadline, time.monotonic() + PUBLISH_WITHIN_S)

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise PlanningTimeLimit("planning time limit reached")
        return remaining

    def check(self, *, force=False):
        self.remaining()
        reason = self.pause(force=force)
        if reason:
            self.remaining()  # a game probe cut short by the end of the budget is a cut-off, not a game
            raise (GameRunning if self.game else DailyDeferred)(reason)
        self.remaining()

    def rest(self, *, force=False):
        """check(), at a place where no file and no folder is open: there a game is waited for and planning goes on. Starting
        over cost up to an hour each time, and on a day with many tests no plan was ever finished (2026-12-30)."""
        try:
            self.check(force=force)
        except GameRunning:
            if self.working:
                raise                       # unit() closes what is open first
            self.wait_for_games()

    def unit(self, work):
        """WORK(), done over from its start when a game cuts it off: an open folder cannot be renamed and an open file not
        replaced, so nothing stays open for the length of a game."""
        self.rest()
        while True:
            self.working += 1
            try:
                return work()
            except GameRunning:
                if self.working > 1:
                    raise
            finally:
                self.working -= 1
            self.wait_for_games()

    def wait_for_games(self):
        """Return once no game has run for a while. The plan may be hours old then: apply looks at everything again anyway."""
        if self.cache is not None:
            self.cache.commit()                             # Windows may be shut down while the game runs
        quiet, mark = 0.0, time.monotonic()

        def not_planning():
            nonlocal mark
            passed, mark = time.monotonic() - mark, time.monotonic()
            self.waited += passed
            self.deadline += passed
            self.phase_start += passed
        while quiet < QUIET_AFTER_GAMES_S:
            if self.waited >= WAIT_FOR_GAMES_S:
                raise GameRunning(self.reason)
            time.sleep(LOOK_FOR_GAMES_EVERY_S)
            not_planning()                                  # before the question, whose own time limit is the plan's
            outdated = self.outdated()
            if outdated:
                self.reason, self.game = outdated, False
                raise DailyDeferred(outdated)
            try:
                games = running_games(self.games, strict=True)
            except GameProbeUnavailable:
                games = ["unknown"]                         # no answer is no sign that the game ended
            not_planning()
            quiet = 0.0 if games else quiet + LOOK_FOR_GAMES_EVERY_S        # looks count, not the clock: the PC may have slept
        self.reason, self.game, self.unanswered = "", False, 0
        self.next_probe = time.monotonic() + 10

    def __enter__(self):
        self.check(force=True)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=1)
            try:
                with db:
                    db.execute("CREATE TABLE IF NOT EXISTS scope (value TEXT)")
                    db.execute("CREATE TABLE IF NOT EXISTS inventory (kind TEXT, path TEXT, identity TEXT, "
                               "result TEXT, PRIMARY KEY (kind, path))")
                    if db.execute("SELECT value FROM scope").fetchone() != (self.scope,):
                        db.execute("DELETE FROM inventory")
                        db.execute("DELETE FROM scope")
                        db.execute("INSERT INTO scope VALUES (?)", (self.scope,))
            except BaseException:
                db.close()
                raise
            self.cache = db
        return self

    def __exit__(self, exc_type, *_):
        if self.cache is not None:
            try:
                if exc_type is None or issubclass(exc_type, DailyDeferred):
                    self.cache.commit()
            finally:
                self.cache.close()

    def finish(self):
        if self.cache is not None:
            with self.cache:
                self.cache.execute("DELETE FROM inventory")

    @staticmethod
    def identity(path):
        st = path.stat()
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def remember(self, kind, path, identity, collect, *, validate=None):
        return self.unit(lambda: self._remember(kind, path, identity, collect, validate))

    def _remember(self, kind, path, identity, collect, validate):
        if self.cache is None:
            return collect()
        key = os.path.normcase(os.path.abspath(path))
        identity = json.dumps(identity)
        row = self.cache.execute("SELECT result FROM inventory WHERE kind=? AND path=? AND identity=?",
                                 (kind, key, identity)).fetchone()
        if row is not None:
            try:
                result = json.loads(row[0])
            except (TypeError, ValueError):
                result = None
            if result is not None and (validate is None or validate(result)):
                self.reused += 1
                return result
        result = collect()
        if result is None:
            return None  # An unreadable directory supplies no durable inventory.
        self.cache.execute("INSERT OR REPLACE INTO inventory VALUES (?, ?, ?, ?)",
                           (kind, key, identity, json.dumps(result)))
        self.saved += 1
        if self.saved % 32 == 0:
            self.cache.commit()
        return result

    def hash_file(self, path, collect):
        return self.unit(lambda: self._hash_file(path, collect))

    def _hash_file(self, path, collect):
        # Metadata is only a cache key here. No saved hash can replace a proof before mutation.
        before = self.identity(path)

        def prove():
            result = collect()
            if self.identity(path) != before:
                raise OSError("file changed while being inventoried: {}".format(path))
            return result

        return self.remember("hash", path, before, prove)

    def live_listing(self, directory, scan, validate):
        return self.unit(lambda: self._live_listing(directory, scan, validate))

    def _live_listing(self, directory, scan, validate):
        try:
            stamp = self.identity(directory)
        except OSError:
            return None

        def complete():
            listing = scan()
            try:
                unchanged = self.identity(directory) == stamp
            except OSError:
                unchanged = False
            if not unchanged:
                raise DailyDeferred("live directory changed while being listed: {}".format(directory))
            if not validate(listing):
                raise ValueError("invalid live directory listing")
            return listing

        return self.remember("live-listing", directory, stamp, complete, validate=validate)

    def directory(self, directory, entries, scan):
        # A live reference index is a size hint. Even a changed size here cannot authorize a cleanup action.
        names = sorted(entries)
        stamp = self.identity(directory)
        for offset in range(0, len(names), 256):
            batch = names[offset:offset + 256]
            membership = hashlib.sha256(json.dumps(batch).encode()).hexdigest()
            for size, name in self.remember("live-directory-{}".format(offset), directory, (stamp, membership),
                                            lambda: scan(batch)):
                if name not in entries:
                    raise ValueError("cached reference is outside the current directory listing")
                yield size, name


def low_priority():
    if sys.platform == "win32":                       # idle CPU class + background I/O mode for this process
        # The pseudo-handle is -1 as a pointer: with ctypes' default int it arrives invalid and the call does nothing
        # (MEASURED 2026-11-02: error 6, the class unchanged, while the announcement promised low priority).
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
        me = k.GetCurrentProcess()
        k.SetPriorityClass(me, 0x00100000)            # background I/O first: MEASURED, it resets the class to normal
        k.SetPriorityClass(me, 0x00000040)            # idle CPU class


def log(cfg, text):
    p = f(cfg, "LOG")
    p.parent.mkdir(parents=True, exist_ok=True)
    # These are action/refusal receipts. A line-count limit cannot prove them obsolete.
    with p.open('a', encoding='utf-8') as stream:
        stream.write(text.rstrip('\n')+'\n')


def code_sha256() -> str:
    """One fingerprint over every file whose logic decides what gets removed or archived."""
    d = hashlib.sha256()
    here = Path(__file__).resolve().parent
    for name in CODE_FILES:
        d.update(name.encode() + b"\0" + (here / name).read_bytes())
    return d.hexdigest()


def approved(cfg) -> bool:
    return bool(cfg["approved_sha256"]) and cfg["approved_sha256"] == code_sha256()


def builds_approved(cfg) -> bool:
    """May this version clean old builds: approved as a whole, or for them alone."""
    return approved(cfg) or bool(cfg.get("approved_builds_sha256")) and cfg["approved_builds_sha256"] == code_sha256()


def due(cfg, now=None) -> str:
    """'' when a run should start now; otherwise why not. Cheap: no planning, no hashing of agent output."""
    now = time.time() if now is None else now
    if not cfg["daily_enabled"]:
        return "daily run disabled"
    stamp = last_stamp(cfg)
    last = _number(stamp.get("finished", stamp.get("started", 0))) or 0
    hours = cfg["daily_every_hours"]
    if stamp.get("outcome") == "paused":
        hours = min(hours, RETRY_AFTER_DEFERRAL_HOURS)  # a run that yielded finishes its work soon, not tomorrow
    if now - last < hours * 3600:
        return "ran {:.1f} h ago".format((now - last) / 3600)
    games = running_games(cfg["pause_while_running"])
    if games:
        return "waiting: {} running".format(", ".join(games))
    return ""


def announcement(cfg, now=None) -> str:
    """The line the session-start hook prints BEFORE the run starts, so nobody is blindsided. Empty = nothing runs. Until the
    user has answered, it is the question, at every session start and also while a game runs."""
    ask = housekeep.consent.question(cfg) + "\n" if housekeep.consent.unanswered(cfg["root"]) else ""
    if not housekeep.consent.may_look(cfg["root"]) or due(cfg, now):
        return ask
    if housekeep.consent.read(cfg["root"])["answer"] == "report":
        return "HOUSEKEEP: measuring now, in the background. It changes nothing (the user chose \"only tell me\")."
    return ask + _starting(cfg)


def _starting(cfg) -> str:
    if not approved(cfg):
        return ("HOUSEKEEP: housekeep's code changed since you approved it, so today's run only PLANS (nothing is "
                "removed or archived). When it finishes, review {} and approve it.".format(f(cfg, "REVIEW")))
    return ("HOUSEKEEP: today's cleanup (toolkit housekeep, approved version {}) starts now in the background -- low "
            "priority, no windows; no new step starts after {} min (one already running finishes). It archives finished work "
            "to {} ({}) and applies a plan made just now by the code version you approved (you approved the code, not this list); "
            "nothing in use, no saves.{} Summary at the next session start; log: {}.".format(
                cfg["approved_sha256"][:8], cfg["daily_minutes"], cfg["archive_root"],
                "the original is deleted once the zip was compared" if cfg["after_archive"] == "delete" else
                "the original goes to the Recycle Bin",
                " It also deletes, permanently, what compilers make again from builds not in use (builds.mode is \"delete\")."
                if build_mode(cfg) == "delete" and cfg["builds"] else "", f(cfg, "LOG")))


def write_review(cfg, doc, sha):
    """The list a person reads before unreviewed code may apply: per folder and per extension."""
    by_task, by_ext = collections.Counter(), collections.Counter()
    for a in doc["actions"]:
        by_task[(a["class"], a.get("task") or a["path"])] += a["bytes"]
        by_ext[Path(a["path"]).suffix.lower() or "(folder)"] += a["bytes"]
    lines = ["# housekeep: review needed", "",
             "housekeep code ({}) changed since the last approved version, so the daily run planned "
             "only.".format(", ".join(CODE_FILES)),
             "Code sha256: `{}`. Approve by setting `approved_sha256` to it in `.claude/housekeep.json`.".format(sha),
             "Old builds that could go are listed in `{}`.".format(f(cfg, "BUILDS")),
             "Plan: `{}` -- {} action(s), {:.2f} GiB.".format(f(cfg, "PLAN"), len(doc["actions"]),
                                                             sum(a["bytes"] for a in doc["actions"]) / GIB),
             "", "## By folder", ""]
    lines += ["- {:.2f} GiB  {}  {}".format(b / GIB, c, t) for (c, t), b in by_task.most_common()]
    lines += ["", "## By extension", ""]
    lines += ["- {:.2f} GiB  {}".format(b / GIB, e) for e, b in by_ext.most_common()]
    held = doc.get("coverage", {}).get("held", [])
    if held:
        lines += ["", "## Held targets", "", "Their byte sizes are unknown and excluded from totals.", ""]
        lines += ["- {} ({})".format(item["path"], item["reason"]) for item in held]
    atomic_text(f(cfg, "REVIEW"), "\n".join(lines) + "\n")


def write_alerts(doc, cfg):
    """Same-day signals for the session note: agent output grew past growth_warn_gib since the last run, or a pinned
    (.housekeep-keep) folder is big. Rewritten every run, so a quiet day leaves an empty file."""
    lines = []
    total = doc.get("agent_total")
    held = doc.get("coverage", {}).get("held", [])
    if held:
        lines.append("cleanup inventory holds {} target(s); their sizes are unknown and excluded -- see {}".format(
            len(held), f(cfg, "PLAN")))
        total = None  # Partial totals cannot replace a complete growth baseline.
    try:
        prev = json.loads(f(cfg, "SIZES").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    if total is not None:
        if prev.get("total") is not None and total - prev["total"] > cfg["growth_warn_gib"] * GIB:
            lines.append("agent output grew {:.1f} GiB in logical file bytes since {} (now {:.1f} GiB; hard links included, not allocated drive growth) -- see {}".format(
                (total - prev["total"]) / GIB, prev.get("date", "the last run"), total / GIB, f(cfg, "LOG")))
        f(cfg, "SIZES").write_text(json.dumps({"total": total, "measurement": "logical_file_bytes_including_hardlinks", "date": datetime.datetime.now().isoformat(timespec="minutes")}),
                         encoding="utf-8")
    for p, b in doc.get("large_pins", []):
        lines.append("pinned (.housekeep-keep) {:.1f} GiB: {} -- archive it or say why in its README".format(b / GIB, p))
    f(cfg, "ALERTS").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def keep_alerts_with_incomplete_plan(cfg, note):
    """A deferred plan writes no fresh alerts. Rewrite the earlier ones with a note saying the plan is incomplete, so
    they stay in the session note (it drops a file older than 36 h) and nobody reads silence as all clear."""
    path = f(cfg, "ALERTS")
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith(INCOMPLETE)]
    except OSError:
        lines = []
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_text(path, "\n".join(lines + [note]) + "\n")


def run(cfg, dry=False, now=None) -> str:
    """Build a complete plan within its own budget, then check before starting a separate apply budget."""
    now = time.time() if now is None else now
    stamp = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
    f(cfg, "STAMP").parent.mkdir(parents=True, exist_ok=True)
    low_priority()
    sha = code_sha256()
    clean = housekeep.consent.read(cfg["root"])["answer"] == "clean"       # else: only tell me
    ok = approved(cfg) or not clean
    buf = io.StringIO()
    previous = last_stamp(cfg)
    minutes = plan_budget(cfg, previous)
    control = PlanningControl(cfg, sha, dry=dry, minutes=minutes)
    next_minutes = minutes
    cut_off = False
    # Planning seconds already spent on the plan this run continues. A resumed run reuses saved work and needs
    # little time, but the next complete plan starts from nothing, so the budget is learned from the whole chain.
    chain_seconds = (_number(previous.get("incomplete_plan_seconds")) or 0) if previous.get("incomplete_since") else 0
    outcome = "failed"
    doc = None
    done = None
    started = time.monotonic()
    try:
        with redirect_stdout(buf):
            token = housekeep.daily_planning.set(control)
            try:
                with control:
                    try:
                        complete = housekeep.plan(cfg)
                    except OSError as exc:
                        if not control.waited or isinstance(exc, housekeep.ProtectionUnavailable):
                            raise
                        # listed before a game and gone after it: the next run lists it anew, in an hour and not tomorrow
                        raise DailyDeferred("a file changed during the wait for a game ({})".format(exc)) from exc
                    control.complete()
                    control.phase("publish plan")
                    housekeep.print_coverage(complete)
                    housekeep.print_rows(complete["rows"], "plan", complete["actions"])
                    encoded = json.dumps(complete, indent=1)
                    control.rest(force=True)
                    atomic_text(f(cfg, "PLAN"), encoded)
                    doc = complete
                    next_minutes = next_budget(cfg, minutes, cut_off=False,
                                               needed_seconds=chain_seconds + control.spent())
                    control.finish()
                    # Publication is complete. The next phase uses its own apply deadline.
                    control.timings.append((control.phase_name, time.monotonic() - control.phase_start))
                    control.phase_name = "review and apply"
                    control.phase_start = time.monotonic()
            finally:
                housekeep.daily_planning.reset(token)
            if not ok:
                write_review(cfg, doc, sha)
            elif clean and not dry and doc["actions"]:
                reason = control.pause(force=True)
                if reason:
                    raise DailyDeferred(reason)
                housekeep.BIN_HELD.clear()
                done = housekeep.apply(doc, cfg, deadline=time.time() + cfg["daily_minutes"] * 60,
                                       summary=True, pause=control.pause)
        if not ok:
            summary = "today's run only PLANNED ({} actions, {:.1f} GiB) because the code changed; review {}".format(
                len(doc["actions"]), sum(a["bytes"] for a in doc["actions"]) / GIB, f(cfg, "REVIEW"))
        elif dry or done is None:
            summary = "today's run planned {} action(s), {:.1f} GiB{}".format(
                len(doc["actions"]), sum(a["bytes"] for a in doc["actions"]) / GIB, " (dry run)" if dry else "")
        else:
            summary = "today's run ({}): {:.2f} GiB done; {} refused/failed; {} left for the next run".format(
                stamp, done["gib"], done["failed"], done["deferred"])
            if done.get("paused"):
                summary += " (apply paused because {})".format(done["paused"])
            for root, why in housekeep.held_by_drive(housekeep.BIN_HELD).items():   # one line per held drive
                summary += "; cleanup held because the Recycle Bin on {} {}".format(root, why)
        outcome = "paused" if done and done.get("paused") else "completed"
    except DailyDeferred as exc:
        outcome = "paused"
        if doc is None:
            cut_off = isinstance(exc, PlanningTimeLimit)
            chain_seconds += control.spent()
            if cut_off:
                next_minutes = next_budget(cfg, minutes, cut_off=True)
            if dry:
                summary = "planning stopped during {} because {} (dry run; nothing scheduled)".format(
                    control.phase_name, exc)
            else:
                summary = "planning deferred during {} because {}; previous plan retained; next attempt within about " \
                          "an hour with {:g} min".format(control.phase_name, exc, next_minutes)
        else:
            summary = "apply deferred because {}; complete plan retained".format(exc)
    except Exception as exc:
        log(cfg, "{} FAILED ({}: {})".format(stamp, type(exc).__name__, exc))
        raise
    finally:
        if not dry:
            record = {"started": now, "finished": time.time(), "outcome": outcome,
                      "plan_minutes": minutes, "next_plan_minutes": next_minutes}
            if doc is None and outcome == "paused":
                record["incomplete_since"] = _number(previous.get("incomplete_since")) or now
                record["incomplete_plan_seconds"] = chain_seconds
            atomic_text(f(cfg, "STAMP"), json.dumps(record))
    if doc is not None and not dry:
        write_alerts(doc, cfg)
    elif not dry and outcome == "paused":
        note = "{} since {}: it stopped during {}; the previous complete plan is kept".format(
            INCOMPLETE, datetime.datetime.fromtimestamp(_number(previous.get("incomplete_since")) or now)
            .strftime("%Y-%m-%d %H:%M"), control.phase_name)
        if cut_off and minutes >= _plan_setting(cfg, "daily_plan_max_minutes") and control.saved == 0:
            # At the cap and no unit finished: one unit needs more than the cap, so retrying cannot help.
            note += ("; it cannot finish within daily_plan_max_minutes ({:g}): raise it in "
                     ".claude/housekeep.json".format(_plan_setting(cfg, "daily_plan_max_minutes")))
        keep_alerts_with_incomplete_plan(cfg, note)
    log(cfg, "{} {} ({:.1f}s, inventory units saved {}, reused {})\nStages: {}\n{}".format(
        stamp, summary, time.monotonic() - started, control.saved, control.reused, control.timing_note(), buf.getvalue()))
    return "housekeep: " + summary + " -- " + str(f(cfg, "LOG"))


def build_settings(cfg) -> dict:
    """`builds` from the config, checked: a setting that cannot be meant is refused, not guessed at."""
    given = cfg["builds"]
    if not isinstance(given, dict) or set(given) - set(housekeep_builds.DEFAULTS):
        raise ValueError("builds takes only {}".format(", ".join(sorted(housekeep_builds.DEFAULTS))))
    out = dict(housekeep_builds.DEFAULTS, **given)
    if out["mode"] not in ("off", "report", "delete"):
        raise ValueError('builds.mode is "off", "report" or "delete"')
    if out["libraries"] not in ("report", "delete"):
        raise ValueError('builds.libraries is "report" or "delete"')
    for name in ("roots", "installed", "no_builds_in"):
        if not isinstance(out[name], list) or any(not isinstance(p, str) or not p for p in out[name]):
            raise ValueError("builds.{} must be a list of folders".format(name))
    for name, least in (("keep_newest", 1), ("idle_hours", 1), ("newest_idle_hours", 1)):
        if isinstance(out[name], bool) or not isinstance(out[name], (int, float)) or not out[name] >= least:
            raise ValueError("builds.{} must be a number of at least {}".format(name, least))
    if "low_space_idle_hours" not in given:                 # a shorter time of one's own came before this setting
        out["low_space_idle_hours"] = min(out["low_space_idle_hours"], out["idle_hours"])
    low = out["low_space_idle_hours"]
    if isinstance(low, bool) or not isinstance(low, (int, float)) or not 1 <= low <= out["idle_hours"]:
        raise ValueError("builds.low_space_idle_hours must be a number from 1 to idle_hours")
    out["roots"] = [str(housekeep._abs(cfg, p)) for p in out["roots"]]
    for root in out["roots"]:
        real = Path(os.path.realpath(root))
        too_wide = {Path(real.anchor), Path(os.path.realpath(Path.home())), Path(os.path.realpath(cfg["root"]))}
        if any(real == wide or real in wide.parents for wide in too_wide) or any(
                str(path).replace("/", "\\").startswith("\\\\") for path in (root, real)):     # typed, or behind a drive letter
            raise ValueError("builds.roots takes folders where builds are made, not {}: a drive, a home folder, the install "
                             "itself and a network share are too wide or too far".format(root))
    out["no_builds_in"] = [str(housekeep._abs(cfg, p)) for p in out["no_builds_in"]]
    out["installed"] = [str(housekeep._abs(cfg, p)) for p in out["installed"]] or \
        [str(housekeep._abs(cfg, p) / "SKSE" / "Plugins") for p in cfg["live_roots"]]
    return out


def build_mode(cfg) -> str:
    return housekeep.consent.build_mode(cfg)


def free_and_goal(cfg, path):
    """(free bytes, bytes that should be free) on the drive of PATH. The user's own `free_goal_gib` counts instead of the worked out
    one; `free_floor_gib` stays the least either way."""
    usage = shutil.disk_usage(path)
    own, floor = _number(cfg.get("free_goal_gib")), _number(cfg.get("free_floor_gib")) or 0
    aim = own * GIB if own else housekeep_space.goal(usage.total, housekeep_space.system_files(os.path.splitdrive(str(path))[0]),
                                                     housekeep_space.largest_build(_diag(cfg), path))
    return usage.free, max(aim, floor * GIB)


def short_of_space(cfg):
    """short(root): the drive of ROOT has less free than it should. Asked again before each build, so it ends as soon as there is
    room. Before the user agreed to a goal, "short" is what they knew then: no more free than Windows' own files take."""
    agreed = housekeep.consent.may(cfg["root"], "space")

    def short(root):
        try:
            if agreed:
                free, aim = free_and_goal(cfg, root)
                return free < aim
            reserve = housekeep_space.system_files(os.path.splitdrive(root)[0])
            return 0 < reserve and shutil.disk_usage(root).free <= reserve
        except OSError:
            return False
    return short


NO_ROOM = ": one of the newest: less is free than Windows and the largest build need, or than your minimum"


def out_of_room(cfg):
    """out(root): the drive of ROOT has no room left for what Windows may take and the largest build seen there, or less than the user's
    floor. Only then do a project's newest builds go as well. Below the goal alone they stay: a large drive can miss that for good, and
    somebody would wait for a whole compile every day to gain little (user, 2027-01-01)."""
    def out(root):
        try:
            free, aim = free_and_goal(cfg, root)
            need = housekeep_space.system_files(os.path.splitdrive(root)[0]) + housekeep_space.largest_build(_diag(cfg), root)
            return free < min(aim, max(need, (_number(cfg.get("free_floor_gib")) or 0) * GIB))
        except OSError:
            return False
    return out


def idle_hours_by_drive(settings, short):
    """hours(root): how long a build below ROOT must be idle. At a busy pace of builds a drive fills up in days, so an old build
    goes sooner while SHORT(root) (user, 2026-12-29)."""
    return lambda root: settings["low_space_idle_hours"] if short(root) else settings["idle_hours"]


def builds_due(cfg) -> bool:
    """Whether an hourly start should look at old builds on its own: a day's builds can fill a drive, and the daily run is up to
    20 hours away. Only where it may delete; the list itself is a matter of the daily run. The list's age is the clock."""
    if not cfg["daily_enabled"] or build_mode(cfg) != "delete" or not builds_approved(cfg):
        return False
    now, record = time.time(), f(cfg, "BUILDS").with_suffix(".json")
    try:
        age, last = now - record.stat().st_mtime, json.loads(record.read_text(encoding="utf-8"))
        since = last["since"] if last["by"] == code_sha256() and not last.get("nothing") else {}
        since = {root: at for root, at in since.items() if last["is"].get(root) == housekeep_space.identity(root) != ""}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False                                        # the daily run lists them first
    if 0 <= age < 50 * 60:
        return False
    for root in build_settings(cfg)["roots"]:
        if housekeep_builds.is_there(root) and (_number(since.get(root)) is None or now - since[root] < cfg["daily_every_hours"] * 3600):
            return False
    return not running_games(COMPILERS)


def builds_unlisted(cfg) -> bool:
    """A version nobody approved yet has made no list of old builds, and could: the folders have been looked at."""
    if not cfg["daily_enabled"] or build_mode(cfg) != "delete" or builds_approved(cfg) or \
            not cfg["builds"].get("roots") or housekeep_space.last_look(_diag(cfg)) is None:
        return False
    try:
        return json.loads(f(cfg, "BUILDS").with_suffix(".json").read_text(encoding="utf-8"))["by"] != code_sha256()
    except (OSError, ValueError, KeyError, TypeError):
        return True


def clean_builds(cfg, dry=False) -> str:
    """Old builds lose what CMake and vcpkg make again (housekeep_builds.py) -> one line for the session, or "". It deletes
    only with this code approved AND builds.mode "delete"; otherwise it only writes the list, OLD-BUILDS.md. Housekeep's own
    Forever rules (Guard) are asked about every file."""
    outdated = "" if dry else housekeep.settings_changed(cfg)
    if outdated:                                            # the plan before this may have waited for hours
        raise DailyDeferred(outdated)
    settings = dict(build_settings(cfg), mode=build_mode(cfg))
    if settings["mode"] == "off" or not settings["roots"]:
        return ""
    short = short_of_space(cfg)
    settings["hours"] = hours = idle_hours_by_drive(settings, short)
    if housekeep.consent.may(cfg["root"], "space"):
        settings["short"] = out_of_room(cfg)                # asked about the newest builds only
    else:
        settings["libraries"] = "report"
    shown_hours = min((hours(root) for root in settings["roots"] if os.path.isdir(root)), default=settings["idle_hours"])
    low_priority()
    guard, tokens = housekeep.Guard(cfg), housekeep.live_state_tokens(cfg)
    roots = sorted((Path(os.path.realpath(root)) for root in settings["roots"]), key=lambda root: len(root.parts))

    game, minutes = game_check(cfg), 2 * _look_minutes(cfg)
    limit, code = {"search": time.monotonic() + minutes * 60}, code_sha256()

    def check():
        game()
        if not dry and "end" not in limit and time.monotonic() > limit["search"]:
            raise DailyDeferred("the search for old builds took more than {:g} minutes".format(minutes))

    def protected(path):
        check()
        path = Path(path)
        if path.is_dir() and housekeep.names_build(tokens, path, next((r for r in roots if r == path or r in path.parents), path)):
            return "named in the Live state block"
        return guard.why_protected(path)

    def busy():
        """Why the whole run ends, once and for all: the first reason stays, also for the part after this one."""
        limit["ended"] = limit.get("ended") or reason_to_end()
        return limit["ended"]

    def reason_to_end():
        # Its first question comes when the second look is over and the first build is about to go: the time starts here.
        end = limit.setdefault("end", time.monotonic() + cfg["daily_minutes"] * 60)
        if not housekeep.consent.may(cfg["root"], "builds"):
            return "the user switched cleaning off"
        if "short" in settings and not housekeep.consent.may(cfg["root"], "space"):
            return "the user no longer agrees to the goal for free space"
        outdated = housekeep.settings_changed(cfg) or ("" if code_sha256() == code else "housekeep was updated while it ran")
        if outdated:
            limit["gave way"] = outdated
            return outdated
        running = running_games([*cfg["pause_while_running"], *COMPILERS])
        limit["gave way"] = "{} is running".format(", ".join(running)) if running else ""
        return limit["gave way"] or ("the time for today is up" if time.monotonic() > end else "")

    def size(rows):
        return "{:.1f} GiB".format(sum(row["bytes"] for row in rows) / GIB)

    def record(row, deleted):
        log(cfg, "build {}: {} file(s) deleted\n{}".format(row["path"], len(deleted), "\n".join(deleted)))
        sizes, gone = {row_file[0]: row_file[1] for row_file in row["files"]}, set(deleted)
        try:
            housekeep_space.freed(_diag(cfg), row["path"], sum(size for path, size in sizes.items() if path in gone))
        except OSError:
            pass                                            # only a number for the message; the next look has it right
    now = time.time()
    listed = settings["roots"]
    places = None                                           # a command of the user searches now
    if not dry:
        seen = housekeep_space.last_look(_diag(cfg))
        if seen is None:
            return "old builds are listed once the first look at the work folders is done"
        places = housekeep_builds.among(seen["cmake"], seen["vcpkg"], settings["roots"])
        listed = [root for root in listed if housekeep_space._key(root) in seen["roots"]]       # what nobody looked at is not shown
    doc = housekeep_builds.plan(settings, protected, now, check, places=places)
    if not dry:
        housekeep_space.note_builds(_diag(cfg), {row["path"]: row["size"] for row in [*doc["clean"], *doc["libraries"], *doc["kept"]] if row.get("size")})
    record_file = f(cfg, "BUILDS").with_suffix(".json")
    try:
        last = json.loads(record_file.read_text(encoding="utf-8"))
        last = last if last.get("by") == code_sha256() else {}                          # another version's list is not this one's
        shown = [root for root in last.get("listed", []) if last.get("is", {}).get(root) == housekeep_space.identity(root) != ""]
        since = {root: at for root, at in last.get("since", {}).items() if root in shown}
    except (OSError, ValueError, AttributeError, TypeError):
        shown, since = [], {}
    allowed = settings["mode"] == "delete" and builds_approved(cfg)
    ask = "" if allowed or settings["mode"] != "delete" else " To let this version clean old builds, put {} into approved_builds_sha256 in " \
        ".claude/housekeep.json; the rest of housekeep keeps waiting for approved_sha256.".format(code_sha256())
    # A folder named since then, or new code, is listed first. One that is not there now holds no build and nothing up.
    there = [root for root in settings["roots"] if housekeep_builds.is_there(root)]
    act, unseen = allowed and not dry and set(there) <= set(shown), [root for root in there if root not in listed]
    f(cfg, "BUILDS").parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Old builds", "", "Files that CMake and vcpkg make again: all of them from older builds, and from the newest {} of a project only what "
             "vcpkg built its libraries with; not used for {:g} hours (the newest: {:g}), and not needed by anything "
             "(tools/housekeep_builds.py). When space runs out, the newest go like an old build, after at least {:g} hours.".format(
                 settings["keep_newest"], shown_hours, settings["idle_hours"], settings["newest_idle_hours"]),
             "Made {} by housekeep code {}.".format(datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M"), code_sha256()[:12]),
             "", "## Can go ({})".format(size(doc["clean"])), ""]
    lines += ["- {}  {}{}".format(size([row]), row["path"], ": one of the newest, only vcpkg's workshop" if row.get("newest") else
                                   NO_ROOM if row.get("spare") else "")
              for row in sorted(doc["clean"], key=lambda r: -r["bytes"])]
    lines += ["", "## Libraries of old builds ({})".format(size(doc["libraries"])), "",
              "What vcpkg installed for them. They go only if vcpkg's own store holds every byte: that is compared right before.{}".format(
                  "" if settings["libraries"] == "delete" else " Only listed (builds.libraries is \"report\")."), ""]
    lines += ["- {}  {}{}".format(size([row]), row["folder"], NO_ROOM if row.get("spare") else "") for row in sorted(doc["libraries"], key=lambda r: -r["bytes"])]
    lines += ["", "## Kept whole ({})".format(size(doc["kept"])), ""]
    lines += ["- {}  {}: {}".format(size([row]), row["path"], row["why"]) for row in sorted(doc["kept"], key=lambda r: -r["bytes"])]
    lines += ["", "What was deleted, file by file: {}".format(f(cfg, "LOG").name) if act else "Nothing was deleted." + ask]

    def write_list(blocked):
        atomic_text(f(cfg, "BUILDS"), "\n".join([*lines[:4], *(["", "Nothing can go now: " + blocked] if blocked else []), *lines[4:]]) + "\n")
    write_list(doc.get("blocked"))
    # Since when the hourly looks may go by the list: a folder named later gets a day in which somebody can object to it. One
    # that was listed before this code was approved needs none (0): the approval came after the list.
    facts = {"listed": listed, "is": {root: housekeep_space.identity(root) for root in listed}, "by": code_sha256(), "since": {root: since.get(root, now if builds_approved(cfg) else 0) for root in listed}}
    if not dry:
        atomic_text(record_file, json.dumps(dict(doc, **facts)))     # and what a killed run had in hand
    if doc.get("blocked"):                                  # counted like a failure: after the second time the user is told at every start
        raise OSError("nothing can be cleaned: " + doc["blocked"])
    libraries = doc["libraries"] and settings["libraries"] == "delete"
    if not doc["clean"] and not libraries and not (act and housekeep_libraries.unfinished(_libraries(cfg))):
        return ""
    if not act:
        asked_for = settings["mode"] == "report" and housekeep.consent.may(cfg["root"], "builds")
        would = doc["clean"] + (doc["libraries"] if libraries else [])
        return "{} build(s) would free {}: see {}{}".format(
            len({row["path"] for row in would}), size(would), f(cfg, "BUILDS"),
            ' (only listed, because builds.mode is "report" in .claude/housekeep.json)' if asked_for else
            " (nothing is deleted until the look at the work folders has covered {})".format(", ".join(unseen)) if allowed and unseen else
            " (this list is new: the next run deletes them)" if allowed and not dry else "") + ("" if asked_for else ask)

    def noted(row, freed):
        log(cfg, "libraries of {}: {} bytes deleted; what went is in {}".format(row["path"], freed, _libraries(cfg)))
        try:
            housekeep_space.freed(_diag(cfg), row["path"], freed)
        except OSError:
            pass
    done = {"files": 0, "bytes": 0, "left": [], "gave way": "", "blocked": ""}
    for number, part in enumerate(housekeep_builds.stages(doc)):
        if done["gave way"] or done["blocked"] or limit.get("ended") or number and not part["clean"] and not part["libraries"]:
            break
        try:
            more = housekeep_builds.apply(part, settings, protected, now, stop=busy, record=record, check=check, gives_way=DailyDeferred)
            _add(done, more, more["files"])
            if not done["gave way"] and not done["blocked"] and not limit.get("ended"):
                more = housekeep_builds.clear_libraries(part, settings, housekeep_libraries.store(), _libraries(cfg), protected, now, busy, noted, check)
                _add(done, more, more["builds"])
        except DailyDeferred as reason:                     # a game began during a look; what went before it is still told
            done["gave way"] = str(reason)
    gave_way = limit.get("gave way") or done.get("gave way")
    if not done["files"] and gave_way:
        raise DailyDeferred(gave_way)                       # nothing was done, so it does not count as done
    if done["blocked"]:                                     # the look right before deleting saw what the plan, made from the last walk, could not
        write_list(done["blocked"])
    if not done["files"]:                                   # the hourly looks need not try the same again: see builds_due
        atomic_text(record_file, json.dumps(dict(doc, nothing=True, **facts)))
        if done["blocked"]:
            raise OSError("nothing can be cleaned: " + done["blocked"])
        return "no old build could be cleaned; first: {}: {}".format(*done["left"][0]) if done["left"] else ""
    note = "deleted {:.1f} GiB that compilers make again, from builds not in use (list: {})".format(done["bytes"] / GIB, f(cfg, "LOG"))
    return note + ("; nothing more can go: " + done["blocked"] if done["blocked"] else
                   "; {} left, first: {}: {}".format(len(done["left"]), *done["left"][0]) if done["left"] else "")


def _add(done, more, files) -> None:
    done["files"] += files
    done["bytes"] += more["bytes"]
    done["left"] += more["left"]
    for why in ("gave way", "blocked"):
        done[why] = done[why] or more.get(why, "")


def _libraries(cfg) -> Path:
    """The records of deleted libraries: what went, and how to have it back (housekeep.py restore <record>)."""
    return _diag(cfg) / "libraries"


def _diag(cfg) -> Path:
    return f(cfg, "LOG").parent


def failed(cfg, part, reason) -> str:
    return housekeep_space.failed(_diag(cfg), part, "{}: {}".format(type(reason).__name__, reason), time.time())


def put_off(cfg, part, reason) -> str:
    return housekeep_space.put_off(_diag(cfg), part, reason, time.time())


def worked(cfg, part) -> None:
    housekeep_space.worked(_diag(cfg), part)


#: housekeep.is_done's reasons as the user is told them; the rest are plain already.
PLAIN = {"pinned (.housekeep-keep)": "marked to be kept",
         "named in the Live state block": "a note in this project's instructions says it is still needed",
         "holds an ownership receipt without qualified release proof": "a test run in it never recorded that it had finished",
         "holds a protected_globs file": "holds a file your housekeep settings protect",
         "a running rb job works here": housekeep_space.IN_USE,
         "the rb ledger could not be read, so a running job may work here": housekeep_space.IN_USE}


def never_finishes(cfg) -> str:
    """A plan put off again and again ends every run without an error, and nothing is ever cleaned."""
    since = _number(last_stamp(cfg).get("incomplete_since"))
    days = (time.time() - since) / 86400 if since else 0
    return "Housekeep has not finished a plan for {:.0f} days, so nothing is being cleaned; see {}.".format(
        days, f(cfg, "ALERTS")) if days > 3 else ""


def _finished(cfg, path, item, guard) -> str:
    """Why finished work is still here although nothing speaks against moving it; "" when housekeep will do it."""
    if (path / "ARCHIVED.md").exists():
        return "archived, but the original could not be deleted; ARCHIVED.md in it says why"
    if not housekeep.consent.may(cfg["root"], "archive"):
        return "finished, and it stays because you chose \"only tell me\""
    if not cfg["archive_enabled"]:
        return "finished, but archiving is switched off (archive_enabled)"
    if not approved(cfg):
        return "finished; it waits until you approve housekeep's plan, {}".format(f(cfg, "REVIEW"))
    if not (path / housekeep.CLOSED_MARK).exists() and not housekeep.reads_recorded(path.parent):
        return "looks finished, but this drive does not record when files are read; if it is, put an empty file {} in it".format(
            housekeep.CLOSED_MARK)
    try:                                                    # its size now: the last look can be days old
        if not housekeep.archive_worth(cfg, path, housekeep.archive_facts(path)[0][1], guard):
            return "finished, but all of it is backups, notes or evidence, which housekeep never deletes"
    except OSError as exc:
        return "finished, but it cannot be read ({})".format(exc)
    place = housekeep.archive_place(cfg, path, item["bytes"])
    return "" if place["folder"] else "finished; {}{}".format(place["why"], ": " + place["ask"] if place["ask"] else "")


BUILDS_GOOD_FOR = 3 * 86400     # a walk takes its share of a day or two; an older one may miss a build that uses a folder


def low_space(cfg) -> str:
    free = shutil.disk_usage(str(cfg["root"])).free
    return "The drive has only {:.0f} GiB free (said below {:g}: low_space_warn_gib in .claude/housekeep.json).".format(
        free / GIB, cfg["low_space_warn_gib"]) if free < cfg["low_space_warn_gib"] * GIB else ""


def _look_minutes(cfg):
    minutes = _number(_plan_setting(cfg, "look_minutes"))
    if minutes is None or minutes <= 0:
        raise ValueError("look_minutes in .claude/housekeep.json must be a number above 0")
    return minutes


def look_overdue(cfg) -> str:
    """A walk that uses up its minutes day after day is no failure, and yet nothing new is known."""
    days = housekeep_space.days_under_way(_diag(cfg), time.time())
    return "Housekeep's present look at the work folders began {:.0f} days ago and has not got to the end, so what it says about their " \
           "sizes and old builds is out of date. If this stays, raise look_minutes in .claude/housekeep.json.".format(days) if days > 10 else ""


def watched(cfg) -> list:
    """Every folder our work writes to."""
    given = cfg["builds"].get("roots", []) if isinstance(cfg["builds"], dict) else []
    roots = [housekeep._abs(cfg, p) for p in [*cfg["agent_output"], *cfg["nested_task_roots"], *given, *cfg["watched"]]]
    return [*roots, Path(tempfile.gettempdir())]


def known_builds(cfg):
    """The folders with a CMakeCache.txt, or None when the last finished walk is too old or did not cover all folders."""
    seen = housekeep_space.last_look(_diag(cfg))
    if seen is None or not 0 <= time.time() - seen["began"] < BUILDS_GOOD_FOR or \
            not set(housekeep_space._root_keys(watched(cfg))) <= set(seen["roots"]):
        return None
    return seen["cmake"]


def look(cfg) -> str:
    """Go on with the walk over every folder our work writes to, for `look_minutes` at most; clean_builds() and space_note()
    use the last one that was finished -> a line for the session while there is none."""
    low_priority()
    end = time.monotonic() + _look_minutes(cfg) * 60
    done = housekeep_space.look(_diag(cfg), watched(cfg), time.time(),
                                lambda: time.monotonic() > end, game_check(cfg))
    return "" if done or housekeep_space.last_look(_diag(cfg)) else \
        "the first look at the work folders goes on with the next daily run ({:,} folders so far)".format(
            housekeep_space.folders_so_far(_diag(cfg)))


def space_note(cfg) -> str:
    """What the user has to hear about disk space, or "", from the last look at the work folders and the drive as it is now."""
    check = game_check(cfg)
    seen, now = housekeep_space.last_look(_diag(cfg)) or {"began": None, "items": []}, time.time()
    items = [item for item in seen["items"] if item["bytes"] < housekeep_space.WORTH_NAMING or os.path.isdir(item["path"])]
    tokens, cwds, guard = housekeep.live_state_tokens(cfg), housekeep.rb_job_cwds(), None
    archived = [housekeep._real(housekeep._abs(cfg, p)) for p in [*cfg["agent_output"], *cfg["nested_task_roots"], *cfg["archive_roots"]]]

    def why(item):
        nonlocal guard
        check()
        path = Path(item["path"])
        if seen["began"] - item["written"] < cfg["active_hours"] * 3600:
            return housekeep_space.IN_USE
        if housekeep._real(path).parent not in archived:
            return "housekeep only cleans old builds there"
        guard = guard or housekeep.Guard(cfg)
        reason = housekeep.is_done(path, cfg["min_idle_days"], tokens, cwds, guard)
        return PLAIN.get(reason, reason) if reason else _finished(cfg, path, item, guard)

    def fresh(item):
        end = time.monotonic() + 60                         # each of the few it is asked about
        size = housekeep_space.bytes_now(seen, item["path"], check, lambda: time.monotonic() > end)
        if size is None:                                    # an archived one is as good as empty, and an old size would be untrue
            return 0 if os.path.exists(os.path.join(item["path"], "ARCHIVED.md")) else item["bytes"]
        return size
    taken = " (as seen on {})".format(datetime.datetime.fromtimestamp(seen["began"]).strftime("%Y-%m-%d")) \
        if seen["began"] and now - seen["began"] > 86400 else ""
    try:
        short, there = housekeep_space.below_goal(items, lambda path: free_and_goal(cfg, path)) \
            if housekeep.consent.may_look(cfg["root"]) else ("", [])
        within = not cfg["limit_gib"] or sum(item["bytes"] for item in items) <= cfg["limit_gib"] * GIB
        over = housekeep_space.over_limit(there if short and within else items, cfg["limit_gib"], why,
                                          housekeep_space.accepted(_diag(cfg)), fresh, taken, short)
    finally:
        housekeep_space.remember(_diag(cfg), {"at": now, "free": shutil.disk_usage(str(cfg["root"])).free, "look": seen["began"],
                                              "items": {item["path"]: item["bytes"] for item in items}})
    if over:
        over += " If the user keeps one as it is: python tools/housekeep.py accept <folder>."
    return " ".join(filter(None, (low_space(cfg), housekeep_space.fast_loss(housekeep_space.records(_diag(cfg)), cfg["loss_warn_gib"], now), over)))


def drive(cfg, folder) -> int:
    """Write down what the whole drive of FOLDER holds, for the user who asked. Nothing is changed."""
    module = housekeep_builds._beside("housekeep_drive")
    top = Path(os.path.realpath(folder))
    while not os.path.ismount(top):
        top = top.parent
    top = str(top)
    try:
        seen = module.look(top, game_check(cfg))
    except DailyDeferred as reason:
        print("not now: {}".format(reason))
        return 1
    usage = shutil.disk_usage(top)
    path = _diag(cfg) / "DRIVE-{}.md".format(re.sub(r"\W", "", top) or "root")
    found = module.rows(seen, watched(cfg))
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_text(path, module.tell(seen, found, usage.used, usage.total))
    print("{} folders of 1 GiB or more on {}: {}".format(len(found), top, path))
    return 0


def accept(cfg, folder) -> str:
    """The user keeps FOLDER as it is. Only a folder of the last measurement, so that a typing error is not taken for one."""
    last = housekeep_space.records(_diag(cfg))
    items = last[-1]["items"] if last else {}
    path = next((p for p in items if housekeep._key(p) == housekeep._key(housekeep._abs(cfg, folder))), None)
    if path is None:
        raise ValueError("not one of the measured folders: {}. They are: {}".format(folder, ", ".join(list(items)[:20]) or "none yet"))
    housekeep_space.accept(_diag(cfg), path, items[path])
    note = Path(cfg["root"]) / ".claude" / "diag" / "housekeep-session.txt"     # what the next session would be told
    try:
        first, rest = housekeep._urgent_line(note.read_text(encoding="utf-8"))
        if path in first:
            note.write_text(rest, encoding="utf-8")       # the next daily run measures again and names what is still open
    except OSError:
        pass
    return "Kept as it is, and not brought up again until it has grown by a quarter: {} ({:.1f} GiB)".format(path, items[path] / GIB)


USAGE = """usage: housekeep_daily.py [--dry-run]
Without an option it does the daily run now, which may move and delete what the user agreed to. --dry-run only plans and reports."""


def main(argv, *, cli=False) -> int:
    if argv and argv != ["--dry-run"]:          # before anything else: a wrong word must not start a real run
        asked = argv in (["--help"], ["-h"])
        print(USAGE, file=sys.stdout if asked else sys.stderr)
        return 0 if asked else 2
    cfg = housekeep.load_config(None)
    dry = bool(argv)
    games = running_games(cfg["pause_while_running"])
    if games and not dry:                # by hand as well: only the session path goes through due()
        print("housekeep: not run: {} running (--dry-run only plans)".format(", ".join(games)))
        return 1
    def command():
        print(run(cfg, dry=dry))
        return 0
    if not cli:
        return command()
    from modding_harness.housekeep_budget import run as budget_run
    return budget_run(cfg["root"], command, busy_code=1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], cli=True))
