"""Housekeep reads nothing while a game launch waits its turn, not only while the game runs."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

spec = importlib.util.spec_from_file_location("claims_of_this_test", Path(hd.__file__).with_name("shared_claims.py"))
claims = importlib.util.module_from_spec(spec)
spec.loader.exec_module(claims)

GAMES = ["SkyrimVR.exe", "vrserver.exe"]


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    path.write_text("{}")
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))       # a PC that shares one queue names it there, and nothing else counts then
    monkeypatch.setattr(hd, "_running", lambda names, **kwargs: [])
    return path


def test_nothing_queued_is_no_reason_to_wait(ledger):
    assert hd.running_games(GAMES, strict=True) == []


def test_a_launch_that_waits_its_turn_counts_as_a_game(ledger):
    claims.enqueue("tester", "a hidden test", os.getpid(), "private", path=ledger, files=[])
    assert hd.running_games(GAMES, strict=True) == [hd.QUEUED_LAUNCH]


def test_a_live_test_that_has_its_turn_counts_while_it_runs(ledger):
    claims.claim("active_live_test_owner", "tester", "a hidden test", pid=os.getpid(), path=ledger)
    assert hd.running_games(GAMES, strict=True) == [hd.QUEUED_LAUNCH]


def test_one_whose_program_is_gone_does_not(ledger):
    done = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, **h.NO_WINDOW)
    claims.claim("active_live_test_owner", "tester", "a hidden test", pid=done.pid, path=ledger)
    done.communicate(b"\n")
    assert hd.running_games(GAMES, strict=True) == []


@pytest.mark.parametrize("minutes, waits", [(5, True), (45, False)])
def test_a_live_test_claimed_by_a_session_counts_while_it_says_it_is_at_it(ledger, minutes, waits):
    then = claims.now_utc() - __import__("datetime").timedelta(minutes=minutes)
    claims.claim("active_live_test_owner", "tester", "a hidden test", session="one", path=ledger, now=then)
    assert bool(hd.running_games(GAMES, strict=True)) is waits


def test_the_look_for_compilers_does_not_ask_about_launches(ledger):
    claims.enqueue("tester", "a hidden test", os.getpid(), "private", path=ledger, files=[])
    assert hd.running_games(hd.COMPILERS) == []


@pytest.mark.parametrize("content", ["", "[]", "{", '{"launch_queue": 3}'])
def test_a_ledger_that_cannot_be_read_stops_nothing(ledger, content):
    ledger.write_text(content)
    assert hd.running_games(GAMES, strict=True) == []


def test_a_game_is_named_and_not_the_queue(ledger, monkeypatch):
    claims.enqueue("tester", "a hidden test", os.getpid(), "private", path=ledger, files=[])
    monkeypatch.setattr(hd, "_running", lambda names, **kwargs: ["SkyrimVR.exe"])
    assert hd.running_games(GAMES) == ["SkyrimVR.exe"]


def test_planning_waits_for_it_and_goes_on(ledger, monkeypatch, tmp_path):
    claims.enqueue("tester", "a hidden test", os.getpid(), "private", path=ledger, files=[])
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 300 and claims.queue_status(ledger):
            claims.dequeue("tester", path=ledger)
    monkeypatch.setattr(hd, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep, time=lambda: clock[0]))
    monkeypatch.setattr(h.consent, "may_look", lambda root: True)
    cfg = dict(h.DEFAULTS, root=tmp_path)
    monkeypatch.setattr(h, "settings_changed", lambda cfg: "")
    control = hd.PlanningControl(cfg, hd.code_sha256(), minutes=10)
    control.rest(force=True)
    assert control.waited >= 300 and control.remaining() > 500, "the wait is no planning time"
