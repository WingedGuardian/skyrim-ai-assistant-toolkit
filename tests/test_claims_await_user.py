"""A claim that only waits on the user never blocks a queued headless test (user ruling 2026-12-20).

The queue and slots serve agent-run launches. A session holds a slot only while it writes shared files or runs its
own launch and restoration. One that is waiting for the user to play marks its claim `await-user`; a queued headless
test may then take the slot, runs on whatever that session staged (its own backup captures the staged files and puts
them back), and leaves a note naming its launch, so the waiting session's restore can attribute what changed.
"""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import shared_claims as sc  # noqa: E402

ME = os.getpid()
CONFIG, LIVE = sc.SLOTS
live = lambda pid, start: True  # noqa: E731
none = lambda: []  # noqa: E731


@pytest.fixture
def L(tmp_path, monkeypatch):
    led = tmp_path / "claims.json"
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(led))
    monkeypatch.setenv("SHARED_CLAIMS_LOCK", str(tmp_path / "claims.lock"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))   # no real machine pin
    return led


def _staged_dev_session():
    sc.claim(CONFIG, "dev", "swap in the round-3 test install", session="dev")
    return sc.await_user("dev", staged=True, note="the round-3 test install is in place")


def test_await_user_marks_the_owners_claims_and_a_new_claim_clears_it(L):
    marked = _staged_dev_session()
    assert marked == [CONFIG]
    details = sc.Ledger(L).details(CONFIG)
    assert details["awaiting_user"]["staged"] is True
    assert details["awaiting_user"]["note"] == "the round-3 test install is in place"
    sc.claim(CONFIG, "dev", "restore after play", session="dev")
    assert "awaiting_user" not in sc.Ledger(L).details(CONFIG)


def test_await_user_refuses_an_owner_that_holds_nothing(L):
    with pytest.raises(sc.Refused, match="holds no slot"):
        sc.await_user("dev")


def test_a_queued_headless_test_takes_a_slot_whose_holder_only_awaits_the_user(L):
    _staged_dev_session()
    sc.enqueue("probe", "souls visibility, unpaused", ME, "background", alive=live, files=[])
    turn = sc.take_turn("probe", alive=live, games=none)
    assert turn["turn"] is True
    ledger = sc.Ledger(L)
    assert ledger.value[CONFIG] == ledger.value[LIVE] == "probe"
    note = ledger.value[sc.RELEASES][sc.key(CONFIG)]
    assert note["prior_owner"] == "dev" and note["by"] == "probe"
    assert note["staged"] is True and note["ticket"] == turn["ticket"]
    assert "souls visibility, unpaused" in note["why"] and "staged" in note["why"]


def test_the_waiting_session_is_told_which_launch_took_its_slot(L):
    _staged_dev_session()
    sc.enqueue("probe", "souls visibility, unpaused", ME, "background", alive=live, files=[])
    sc.take_turn("probe", alive=live, games=none)
    with pytest.raises(sc.Refused, match=r"released by probe .*queued launch"):
        sc.check(CONFIG, "dev")


def test_the_waiting_session_reclaims_for_its_restore_once_the_run_is_done(L):
    _staged_dev_session()
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    sc.take_turn("probe", alive=live, games=none)
    with pytest.raises(sc.Refused, match="held by 'probe'"):
        sc.claim(CONFIG, "dev", "restore after play", session="dev")
    for slot in sc.SLOTS:
        sc.release(slot, "probe")
    sc.claim(CONFIG, "dev", "restore after play", session="dev")
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_a_holder_that_did_not_mark_await_user_still_blocks_the_queue_and_is_told_the_rule(L):
    sc.claim(CONFIG, "dev", "swap", session="dev")
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    waiting = sc.take_turn("probe", alive=live, games=none)
    assert waiting["turn"] is False and "slot held" in waiting["waiting_for"]
    assert "await-user" in waiting["waiting_for"]


def test_a_play_ticket_never_takes_an_awaiting_slot(L):
    _staged_dev_session()
    sc.enqueue("user-play", "the user's session", ME, "shared", alive=live, kind="play")
    waiting = sc.take_turn("user-play", alive=live, games=none)
    assert waiting["turn"] is False and "slot held" in waiting["waiting_for"]
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_a_running_game_still_holds_off_a_turn_over_an_awaiting_holder(L):
    _staged_dev_session()
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    waiting = sc.take_turn("probe", alive=live, games=lambda: ["SkyrimVR.exe"])
    assert waiting["turn"] is False and "game or VR running" in waiting["waiting_for"]
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_an_awaiting_holder_with_an_unfinished_restore_is_not_overtaken(L, tmp_path):
    _staged_dev_session()
    state = tmp_path / "run-state.json"
    state.write_text("{}", encoding="utf-8")
    sc.mark_restore_pending("dev", state)
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    waiting = sc.take_turn("probe", alive=live, games=none)
    assert waiting["turn"] is False and "restoration has not finished" in waiting["waiting_for"]
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_status_says_a_claim_awaits_the_user(L):
    _staged_dev_session()
    row = [r for r in sc.status(games=none, alive=live) if r["slot"] == CONFIG][0]
    assert row["verdict"] == "live" and "awaiting the user" in row["why"]


def test_the_cli_marks_await_user(L, capsys):
    sc.claim(CONFIG, "dev", "swap", session="dev")
    assert sc.main(["await-user", "--owner", "dev", "--staged", "--note", "test install in place"]) == 0
    assert json.loads(capsys.readouterr().out) == [CONFIG]
    assert sc.Ledger(L).details(CONFIG)["awaiting_user"]["staged"] is True
