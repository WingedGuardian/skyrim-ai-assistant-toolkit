"""Housekeep's hourly start by Windows itself, so that a full drive or an unfinished plan does not wait for the next session.

A run used to need a session start, and it gives way to a game: whoever kept one session open all day got no cleanup at all
(MEASURED 2026-12-29: none in 23 hours). So a yes to `unattended` (housekeep_consent.py) sets up one hidden task per install.

It must not outlive its use. Somebody may drop the toolkit, or delete it, and nothing of ours would be left to clean up
after itself. So the end date is in the task, LASTS after the last sign of a session, and Windows removes an ended task by
itself, also when its program is gone. Sessions move the end date on; a run of the task alone never does (user, 2026-12-29).

Windows only: elsewhere housekeep still starts with a session.
"""
from __future__ import annotations

import datetime
import getpass
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

LASTS = 7 * 86400
MOVE_BY = 12 * 3600                     # an hourly run moves the end date only by this much or more
NOTE = Path(".claude") / "diag" / "housekeep-session.txt"      # tools/skyguard/run.py shows it to the next session
STATE = Path(".claude") / "diag" / "housekeep" / "task.json"
# <agent>/sessions/<id>.log grows with every guarded call; the 3.x hooks touch one file per hook here instead.
SESSIONS = Path(".claude") / "backups" / ".hook-heartbeat"
TOOLKIT = Path(__file__).resolve().parents[1]

XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{about}</Description></RegistrationInfo>
  <Triggers><TimeTrigger><Repetition><Interval>PT1H</Interval></Repetition><StartBoundary>{start}</StartBoundary><EndBoundary>{end}</EndBoundary><Enabled>true</Enabled></TimeTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT6H</ExecutionTimeLimit>
    <DeleteExpiredTaskAfter>PT0S</DeleteExpiredTaskAfter>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{python}</Command><Arguments>-B "{tool}" hourly "{note}"</Arguments><WorkingDirectory>{root}</WorkingDirectory></Exec></Actions>
</Task>
"""
ABOUT = ("Housekeep of the Skyrim AI Assistant Toolkit looks whether old agent work needs cleaning up. The user agreed to it. "
         "It removes itself one week after the last agent session. To end it now: python tools/housekeep.py consent off")

_CONSENT_FILE = Path(__file__).with_name("housekeep_consent.py")
consent = sys.modules.get("housekeep_consent")
if consent is None or Path(consent.__file__) != _CONSENT_FILE:
    _spec = importlib.util.spec_from_file_location("housekeep_consent", _CONSENT_FILE)
    consent = sys.modules["housekeep_consent"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(consent)


def possible(root) -> bool:
    """Only the installed toolkit's own housekeep on Windows, and never a test: it would leave a real task behind."""
    return (sys.platform == "win32" and not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("HARNESS_FIXTURE_ROOT")
            and Path(root).resolve() == TOOLKIT)


def _user() -> str:
    """The Windows account. A shell's own LOGNAME or USER must not count: the task Windows starts does not have them."""
    return os.environ.get("USERNAME") or getpass.getuser()


def name(root) -> str:
    return "SkyrimToolkitHousekeep-" + hashlib.sha256((os.path.normcase(os.path.realpath(root)) + "|" + _user().lower()).encode()).hexdigest()[:8]


def schtasks(*args):
    try:
        return subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace", timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise OSError("Windows' Task Scheduler did not answer") from exc


def last_session(root, now) -> float:
    """When a session last did something here, or 0. A file from the future (a clock that was wrong) says nothing."""
    last = 0.0
    logs = Path(root) / SESSIONS
    for log in [*logs.glob("*/sessions/*.log"), *(p for p in logs.glob("*") if p.is_file())]:
        try:
            when = log.stat().st_mtime
            last = max(last, when if when <= now + 300 else 0.0)
        except OSError:
            continue                                        # retired this moment; the newest ones are not
    return last


def _state(root) -> dict:
    try:
        state = json.loads((Path(root) / STATE).read_text(encoding="utf-8"))
        return dict(state, ends=float(state["ends"]))
    except (OSError, ValueError, KeyError, TypeError):
        return {"ends": 0.0}


def _ends(root) -> float:
    return _state(root)["ends"]


def _remember(root, ends, disabled=False) -> None:
    path = Path(root) / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(".{}-{}.tmp".format(path.name, uuid.uuid4().hex))
    try:
        part.write_text(json.dumps({"ends": ends, "disabled": disabled}), encoding="utf-8")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def remove(root) -> None:
    """Take the task away, if there is one."""
    if schtasks("/Query", "/TN", name(root)).returncode == 0:
        done = schtasks("/Delete", "/TN", name(root), "/F")
        if done.returncode:
            raise OSError("the hourly task could not be removed: {}".format((done.stderr or done.stdout).strip()))
    for left in (Path(root) / STATE, (Path(root) / STATE).with_suffix(".xml")):
        left.unlink(missing_ok=True)


def _register(root, now, ends, asked) -> None:
    there = schtasks("/Query", "/TN", name(root), "/XML", "ONE")
    off = "<Enabled>false</Enabled>" in there.stdout if there.returncode == 0 else _state(root).get("disabled") is True
    if off and not asked:                                   # the user switched it off in Windows; ours always says true.
        _remember(root, _ends(root), disabled=True)         # Windows removes it when its week ends: it stays off then too
        return
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.is_file():
        raise OSError("there is no pythonw.exe beside {}, and any other Python would open a window every hour".format(sys.executable))
    user = "\\".join(part for part in (os.environ.get("USERDOMAIN", ""), _user()) if part)

    def when(seconds):
        return datetime.datetime.fromtimestamp(seconds).strftime("%Y-%m-%dT%H:%M:%S")
    text = XML.format(about=escape(ABOUT), start=when(now), end=when(ends), user=escape(user), python=escape(str(python)),
                      tool=escape(str(Path(root) / "tools" / "housekeep.py")), note=escape(str(Path(root) / NOTE)), root=escape(str(root)))
    path = (Path(root) / STATE).with_suffix(".xml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-16")
    done = schtasks("/Create", "/TN", name(root), "/XML", str(path), "/F")
    if done.returncode:
        raise OSError("the hourly task could not be set up: {}".format((done.stderr or done.stdout).strip()))
    _remember(root, ends)


def end(root) -> None:
    """No hourly start any more. Quiet where there never was one, so that a session with housekeep switched off costs nothing."""
    if possible(root) and (Path(root) / STATE).is_file():
        remove(root)


def _due_to_end(root, now) -> float:
    """The end date as the last session says; never more than a week from now."""
    return min(max(last_session(root, now) + LASTS, _ends(root)), now + LASTS)


def may_run(root, now) -> bool:
    """Whether an hourly start may do any work. It asks nothing of Windows, whose Task Scheduler may not answer."""
    return possible(root) and consent.may(root, "unattended") and _due_to_end(root, now) > now


def keep(root, now, *, session, asked=False) -> None:
    """Set the task up, move its end date on, or take it away, as the user's answer and the last session say. SESSION: a
    session is starting now. ASKED: the user just answered."""
    if not possible(root):
        return
    if not consent.may(root, "unattended") or not session and not may_run(root, now):
        remove(root)
        return
    ends = now + LASTS if session else _due_to_end(root, now)
    if session or abs(ends - _ends(root)) >= MOVE_BY:
        _register(root, now, ends, asked)
