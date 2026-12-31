"""A plan waits while a game runs and goes on afterwards, with no file or folder open meanwhile."""
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

MINUTE = 60


@pytest.fixture
def daily(tmp_path, monkeypatch):
    cfg = dict(h.DEFAULTS, root=tmp_path, live_roots=["live"], agent_output=["out"], min_bytes=1, daily_plan_minutes=10)
    cfg["approved_sha256"] = hd.code_sha256()
    clock = SimpleNamespace(tick=0.0, game=(None, None), slept=0.0)

    def sleep(seconds):
        clock.tick += seconds
        clock.slept += seconds
        assert clock.slept < 24 * 3600, "it waits for ever"

    def games(names, **kwargs):
        start, end = clock.game
        return ["SkyrimVR.exe"] if start is not None and start <= clock.tick < end else []
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: 1_000 + clock.tick, monotonic=lambda: clock.tick, sleep=sleep))
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd, "running_games", games)
    (tmp_path / "live").mkdir()
    for name in ("first.bin", "second.bin"):
        (tmp_path / "live" / name).write_bytes(name.encode())
    return cfg, clock


def empty_plan():
    return {"rows": {}, "actions": []}


def play(clock, minutes):
    """A game starts now; the next look at the running programs is due as well."""
    clock.tick += 11
    clock.game = (clock.tick, clock.tick + minutes * MINUTE)


def test_a_plan_goes_on_after_the_game_with_what_it_had(daily, monkeypatch):
    cfg, clock = daily
    begun = []

    def plan(_cfg):
        begun.append(clock.tick)
        play(clock, 25)
        h.planning_rest()
        assert clock.tick >= clock.game[1]
        return empty_plan()
    monkeypatch.setattr(h, "plan", plan)
    summary = hd.run(cfg)
    assert len(begun) == 1 and hd.f(cfg, "PLAN").exists() and "deferred" not in summary
    assert json.loads(hd.f(cfg, "STAMP").read_text())["outcome"] == "completed"
    assert "waited 2" in hd.f(cfg, "LOG").read_text(encoding="utf-8")          # 25 minutes and the quiet time after it


def test_the_wait_does_not_use_up_the_time_for_planning(daily, monkeypatch):
    cfg, clock = daily

    def plan(_cfg):
        play(clock, 60)
        h.planning_rest()
        clock.tick += 9 * MINUTE
        h.planning_checkpoint()                             # 9 of 10 minutes used
        clock.tick += 2 * MINUTE
        h.planning_checkpoint()
    monkeypatch.setattr(h, "plan", plan)
    assert "planning time limit reached" in hd.run(cfg)
    assert json.loads(hd.f(cfg, "STAMP").read_text())["incomplete_plan_seconds"] < 13 * MINUTE


def test_a_game_that_goes_on_for_hours_ends_the_wait_and_the_next_run_goes_on(daily, monkeypatch):
    cfg, clock = daily

    def plan(_cfg):
        play(clock, 10 * 60)
        h.planning_rest()
        pytest.fail("planning went on beside the game")
    monkeypatch.setattr(h, "plan", plan)
    assert "game or VR runtime running: SkyrimVR.exe" in hd.run(cfg)
    assert clock.slept <= hd.WAIT_FOR_GAMES_S + MINUTE


def test_several_games_share_one_limit(daily, monkeypatch):
    cfg, clock = daily

    def plan(_cfg):
        for _ in range(20):
            play(clock, 20)
            h.planning_rest()
        pytest.fail("it waited for every one of them")
    monkeypatch.setattr(h, "plan", plan)
    assert "SkyrimVR.exe" in hd.run(cfg)
    assert clock.slept <= hd.WAIT_FOR_GAMES_S + MINUTE


def test_a_short_break_between_two_games_is_no_end(daily, monkeypatch):
    cfg, clock = daily
    ends = []

    def games(names, **kwargs):                             # 10 minutes, a break of one, a minute, and then no more
        return ["SkyrimVR.exe"] if ends and (clock.tick < ends[0] or ends[0] + MINUTE <= clock.tick < ends[1]) else []

    def plan(_cfg):
        clock.tick += 11
        ends[:] = [clock.tick + 10 * MINUTE, clock.tick + 12 * MINUTE]
        h.planning_rest()
        assert clock.tick >= ends[1] + hd.QUIET_AFTER_GAMES_S - MINUTE      # the quiet minute before does not count
        return empty_plan()
    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(h, "plan", plan)
    assert "planned 0" in hd.run(cfg)


def test_switching_housekeep_off_ends_the_wait(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h.consent, "may_look", lambda root: clock.slept < 60)

    def plan(_cfg):
        play(clock, 100)
        h.planning_rest()
        pytest.fail("it went on although it is switched off")
    monkeypatch.setattr(h, "plan", plan)
    assert "the user switched housekeep off" in hd.run(cfg)
    assert clock.slept < 3 * MINUTE


def test_an_unanswered_question_while_waiting_is_no_sign_that_the_game_ended(daily, monkeypatch):
    cfg, clock = daily

    def games(names, **kwargs):
        start, end = clock.game
        if start is None or clock.tick >= end:
            return []
        if clock.tick > start + 60:
            raise hd.GameProbeUnavailable("game status could not be checked")
        return ["SkyrimVR.exe"]

    def plan(_cfg):
        play(clock, 20)
        h.planning_rest()
        assert clock.tick >= clock.game[1]
        return empty_plan()
    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(h, "plan", plan)
    assert "planned 0" in hd.run(cfg)


def test_nothing_is_open_while_it_waits_and_the_cut_off_piece_is_done_again(daily, monkeypatch):
    """A folder that is being listed cannot be renamed, and a file being read cannot be replaced: not for a whole game."""
    cfg, clock = daily
    path = cfg["root"] / "live/first.bin"
    real, tries, opened = h._archive_module()._retirement_hash, [], []

    def hashing(target, deadline, chunk, *, checkpoint):
        tries.append(target.name)
        opened.append(1)
        try:
            if len(tries) == 1:
                play(clock, 25)
                checkpoint()
            return real(target, deadline, chunk, checkpoint=checkpoint)
        finally:
            opened.pop()
    sleep = hd.time.sleep

    def waiting(seconds):
        assert not opened, "waited with a file open"
        if clock.slept == 0:
            path.write_bytes(b"changed meanwhile")
        sleep(seconds)
    monkeypatch.setattr(hd.time, "sleep", waiting)
    monkeypatch.setattr(h._archive_module(), "_retirement_hash", hashing)
    found = []
    monkeypatch.setattr(h, "plan", lambda c: found.append(h.blake(path)) or empty_plan())
    assert "planned 0" in hd.run(cfg)
    assert tries == ["first.bin", "first.bin"]
    assert found == [real(path, float("inf"))]              # of the file as it is after the game


def test_a_resting_place_inside_a_piece_of_work_waits_only_after_the_piece_is_closed(daily, monkeypatch):
    cfg, clock = daily
    opened, tries, sleep = [], [], hd.time.sleep

    def work():
        opened.append(1)
        try:
            tries.append(1)
            if len(tries) == 1:
                play(clock, 25)
            h.planning_rest()                               # as in walk_files, which such a piece may call
            return "done"
        finally:
            opened.pop()

    def waiting(seconds):
        assert not opened
        sleep(seconds)
    monkeypatch.setattr(hd.time, "sleep", waiting)
    monkeypatch.setattr(h, "plan", lambda c: dict(empty_plan(), note=h.planning_unit(work)))
    assert "planned 0" in hd.run(cfg) and len(tries) == 2


def test_what_is_known_is_on_the_disk_before_the_wait(daily, monkeypatch):
    cfg, clock = daily
    sleep, kept = hd.time.sleep, []

    def waiting(seconds):
        with sqlite3.connect(hd.f(cfg, "PROGRESS")) as other:
            kept.append(other.execute("SELECT count(*) FROM inventory").fetchone()[0])
        other.close()
        sleep(seconds)

    def plan(c):
        h.blake(c["root"] / "live/first.bin")
        play(clock, 5)
        h.planning_rest()
        return empty_plan()
    monkeypatch.setattr(hd.time, "sleep", waiting)
    monkeypatch.setattr(h, "plan", plan)
    hd.run(cfg)
    assert kept and kept[0] == 1


def test_a_game_while_the_plan_is_written_down_is_waited_for_too(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", lambda c: empty_plan())
    monkeypatch.setattr(h, "print_rows", lambda *a: play(clock, 25))
    assert "planned 0" in hd.run(cfg)
    assert clock.slept >= 25 * MINUTE and hd.f(cfg, "PLAN").exists()


@pytest.mark.parametrize("played", [True, False])
def test_a_file_that_went_away_during_a_game_costs_an_hour_and_not_the_day(daily, monkeypatch, played):
    cfg, clock = daily

    def plan(_cfg):
        if played:
            play(clock, 25)
            h.planning_rest()
        raise FileNotFoundError("a.bin")
    monkeypatch.setattr(h, "plan", plan)
    if played:
        assert "a file changed during the wait for a game" in hd.run(cfg)
        assert json.loads(hd.f(cfg, "STAMP").read_text())["outcome"] == "paused"
    else:
        with pytest.raises(FileNotFoundError):
            hd.run(cfg)


def test_a_protection_that_cannot_be_read_is_never_put_down_to_a_game(daily, monkeypatch):
    cfg, clock = daily

    def plan(_cfg):
        play(clock, 25)
        h.planning_rest()
        raise h.ProtectionUnavailable("git does not answer")
    monkeypatch.setattr(h, "plan", plan)
    with pytest.raises(h.ProtectionUnavailable):
        hd.run(cfg)


@pytest.mark.skipif(os.name != "nt", reason="the folder facts are read this way on Windows")
def test_a_work_folder_is_looked_at_again_when_a_game_cuts_the_look_off(daily, monkeypatch):
    cfg, clock = daily
    folder = cfg["root"] / "out/task"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("a")
    scans, real = [], os.scandir

    def scandir(path):
        if os.fspath(path) == str(folder):
            scans.append(1)
            if len(scans) == 1:
                play(clock, 25)
        return real(path)
    sleep = hd.time.sleep

    def waiting(seconds):
        if clock.slept == 0:
            folder.rename(folder.with_name("moved"))        # Windows refuses this while the folder is being listed
            folder.with_name("moved").rename(folder)
            (folder / "b.txt").write_text("b")
        sleep(seconds)
    monkeypatch.setattr(hd.time, "sleep", waiting)
    monkeypatch.setattr(os, "scandir", scandir)
    facts = []
    monkeypatch.setattr(h, "plan", lambda c: facts.append(h._daily_task_facts(folder)["files"]) or empty_plan())
    assert "planned 0" in hd.run(cfg)
    assert facts == [2] and len(scans) == 2


def test_a_live_folder_that_changed_during_the_wait_is_listed_again(daily, monkeypatch):
    cfg, clock = daily
    live, real, looked = cfg["root"] / "live", h._live_listing, []

    def listing(directory, collect_rows, control):
        looked.append(1)
        if len(looked) == 1:
            play(clock, 25)
        return real(directory, collect_rows, control)
    sleep = hd.time.sleep

    def waiting(seconds):
        if clock.slept == 0:
            (live / "a new file.bin").write_bytes(b"x" * 77)
        sleep(seconds)
    monkeypatch.setattr(hd.time, "sleep", waiting)
    monkeypatch.setattr(h, "_live_listing", listing)
    sizes = []
    monkeypatch.setattr(h, "plan", lambda c: sizes.extend(h.live_index(c)) or empty_plan())
    assert "planned 0" in hd.run(cfg)
    assert 77 in sizes


def test_a_whole_plan_survives_a_game_at_any_moment(daily, monkeypatch):
    """The real plan on a small install, with a game starting at every question it asks in turn."""
    cfg, clock = daily
    for task in ("one", "two"):
        (cfg["root"] / "out" / task).mkdir(parents=True)
        (cfg["root"] / "out" / task / "copy.bin").write_bytes(b"first.bin")
        os.utime(cfg["root"] / "out" / task / "copy.bin", (0, 0))
    (cfg["root"] / ".claude/archive/out").mkdir(parents=True)
    (cfg["root"] / ".claude/archive/out/old.zip").write_bytes(b"zip")
    monkeypatch.setattr(h, "apply", lambda *a, **kw: {"gib": 0, "failed": 0, "deferred": 0})
    asked, at = [0], [None]

    def games(names, **kwargs):
        asked[0] += 1
        if asked[0] == at[0]:
            clock.game = (clock.tick, clock.tick + 5 * MINUTE)
        start, end = clock.game
        return ["SkyrimVR.exe"] if start is not None and start <= clock.tick < end else []
    monkeypatch.setattr(hd, "running_games", games)
    pause = hd.PlanningControl.pause

    def always(self, *, force=False):                       # ask Windows every time, not every ten seconds
        self.next_probe = 0
        return pause(self, force=force)
    monkeypatch.setattr(hd.PlanningControl, "pause", always)
    assert "deferred" not in hd.run(cfg)
    questions, expected = asked[0], json.loads(hd.f(cfg, "PLAN").read_text())["rows"]
    gave_up = []
    assert questions > 30
    for number in range(2, questions - 1):                  # 1 is before the plan, the last before applying
        hd.f(cfg, "PLAN").unlink(missing_ok=True)
        asked[0], at[0], clock.game, clock.slept = 0, number, (None, None), 0
        summary = hd.run(cfg)
        if "deferred" in summary:
            gave_up.append((number, summary))
        else:
            assert json.loads(hd.f(cfg, "PLAN").read_text())["rows"] == expected
    assert not gave_up, "{} of the moments: {}".format(len(gave_up), gave_up[:3])
