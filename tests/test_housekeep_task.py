"""Housekeep's own hourly start: only after a yes that covers it, renewed by sessions for a week, gone when nobody comes back."""
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

REAL_CONSENT = True                     # tests/conftest.py: whether there is an answer is what these tests are about
task, consent = h.housekeep_task, h.consent
DAY, NOW = 86400, 2_000_000_000.0
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


@pytest.fixture
def windows(tmp_path, monkeypatch):
    """An install, and a Task Scheduler that only remembers: {task name: its XML}."""
    root = tmp_path / "game & mods"
    (root / "tools").mkdir(parents=True)
    python = tmp_path / "python.exe"
    for name in ("python.exe", "pythonw.exe"):
        (tmp_path / name).write_text("")
    known, calls = {}, []

    def schtasks(*args):
        calls.append(args[0])
        name = args[args.index("/TN") + 1]
        if args[0] == "/Create":
            with open(args[args.index("/XML") + 1], encoding="utf-16") as stream:
                known[name] = stream.read()
        elif name not in known:
            return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: The system cannot find the file specified.")
        elif args[0] == "/Delete":
            del known[name]
        return SimpleNamespace(returncode=0, stdout=known.get(name, ""), stderr="")
    monkeypatch.setattr(task, "schtasks", schtasks)
    monkeypatch.setenv("USERNAME", "somebody")              # the task's name has it, and the breakage checks run without one
    monkeypatch.setattr(task, "possible", lambda root: True)
    monkeypatch.setattr(task.sys, "executable", str(python))
    return SimpleNamespace(root=root, known=known, calls=calls)


def only(known):
    (text,) = known.values()
    return ET.fromstring(text.split("?>", 1)[1])


def session_wrote(root, when, agent="claude"):
    log = root / ".claude/backups/.hook-heartbeat" / agent / "sessions/abc.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("x")
    os.utime(log, (when, when))


def end_of(known):
    return time.mktime(time.strptime(only(known).find(".//t:EndBoundary", NS).text, "%Y-%m-%dT%H:%M:%S"))


@pytest.mark.parametrize("answer", ["", "report", "off"])
def test_without_a_yes_to_cleaning_there_is_no_task_and_an_old_one_goes(windows, answer):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    assert windows.known
    (windows.root / consent.FILE).unlink()
    if answer:
        consent.record(windows.root, answer)
    task.keep(windows.root, NOW, session=True)
    assert windows.known == {}


def test_a_yes_from_before_it_could_run_without_a_session_does_not_cover_that(windows, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(consent, "KINDS", {kind: names for kind, names in consent.KINDS.items() if kind != "unattended"})
        consent.record(windows.root, "clean")
    monkeypatch.setattr(task, "schtasks", lambda *args: pytest.fail("touched the Task Scheduler") if args[0] == "/Create"
                        else SimpleNamespace(returncode=1, stdout="", stderr=""))
    task.keep(windows.root, NOW, session=True)
    assert consent.unanswered(windows.root)                                 # so the user is asked once more


def test_the_task_looks_every_hour_without_a_window_and_removes_itself(windows):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    made = only(windows.known)
    assert made.find(".//t:Interval", NS).text == "PT1H" and made.find(".//t:Hidden", NS).text == "true"
    assert made.find(".//t:DeleteExpiredTaskAfter", NS).text == "PT0S"
    assert made.find(".//t:RunLevel", NS).text == "LeastPrivilege"
    assert made.find(".//t:Command", NS).text.endswith("pythonw.exe")
    words = made.find(".//t:Arguments", NS).text
    assert str(windows.root / "tools" / "housekeep.py") in words and " hourly " in words        # "&" in a path is survived


def test_a_session_renews_it_for_one_week(windows):
    consent.record(windows.root, "clean")
    for now in (NOW, NOW + 3 * DAY):
        task.keep(windows.root, now, session=True)
        assert abs(end_of(windows.known) - (now + 7 * DAY)) < 2


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_a_session_still_at_work_renews_it_and_the_task_alone_never_does(windows, agent):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    session_wrote(windows.root, NOW + 2 * DAY, agent)
    task.keep(windows.root, NOW + 2 * DAY + 60, session=False)
    assert abs(end_of(windows.known) - (NOW + 9 * DAY)) < 2
    for later in (3, 5, 8):
        assert task.may_run(windows.root, NOW + later * DAY)
        task.keep(windows.root, NOW + later * DAY, session=False)
    assert abs(end_of(windows.known) - (NOW + 9 * DAY)) < 2


def test_a_week_after_the_last_session_it_does_nothing_and_is_gone(windows):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    session_wrote(windows.root, NOW)
    assert not task.may_run(windows.root, NOW + 7 * DAY + 60)
    task.keep(windows.root, NOW + 7 * DAY + 60, session=False)
    assert windows.known == {}


def test_a_task_the_user_switched_off_in_windows_stays_off(windows):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    (name, text), = windows.known.items()
    windows.known[name] = text.replace("<Settings>", "<Settings><Enabled>false</Enabled>")
    task.keep(windows.root, NOW + DAY, session=True)
    assert "<Enabled>false</Enabled>" in windows.known[name] and windows.calls.count("/Create") == 1


def test_the_task_has_one_name_whatever_a_shell_calls_the_user(windows, monkeypatch):
    """Git Bash may set LOGNAME or USER; Windows' own start of the task has only USERNAME."""
    monkeypatch.setenv("USERNAME", "Jo")
    for other in ("LOGNAME", "USER", "LNAME"):
        monkeypatch.delenv(other, raising=False)
    plain = task.name(windows.root)
    monkeypatch.setenv("LOGNAME", "somebody")
    monkeypatch.setenv("USERNAME", "JO")
    assert task.name(windows.root) == plain


def test_two_installs_have_a_task_each(windows, tmp_path):
    other = tmp_path / "second"
    (other / "tools").mkdir(parents=True)
    for root in (windows.root, other):
        consent.record(root, "clean")
        task.keep(root, NOW, session=True)
    assert len(windows.known) == 2


def test_without_a_python_that_opens_no_window_there_is_no_task(windows, tmp_path):
    (tmp_path / "pythonw.exe").unlink()
    consent.record(windows.root, "clean")
    with pytest.raises(OSError, match="pythonw"):
        task.keep(windows.root, NOW, session=True)
    assert windows.known == {}


def test_a_refusal_by_windows_is_an_error_and_not_a_silence(windows, monkeypatch):
    consent.record(windows.root, "clean")
    monkeypatch.setattr(task, "schtasks", lambda *args: SimpleNamespace(returncode=1, stdout="", stderr="ERROR: Access is denied."))
    with pytest.raises(OSError, match="Access is denied"):
        task.keep(windows.root, NOW, session=True)


def test_no_test_and_no_other_folder_reaches_the_real_scheduler(tmp_path, monkeypatch):
    toolkit = task.Path(task.__file__).resolve().parents[1]
    assert not task.possible(toolkit)                                       # pytest runs
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("HARNESS_FIXTURE_ROOT", raising=False)
    assert not task.possible(tmp_path)
    assert task.possible(toolkit) == (sys.platform == "win32")


# --- housekeep itself


@pytest.fixture
def install(windows, monkeypatch):
    cfg = dict(h.DEFAULTS, root=windows.root, live_roots=[], approved_sha256=hd.code_sha256(), builds={"roots": ["C:/projects"]})
    state = SimpleNamespace(cfg=cfg, note=windows.root / "note.txt", known=windows.known, ran=[], due="", outcome="completed", games=[],
                            says="housekeep: today's run (1): 3.00 GiB done")

    def run(cfg):
        state.ran.append("run")
        hd.atomic_text(hd.f(cfg, "STAMP"), '{"outcome": "%s"}' % state.outcome)
        return state.says
    quiet = {"rows": {"recycled": 0, "failed": 0, "waiting: no Recycle Bin here": 0}, "waiting_bytes": 0, "failed": []}
    hd.f(cfg, "STAMP").parent.mkdir(parents=True)
    for module, name, value in ((h, "sweep_switched_off", lambda: False), (h, "_daily_module", lambda: hd),
                                (hd, "due", lambda cfg, now=None: state.due), (h, "sweep_temp", lambda cfg, stop=None: state.ran.append("sweep") or quiet),
                                (hd, "running_games", lambda names, **kw: state.games),
                                (h, "sweep_retired", lambda roots: quiet), (hd, "run", run), (hd, "clean_builds", lambda cfg: ""),
                                (hd, "look", lambda cfg: ""), (hd, "space_note", lambda cfg: ""), (h, "dir_size", lambda path: 0),
                                (h, "worktree_count", lambda root: 0)):
        monkeypatch.setattr(module, name, value)
    consent.record(windows.root, "clean")
    return state


def test_a_session_start_sets_the_task_up_even_when_nothing_is_due(install):
    install.due = "ran 1 h ago"
    install.note.write_text("")
    h.session(install.cfg, install.note)
    assert install.known and not install.ran


def test_after_the_week_the_hourly_start_does_no_work(install):
    session_wrote(install.cfg["root"], time.time() - 8 * DAY)
    h.session(install.cfg, install.note, hourly=True)
    assert not install.ran and not install.note.exists()


def test_what_was_done_without_a_session_is_all_told_to_the_next_one_and_only_once(install):
    session_wrote(install.cfg["root"], time.time())
    for day in ("1", "2"):
        install.says = "housekeep: run {}: 3.00 GiB done".format(day)
        h.session(install.cfg, install.note, hourly=True)
    install.outcome, install.says = "paused", "housekeep: put off, a game runs"
    h.session(install.cfg, install.note, hourly=True)
    told = install.note.read_text(encoding="utf-8")
    assert "run 1: 3.00" in told and "run 2: 3.00" in told
    h.session_has_read(install.cfg, install.note)
    install.outcome, install.says = "completed", "housekeep: run 3: 3.00 GiB done"
    h.session(install.cfg, install.note, hourly=True)
    told = install.note.read_text(encoding="utf-8")
    assert "run 1" not in told and "run 3" in told


@pytest.mark.parametrize("listed, plans", [(True, 0), (False, 1)])
def test_a_new_version_lists_old_builds_before_its_plan_and_a_list_that_fails_holds_nothing_up(install, monkeypatch, listed, plans):
    session_wrote(install.cfg["root"], time.time())
    open_question = [True]

    def clean_builds(cfg):
        if not listed:
            raise OSError("unreadable")
        open_question[0] = False
        return "2 build(s) would free 30.0 GiB"
    monkeypatch.setattr(hd, "builds_unlisted", lambda cfg: open_question[0])
    monkeypatch.setattr(hd, "clean_builds", clean_builds)
    install.cfg["approved_sha256"] = ""
    h.session(install.cfg, install.note, hourly=True)
    assert install.ran.count("run") == plans
    assert ("would free 30.0" in install.note.read_text(encoding="utf-8")) == listed


def test_a_long_absence_does_not_flood_the_next_session(install):
    session_wrote(install.cfg["root"], time.time())
    for n in range(40):
        install.says = "housekeep: run {}: 1.00 GiB done".format(n)
        h.session(install.cfg, install.note, hourly=True)
    told = install.note.read_text(encoding="utf-8")
    assert "run 39:" in told and "run 0:" not in told and len(told) < 2000


def test_a_task_that_cannot_be_set_up_costs_no_cleaning_and_is_said(install, monkeypatch):
    monkeypatch.setattr(task, "keep", lambda *args, **kw: (_ for _ in ()).throw(OSError("Access is denied")))
    h.session(install.cfg, install.note)
    assert install.ran and "Access is denied" in install.note.read_text(encoding="utf-8")


@pytest.mark.parametrize("why", ["the week is over", "only report", "another folder"])
def test_an_hourly_start_that_may_not_run_does_nothing_even_when_windows_does_not_answer(install, monkeypatch, why):
    session_wrote(install.cfg["root"], time.time() - (8 * DAY if why == "the week is over" else 0))
    if why == "only report":
        consent.record(install.cfg["root"], "report")
    if why == "another folder":
        monkeypatch.setattr(task, "possible", lambda root: False)
    monkeypatch.setattr(task, "schtasks", lambda *args: (_ for _ in ()).throw(OSError("Windows' Task Scheduler did not answer")))
    h.session(install.cfg, install.note, hourly=True)
    assert not install.ran and not install.note.exists()


def test_nothing_at_all_runs_while_a_game_runs(install):
    session_wrote(install.cfg["root"], time.time())
    install.games = ["SkyrimVR.exe"]
    h.session(install.cfg, install.note, hourly=True)
    assert not install.ran and not install.note.exists()
    install.due = "a game runs"
    h.session(install.cfg, install.note)
    assert not install.ran


def test_the_switch_in_the_settings_takes_the_task_away_too(install, monkeypatch):
    h.session(install.cfg, install.note)
    assert install.known
    monkeypatch.setattr(h, "sweep_switched_off", lambda: True)
    install.ran.clear()
    assert h.session(install.cfg, install.note) == 0
    assert install.known == {} and not install.ran


def test_a_date_in_the_future_does_not_keep_the_task_alive(windows):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    session_wrote(windows.root, NOW + 400 * DAY)
    for day in range(1, 7):
        task.keep(windows.root, NOW + day * DAY, session=False)
    assert abs(end_of(windows.known) - (NOW + 7 * DAY)) < 2                 # not moved on by a clock that was wrong
    assert not task.may_run(windows.root, NOW + 7 * DAY + 60)
    task._remember(windows.root, NOW + 400 * DAY)
    task.keep(windows.root, NOW + 6 * DAY, session=False)
    assert task._ends(windows.root) <= NOW + 13 * DAY + 2


def test_a_task_switched_off_in_windows_does_not_come_back_when_windows_has_removed_it(windows):
    consent.record(windows.root, "clean")
    task.keep(windows.root, NOW, session=True)
    (name, text), = windows.known.items()
    windows.known[name] = text.replace("<Settings>", "<Settings><Enabled>false</Enabled>")
    task.keep(windows.root, NOW + DAY, session=True)
    windows.known.clear()                                                   # its week ended
    task.keep(windows.root, NOW + 9 * DAY, session=True)
    assert windows.known == {}
    task.keep(windows.root, NOW + 9 * DAY, session=True, asked=True)        # the user says yes again
    assert windows.known


def test_what_a_session_start_did_is_not_lost_when_the_next_hour_writes_its_note(install):
    session_wrote(install.cfg["root"], time.time())
    install.says = "housekeep: today's run (1): 40.00 GiB done"
    h.session(install.cfg, install.note)
    install.says = "housekeep: today's run (2): nothing to do"
    h.session(install.cfg, install.note, hourly=True)
    assert "40.00 GiB done" in install.note.read_text(encoding="utf-8")


def test_a_run_that_stopped_for_a_game_after_it_deleted_something_is_told(install):
    session_wrote(install.cfg["root"], time.time())
    install.outcome, install.says = "paused", "housekeep: today's run (1): 7.00 GiB done (apply paused because a game runs)"
    h.session(install.cfg, install.note, hourly=True)
    install.outcome, install.says = "completed", "housekeep: today's run (2): nothing to do"
    h.session(install.cfg, install.note, hourly=True)
    assert "7.00 GiB done" in install.note.read_text(encoding="utf-8")


def test_a_run_that_was_killed_is_told_and_a_session_that_did_not_see_it_does_not_forget_it(install, monkeypatch):
    session_wrote(install.cfg["root"], time.time())
    install.note.write_text("DISK: something else", encoding="utf-8")
    monkeypatch.setattr(hd, "run", lambda cfg: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        h.session(install.cfg, install.note, hourly=True)
    h._keep_unread(install.cfg, [*h._unread(install.cfg), "something else"])
    h.session_has_read(install.cfg, install.note)                           # one line of two stood in the note
    monkeypatch.setattr(hd, "run", lambda cfg: "housekeep: today's run (2): nothing to do")
    h.session(install.cfg, install.note, hourly=True)
    assert "was cut off" in install.note.read_text(encoding="utf-8")


def test_runs_that_did_nothing_do_not_push_out_the_news(install):
    session_wrote(install.cfg["root"], time.time())
    install.says = "housekeep: today's run (1): 40.00 GiB done; 0 refused/failed"
    h.session(install.cfg, install.note, hourly=True)
    for n in range(2, 12):
        install.says = "housekeep: today's run ({}): 0.00 GiB done; 0 refused/failed".format(n)
        h.session(install.cfg, install.note, hourly=True)
    assert "40.00 GiB done" in install.note.read_text(encoding="utf-8")


def test_news_that_cannot_be_written_down_stops_no_work(install, monkeypatch):
    session_wrote(install.cfg["root"], time.time())
    monkeypatch.setattr(h.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    monkeypatch.setattr(h.time, "sleep", lambda s: None)
    monkeypatch.setattr(task, "keep", lambda *a, **kw: None)
    monkeypatch.setattr(hd, "worked", lambda cfg, part: None)
    monkeypatch.setattr(hd, "run", lambda cfg: install.ran.append("run") or install.says)
    h.session(install.cfg, install.note, hourly=True)
    assert "run" in install.ran and "FAILED" not in install.note.read_text(encoding="utf-8")


def test_a_game_that_starts_during_the_temp_sweep_stops_the_next_part(install, monkeypatch):
    session_wrote(install.cfg["root"], time.time())
    quiet = {"rows": {"recycled": 0, "failed": 0}, "failed": []}
    monkeypatch.setattr(h, "sweep_temp", lambda cfg, stop=None: install.games.append("SkyrimVR.exe") or quiet)
    monkeypatch.setattr(h, "sweep_retired", lambda roots: pytest.fail("went on during a game"))
    h.session(install.cfg, install.note, hourly=True)


def test_an_install_named_by_another_ones_settings_keeps_its_task(install, monkeypatch):
    gone = []
    monkeypatch.setattr(task, "possible", lambda root: False)
    monkeypatch.setattr(task, "remove", lambda root: gone.append(root))
    h.session(install.cfg, install.note, hourly=True)
    assert gone == [task.TOOLKIT]


def test_a_mark_above_a_work_folder_is_said(install, tmp_path):
    session_wrote(install.cfg["root"], time.time())
    (tmp_path / "work").mkdir()
    (tmp_path / h.KEEP_PIN).write_text("")
    install.cfg["agent_output"] = [str(tmp_path / "work")]
    h.session(install.cfg, install.note, hourly=True)
    told = install.note.read_text(encoding="utf-8")
    assert "nothing is cleaned in" in told and str(tmp_path / h.KEEP_PIN) in told


def test_the_temp_folders_it_moved_are_told_too(install, monkeypatch):
    session_wrote(install.cfg["root"], time.time())
    moved = {"rows": {"recycled": 3, "failed": 0}, "failed": []}
    monkeypatch.setattr(h, "sweep_temp", lambda cfg, stop=None: moved)
    h.session(install.cfg, install.note, hourly=True)
    moved["rows"]["recycled"] = 0
    os.utime(install.note, (1, 1))
    h.session(install.cfg, install.note, hourly=True)
    assert "moved 3 leftover temp dir" in install.note.read_text(encoding="utf-8")


@pytest.fixture
def quiet_hour(install, monkeypatch, tmp_path):
    """The daily run and the temp sweep are done for now, and the last look at old builds is an hour old."""
    session_wrote(install.cfg["root"], time.time())
    install.due = "ran 2 h ago"
    install.note.write_text("DISK: something for the user" + h.DISK_TAIL, encoding="utf-8")
    listed = hd.f(install.cfg, "BUILDS").with_suffix(".json")
    folder = str(tmp_path / "projects")
    (tmp_path / "projects").mkdir()
    install.cfg["builds"] = {"mode": "delete", "roots": [folder]}

    def write(**facts):
        """The list as the daily run left it: made by this code, with the folder first listed a day ago."""
        listed.write_text(json.dumps(dict({"by": hd.code_sha256(), "is": {folder: hd.housekeep_space.identity(folder)},
                                               "since": {folder: time.time() - DAY}}, **facts)))
        os.utime(listed, (time.time() - 3600,) * 2)
    write()
    install.write, install.folder = write, folder
    install.listed = listed
    monkeypatch.setattr(hd, "clean_builds", lambda cfg: install.ran.append("builds") or install.builds)
    install.builds = "deleted 30.0 GiB that compilers make again, from builds not in use (list: daily.log)"
    return install


def test_old_builds_are_looked_at_every_hour_and_not_once_a_day(quiet_hour):
    swept = quiet_hour.note.stat().st_mtime
    h.session(quiet_hour.cfg, quiet_hour.note, hourly=True)
    assert quiet_hour.ran == ["builds"]
    told = quiet_hour.note.read_text(encoding="utf-8")
    assert "something for the user" in told and "deleted 30.0 GiB" in told and told.count("DISK: ") == 1
    assert quiet_hour.note.stat().st_mtime == swept                         # its age is the clock of the temp sweep


def test_an_hour_in_which_no_build_went_leaves_the_note_alone(quiet_hour):
    before = quiet_hour.note.read_text(encoding="utf-8")
    quiet_hour.builds = "2 build(s) would free 3.0 GiB: see OLD-BUILDS.md"
    h.session(quiet_hour.cfg, quiet_hour.note, hourly=True)
    assert quiet_hour.note.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("why", ["just looked", "not approved", "only listing", "a game", "no session's yes", "a session start",
                                 "no daily run", "a compiler", "a list of other code", "a folder never listed",
                                 "a folder listed today", "nothing could go last time", "another drive in its place"])
def test_old_builds_wait(quiet_hour, monkeypatch, why):
    if why == "no daily run":
        quiet_hour.cfg["daily_enabled"] = False
    if why == "a compiler":
        monkeypatch.setattr(hd, "running_games", lambda names, **kw: [n for n in names if n.startswith("ninja")])
    if why == "a list of other code":
        quiet_hour.write(by="0" * 64)
    if why == "a folder never listed":
        quiet_hour.write(since={})
    if why == "a folder listed today":                                      # and settings written since for another reason
        quiet_hour.write(since={quiet_hour.folder: time.time() - 7200})
        (quiet_hour.cfg["root"] / ".claude/housekeep.json").write_text("{}")
    if why == "another drive in its place":
        quiet_hour.write(**{"is": {quiet_hour.folder: "7:7"}})
    if why == "nothing could go last time":
        quiet_hour.write(nothing=True)
    if why == "just looked":
        os.utime(quiet_hour.listed)
    if why == "not approved":
        quiet_hour.cfg["approved_sha256"] = ""
    if why == "only listing":
        quiet_hour.cfg["builds"]["mode"] = "report"
    if why == "a game":
        quiet_hour.games = ["X4.exe"]
    if why == "no session's yes":
        consent.record(quiet_hour.cfg["root"], "report")
    h.session(quiet_hour.cfg, quiet_hour.note, hourly=why != "a session start")
    assert not quiet_hour.ran


def test_a_list_that_was_approved_after_it_was_made_needs_no_second_day(quiet_hour):
    quiet_hour.write(since={quiet_hour.folder: 0})
    h.session(quiet_hour.cfg, quiet_hour.note, hourly=True)
    assert quiet_hour.ran == ["builds"]


def test_the_same_news_is_kept_once(install):
    for _ in range(3):
        with h._told(install.cfg, "cleanup") as did:
            did("deleted 1.0 GiB")
    assert h._unread(install.cfg) == ["deleted 1.0 GiB"]


def test_a_build_cleanup_that_fails_in_its_hour_costs_nobody_the_note(quiet_hour, monkeypatch):
    monkeypatch.setattr(hd, "clean_builds", lambda cfg: (_ for _ in ()).throw(OSError("disk")))
    h.session(quiet_hour.cfg, quiet_hour.note, hourly=True)
    assert "something for the user" in quiet_hour.note.read_text(encoding="utf-8")
    assert "disk" in (hd._diag(quiet_hour.cfg) / "failures.json").read_text(encoding="utf-8")


def test_the_command_windows_starts_runs_capped_and_once(install, monkeypatch):
    """`housekeep.py hourly`, through the same door as a session start."""
    from modding_harness import housekeep_budget
    seen = []
    monkeypatch.setattr(h, "load_config", lambda path: install.cfg)
    monkeypatch.setattr(h, "add_bin_note", lambda cfg, state: None)
    monkeypatch.setattr(housekeep_budget, "run", lambda root, work, **kw: seen.append(kw) or work())
    session_wrote(install.cfg["root"], time.time())
    assert h.main(["hourly", str(install.note)], cli=True) == 0
    assert seen == [{"busy_code": 0}] and "run" in install.ran


@pytest.mark.parametrize("answer, there", [("clean", True), ("off", False), ("report", False)])
def test_the_answer_takes_effect_at_once(install, answer, there):
    task.keep(install.cfg["root"], NOW, session=True)
    assert h._run("consent", [answer], install.cfg) == 0
    assert bool(install.known) == there


def test_off_also_ends_a_run_under_way(install):
    control = hd.PlanningControl(dict(install.cfg, pause_while_running=[]), hd.code_sha256())
    assert control.pause(force=True) == ""
    consent.record(install.cfg["root"], "off")
    assert "switched housekeep off" in control.pause(force=True)
