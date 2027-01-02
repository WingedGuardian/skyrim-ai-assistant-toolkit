"""How fast the background run works: slow beside the user, faster while nobody is at the PC, stopped while a game runs."""
import ctypes
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

import housekeep_builds
import housekeep_space

pace = h.housekeep_pace


@pytest.mark.parametrize("idle,games,minutes,fast", [
    (599, [], 10, False), (600, [], 10, True), (9999, ["SkyrimVR.exe"], 10, False), (9999, [], 0, False)])
def test_it_is_fast_only_when_nobody_is_there_and_no_game_runs(monkeypatch, idle, games, minutes, fast):
    # In VR nobody touches mouse or keyboard for hours: the game, not the idle time, has to say that somebody is there.
    monkeypatch.setattr(pace, "idle_seconds", lambda: idle)
    monkeypatch.setattr(pace, "full_screen", lambda: False)
    assert pace.away({"fast_while_away_minutes": minutes}, lambda: games) is fast


@pytest.mark.parametrize("minutes", [-5, "10", None])
def test_a_setting_that_makes_no_sense_means_slow(monkeypatch, minutes):
    monkeypatch.setattr(pace, "idle_seconds", lambda: 9999)
    monkeypatch.setattr(pace, "full_screen", lambda: False)
    assert pace.away({"fast_while_away_minutes": minutes}, lambda: []) is False


def test_a_film_or_a_game_that_no_list_names_means_slow(monkeypatch):
    monkeypatch.setattr(pace, "idle_seconds", lambda: 9999)
    monkeypatch.setattr(pace, "full_screen", lambda: True)
    assert pace.away({"fast_while_away_minutes": 10}, lambda: []) is False


def test_a_game_check_that_fails_means_slow(monkeypatch):
    monkeypatch.setattr(pace, "idle_seconds", lambda: 9999)

    def broken():
        raise OSError("tasklist")
    assert pace.away({"fast_while_away_minutes": 10}, broken) is False


def test_the_brake_is_loosened_while_away_and_is_back_when_the_user_is(monkeypatch):
    budget = SimpleNamespace(BYTE_RATE=4, OPERATION_RATE=400)
    away = [False]
    monkeypatch.setattr(pace, "away", lambda cfg, games: away[0])
    monkeypatch.setattr(pace, "LOOK_EVERY_S", 0.01)

    def until(rate):
        end = time.monotonic() + 5
        while budget.OPERATION_RATE != rate and time.monotonic() < end:
            time.sleep(0.005)
        return budget.OPERATION_RATE, budget.BYTE_RATE
    with pace.faster_while_away({}, budget, lambda: []):
        assert until(400) == (400, 4)
        away[0] = True
        assert until(4000) == (4000, 40)
        away[0] = False
        assert until(400) == (400, 4)
        away[0] = True
        until(4000)
    assert (budget.OPERATION_RATE, budget.BYTE_RATE) == (400, 4), "nothing stays loosened after the run"


@pytest.mark.parametrize("games, questions", [(["SkyrimVR.exe"], 2), ([], 12)])
def test_windows_is_asked_less_often_while_a_game_runs(monkeypatch, games, questions):
    """In VR nobody touches the mouse, so this asks all the time, and each question starts a program beside the game."""
    asked, over, tick = [], threading.Event(), [0]
    monkeypatch.setattr(pace, "LOOK_EVERY_S", 0)
    monkeypatch.setattr(pace.time, "monotonic", lambda: tick[0])

    def away(cfg, running):
        if tick[0] < 120:
            running()
            tick[0] += 1
        else:
            over.set()
        return False
    monkeypatch.setattr(pace, "away", away)
    with pace.faster_while_away({}, SimpleNamespace(BYTE_RATE=4, OPERATION_RATE=400), lambda: asked.append(1) or games):
        assert over.wait(20)
    assert len(asked) == questions


def test_the_brake_reads_its_rates_while_it_runs():
    """faster_while_away changes the two numbers of the shared brake; a brake that copied them at its start would not follow."""
    from modding_harness import housekeep_budget as budget
    slept, clock, done = [], [0.0], [0]
    pacer = budget.DiskPacer(lambda: (0, done[0]), clock=lambda: clock[0], sleep=slept.append)
    old = budget.OPERATION_RATE
    try:
        for rate in (400, 4000):
            budget.OPERATION_RATE = rate
            clock[0] += 100
            done[0] += 400
            pacer.checkpoint()
    finally:
        budget.OPERATION_RATE = old
    assert slept[0] == pytest.approx(0.95, abs=0.01) and slept[1] == pytest.approx(0.05, abs=0.01)


@pytest.mark.skipif(os.name != "nt", reason="asks Windows")
def test_windows_says_how_long_nobody_touched_the_pc():
    assert 0 <= pace.idle_seconds() < 25 * 86400 and pace.full_screen() in (True, False)


def test_the_background_run_is_the_one_that_uses_it(monkeypatch, tmp_path):
    from modding_harness import housekeep_budget as budget
    seen = []
    cfg = dict(h.DEFAULTS, root=tmp_path)
    monkeypatch.setattr(h, "load_config", lambda path=None: cfg)
    monkeypatch.setattr(h, "sweep_switched_off", lambda: False)
    monkeypatch.setattr(h.consent, "may_look", lambda root: True)
    monkeypatch.setattr(h, "add_bin_note", lambda *a: None)
    monkeypatch.setattr(pace, "away", lambda cfg, games: True)
    monkeypatch.setattr(pace, "LOOK_EVERY_S", 0.01)

    def work(cmd, args, cfg):
        time.sleep(0.5)
        seen.append(budget.OPERATION_RATE)
        return 0
    monkeypatch.setattr(h, "_run", work)
    monkeypatch.setattr(budget, "run", lambda root, operation, **kw: operation())
    assert h.main(["session", str(tmp_path / "s.txt")], cli=True) == 0
    assert seen == [4000] and budget.OPERATION_RATE == 400


# --------------------------------------------------------------------------- a game stops all of it

class Stop(Exception):
    pass


def stop():
    raise Stop


def test_the_search_for_builds_and_the_measurement_ask_between_folders(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "f").write_text("x")
    with pytest.raises(Stop):
        housekeep_builds.find([tmp_path], stop)
    with pytest.raises(Stop):
        housekeep_builds.plan({"roots": [str(tmp_path)]}, check=stop)
    with pytest.raises(Stop):
        housekeep_space.measure([tmp_path], stop)


def test_a_look_into_one_large_build_asks_too(tmp_path):
    build = tmp_path / "p" / "build"
    (build / "CMakeFiles").mkdir(parents=True)
    (build / "CMakeCache.txt").write_text("CMAKE_PROJECT_NAME:STATIC=P\n")
    asked = []
    housekeep_builds._study(build, tmp_path, lambda: asked.append(1))
    assert len(asked) == 2, "once for each folder of the build"


@pytest.mark.skipif(os.name != "nt", reason="asks Windows")
def test_running_programs_are_found_without_starting_another(monkeypatch):
    """A helper's answer came in thousands of pieces, and the brake made the run wait half a minute for every question."""
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **how: pytest.fail("started a program"))
    this = os.path.basename(getattr(sys, "_base_executable", sys.executable))
    assert hd._running([this.upper(), "no such program.exe"], strict=True) == [this.upper()]


@pytest.mark.skipif(os.name != "nt", reason="asks Windows")
@pytest.mark.parametrize("fails", ["CreateToolhelp32Snapshot", "Process32FirstW", "Process32NextW"])
def test_a_list_of_programs_that_is_not_complete_is_no_answer(monkeypatch, fails):
    """A game could be in the rest of it."""
    class Denied:
        def __call__(self, *args):
            ctypes.set_last_error(5)
            return ctypes.c_void_p(-1).value if fails.startswith("Create") else 0
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    setattr(kernel, fails, Denied())
    monkeypatch.setattr(hd.ctypes, "WinDLL", lambda *args, **how: kernel)
    with pytest.raises(hd.GameProbeUnavailable):
        hd._running(["SkyrimVR.exe"], strict=True)
    assert hd._running(["SkyrimVR.exe"]) == ["SkyrimVR.exe"], "not known counts as running"


def test_the_game_check_asks_windows_only_now_and_then(monkeypatch):
    asked, clock, games = [], [0.0], []
    monkeypatch.setattr(hd, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    monkeypatch.setattr(hd, "running_games", lambda names, strict=False: asked.append(1) or list(games))
    check = hd.game_check({"pause_while_running": ["SkyrimVR.exe"]})
    for _ in range(50):
        check()
    assert len(asked) == 1
    games.append("SkyrimVR.exe")
    clock[0] = 11
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        check()
    with pytest.raises(hd.DailyDeferred):               # every other thread hears it at once
        check()


def test_three_unanswered_questions_about_games_stop_it_and_one_does_not(monkeypatch):
    clock, answers = [0.0], [None, [], None, None, None]

    def ask(names, strict=False):
        answer = answers.pop(0)
        if answer is None:
            raise hd.GameProbeUnavailable("no answer")
        return answer
    monkeypatch.setattr(hd, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    monkeypatch.setattr(hd, "running_games", ask)
    check = hd.game_check({"pause_while_running": ["SkyrimVR.exe"]})
    for _ in range(4):
        check()
        clock[0] += 11
    with pytest.raises(hd.DailyDeferred, match="no answer"):
        check()


def test_only_a_slice_of_the_folders_is_handed_out_at_a_time():
    """The brake holds the main thread only: what the pool was given at once, it does unheld."""
    given = []
    pool = SimpleNamespace(map=lambda look, items: given.append(len(items)) or map(look, items))
    assert list(housekeep_builds._in_slices(pool, str, list(range(600)))) == [str(i) for i in range(600)]
    assert given == [256, 256, 88]


def test_the_measurement_hands_out_slices_too(monkeypatch, tmp_path):
    for i in range(7):
        (tmp_path / str(i)).mkdir()
        (tmp_path / str(i) / "f").write_text("12345")
    monkeypatch.setattr(housekeep_space, "SLICE", 3)
    given, real = [], housekeep_space.ThreadPoolExecutor

    class Pool(real):
        def map(self, look, items, **kwargs):
            given.append(len(items))
            return super().map(look, items, **kwargs)
    monkeypatch.setattr(housekeep_space, "ThreadPoolExecutor", Pool)
    assert sum(item["bytes"] for item in housekeep_space.measure([tmp_path])) == 35
    assert max(given) == 3


def run_session(monkeypatch, tmp_path, **parts):
    cfg = dict(h.DEFAULTS, root=tmp_path, approved_sha256=hd.code_sha256())
    quiet = {"recycled": 0, "failed": 0}
    monkeypatch.setattr(h, "sweep_switched_off", lambda: False)
    monkeypatch.setattr(hd, "due", lambda cfg: "")
    monkeypatch.setattr(h, "_daily_module", lambda: hd)
    monkeypatch.setattr(h, "sweep_temp", (lambda sweep: lambda cfg, stop=None: sweep(cfg))(
        parts.pop("sweep", lambda cfg: {"rows": dict(quiet), "failed": []})))
    monkeypatch.setattr(hd, "running_games", lambda names, **kw: [])
    monkeypatch.setattr(h, "sweep_retired", lambda roots: {"rows": dict(quiet, **{"waiting: no Recycle Bin here": 0}), "waiting_bytes": 0})
    for name in ("run", "look", "clean_builds", "space_note"):
        monkeypatch.setattr(hd, name, parts.get(name, lambda cfg: ""))
    state = tmp_path / "session.txt"
    h.session(cfg, state)
    return state.read_text(encoding="utf-8")


def test_the_daily_plan_comes_before_everything_that_can_take_an_hour(monkeypatch, tmp_path):
    order = []
    run_session(monkeypatch, tmp_path, sweep=lambda cfg: order.append("sweep") or {"rows": {"recycled": 0, "failed": 0}, "failed": []},
                run=lambda cfg: order.append("run") or "", look=lambda cfg: order.append("look") or "", clean_builds=lambda cfg: order.append("builds") or "",
                space_note=lambda cfg: order.append("space") or "")
    assert order == ["sweep", "run", "look", "builds", "space"]      # the sweep has a time limit of its own


def test_a_game_is_no_failure_until_it_has_been_in_the_way_for_days(monkeypatch, tmp_path):
    def game(cfg):
        raise hd.DailyDeferred("game or VR runtime running: SkyrimVR.exe")
    for _ in range(3):
        text = run_session(monkeypatch, tmp_path, look=game, clean_builds=game)
        assert "FAILED" not in text and "TELL THE USER" not in text and "SkyrimVR.exe" in text
    now = time.time()
    monkeypatch.setattr(hd.time, "time", lambda: now + 4 * 86400)
    text = run_session(monkeypatch, tmp_path, look=game, clean_builds=game)
    assert "TELL THE USER" in text
    for part in ("build cleanup", "look at the work folders"):
        assert "Housekeep's {} has not been done for 4 days".format(part) in text
    run_session(monkeypatch, tmp_path)                                       # done once: the count starts again
    assert "4 days" not in run_session(monkeypatch, tmp_path, look=game, clean_builds=game)


def test_a_look_that_never_ends_reaches_the_user(monkeypatch, tmp_path):
    monkeypatch.setattr(hd, "look_overdue", lambda cfg: "for 12 days without getting to the end")
    assert "12 days" in run_session(monkeypatch, tmp_path).split("\n")[0]

    def game(cfg):
        raise hd.DailyDeferred("game or VR runtime running: SkyrimVR.exe")
    assert "12 days" in run_session(monkeypatch, tmp_path, look=game).split("\n")[0], "also on a day a game was in the way"


def test_a_game_during_the_measurement_does_not_take_the_warning_away(monkeypatch, tmp_path):
    def game(cfg):
        raise hd.DailyDeferred("game or VR runtime running: SkyrimVR.exe")
    first = run_session(monkeypatch, tmp_path, space_note=lambda cfg: "work folders hold 400 of 250 GiB")
    assert first.startswith(h.URGENT) and "400 of 250" in first
    monkeypatch.setattr(hd, "low_space", lambda cfg: "")
    assert "400 of 250" in run_session(monkeypatch, tmp_path, space_note=game).split("\n")[0], "nothing newer is known"
    monkeypatch.setattr(hd, "low_space", lambda cfg: "The drive has only 5 GiB free.")
    assert "only 5 GiB free" in run_session(monkeypatch, tmp_path, space_note=game).split("\n")[0], "asking costs nothing"
    monkeypatch.setattr(hd, "low_space", lambda cfg: "")
    assert "TELL THE USER" not in run_session(monkeypatch, tmp_path), "measured, and nothing to say"


def test_a_measurement_that_keeps_failing_is_told(monkeypatch, tmp_path):
    def broken(cfg):
        raise OSError("disk")
    monkeypatch.setattr(hd, "low_space", lambda cfg: "")
    run_session(monkeypatch, tmp_path, space_note=broken)
    assert "failed 2 times" in run_session(monkeypatch, tmp_path, space_note=broken).split("\n")[0]


def test_a_failure_stays_said_on_a_day_with_a_game(monkeypatch, tmp_path):
    def broken(cfg):
        raise OSError("disk")

    def game(cfg):
        raise hd.DailyDeferred("game or VR runtime running: SkyrimVR.exe")
    for _ in range(2):
        run_session(monkeypatch, tmp_path, clean_builds=broken)
    assert "build cleanup has failed 2 times" in run_session(monkeypatch, tmp_path, clean_builds=game).split("\n")[0]


def game_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(hd, "running_games", lambda names, strict=False: ["SkyrimVR.exe"])
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    (tmp_path / "work" / "task").mkdir(parents=True)
    (tmp_path / "temp").mkdir()
    return dict(h.DEFAULTS, root=tmp_path, agent_output=["work"], nested_task_roots=[], watched=[],
                builds={"mode": "report", "roots": [str(tmp_path / "work")]})


@pytest.mark.parametrize("touch, now, seconds", [(1000, 6000, 5), (0xFFFFFC18, 2000, 3), (5010, 5000, 0)])
def test_the_time_since_the_last_touch_survives_the_wrap_and_a_touch_right_now(touch, now, seconds):
    assert pace._seconds_between(touch, now) == seconds


def test_a_running_game_stops_the_search_even_where_there_is_no_build(monkeypatch, tmp_path):
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        hd.clean_builds(game_runs(monkeypatch, tmp_path), dry=True)


def test_a_running_game_stops_the_look_at_the_work_folders(monkeypatch, tmp_path):
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        hd.look(game_runs(monkeypatch, tmp_path))


def test_a_running_game_stops_the_judging_of_large_folders(monkeypatch, tmp_path):
    cfg = dict(game_runs(monkeypatch, tmp_path), limit_gib=1)
    (tmp_path / "big").mkdir()
    big = {"path": str(tmp_path / "big"), "bytes": 9 * 1024 ** 3, "written": 0.0}
    monkeypatch.setattr(hd.housekeep_space, "last_look", lambda folder: {"began": time.time(), "items": [big], "cmake": [], "vcpkg": []})
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        hd.space_note(cfg)


def test_a_running_game_stops_the_look_at_each_file_of_a_build(monkeypatch, tmp_path):
    cfg = game_runs(monkeypatch, tmp_path)
    monkeypatch.setattr(hd.housekeep_builds, "plan", lambda settings, protected, now, check, places: protected(tmp_path / "a.obj"))
    monkeypatch.setattr(hd.housekeep_space, "last_look", lambda folder: {"roots": [], "cmake": [], "vcpkg": []})
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        hd.clean_builds(cfg)
