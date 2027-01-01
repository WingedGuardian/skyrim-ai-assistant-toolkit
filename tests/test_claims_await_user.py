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
# A second live process that is not this one. Not ME + 1: Windows ignores a PID's two low bits, so ME + 1 is
# this very process there, while on Linux it is usually no process at all and enqueue refuses it.
OTHER = os.getppid()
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
    note = ledger.value[sc.OVERTAKES]["dev|" + sc.key(CONFIG)]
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
    sc.enqueue("user-play", "the user's session", ME, "background", alive=live, kind="play")  # kind alone decides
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


def test_the_holders_own_queued_run_clears_its_mark_so_no_test_cuts_in(L):
    """Review C1: while the holder's own run prepares or restores, no game runs; the mark must not let a test in."""
    _staged_dev_session()
    sc.enqueue("dev", "dev's own check", ME, "background", alive=live, files=[])
    assert sc.take_turn("dev", alive=live, games=none)["turn"] is True
    assert "awaiting_user" not in sc.Ledger(L).details(CONFIG)
    sc.enqueue("probe", "r", OTHER, "background", alive=live, files=[])
    waiting = sc.take_turn("probe", alive=live, games=none)
    assert waiting["turn"] is False and sc.Ledger(L).value[CONFIG] == "dev"
    sc.release(CONFIG, "dev")                    # the run is over, the claim from before it is back
    back = sc.Ledger(L).details(CONFIG)
    assert back["reason"].startswith("swap in") and "awaiting_user" not in back


def test_a_queued_test_on_the_users_desktop_does_not_take_an_awaiting_slot(L):
    """Review I3: only a run on a private background desktop may cut in; a window on the user's desktop may not."""
    _staged_dev_session()
    sc.enqueue("probe", "r", ME, "current", alive=live, files=[])
    waiting = sc.take_turn("probe", alive=live, games=none)
    assert waiting["turn"] is False and "background" in waiting["waiting_for"]
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_the_note_for_a_run_with_its_own_journal_does_not_say_it_wrote_nothing(L):
    """Review I1: vr-headless declares files=[] because it keeps its own journal."""
    _staged_dev_session()
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    sc.take_turn("probe", alive=live, games=none)
    with pytest.raises(sc.Refused) as refused:
        sc.check(CONFIG, "dev")
    assert "own journal" in str(refused.value) and "no declared files" not in str(refused.value)


def test_the_overtake_note_survives_later_turns_until_the_waiting_session_claims_again(L):
    """Review I2: a later turn by another session must not wipe the note the waiting session needs for its restore."""
    _staged_dev_session()
    sc.enqueue("probe", "first run", ME, "background", alive=live, files=[])
    sc.take_turn("probe", alive=live, games=none)
    for slot in sc.SLOTS:
        sc.release(slot, "probe")
    sc.enqueue("probe2", "second run", OTHER, "background", alive=live, files=[])
    assert sc.take_turn("probe2", alive=live, games=none)["turn"] is True
    with pytest.raises(sc.Refused, match=r"released by probe .*first run"):
        sc.check(CONFIG, "dev")
    for slot in sc.SLOTS:
        sc.release(slot, "probe2")
    row = sc.claim(CONFIG, "dev", "restore after play", session="dev")
    assert "first run" in row["overtaken"]["why"], "the re-claim hands the note over once"
    assert "first run" not in json.dumps(sc.Ledger(L).value)


def test_the_overtake_is_logged_with_what_the_run_wrote(L, tmp_path):
    _staged_dev_session()
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    sc.take_turn("probe", alive=live, games=none)
    rows = [json.loads(x) for x in Path(str(L) + ".claims-log.jsonl").read_text(encoding="utf-8").splitlines()]
    over = [r for r in rows if r.get("event") == "overtake"]
    assert over and "why" in over[0] and "context" in over[0]


def test_status_offers_the_slot_only_when_a_queued_test_could_take_it(L, tmp_path):
    """Review M1: a marked holder with an unfinished restore is not on offer."""
    _staged_dev_session()
    state = tmp_path / "run-state.json"
    state.write_text("{}", encoding="utf-8")
    sc.mark_restore_pending("dev", state)
    row = [r for r in sc.status(games=none, alive=live) if r["slot"] == CONFIG][0]
    assert "may take it" not in row["why"]


def test_a_marked_holder_on_a_ledger_another_tool_rewrote_is_not_overtaken(L):
    """Review M3: details another tool made stale are not proof of the mark."""
    _staged_dev_session()
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    value = json.loads(L.read_text(encoding="utf-8"))
    value["updated"] = "2026-11-15T03:00:00-05:00"
    L.write_text(json.dumps(value, indent=1), encoding="utf-8")
    assert sc.take_turn("probe", alive=live, games=none)["turn"] is False
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_a_marked_holder_with_unrestored_test_files_is_not_overtaken(L):
    _staged_dev_session()
    ledger = sc.Ledger(L)
    ledger.details(CONFIG)["context"] = "C:/nowhere/context"
    ledger.save(sc.now_utc())
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    assert sc.take_turn("probe", alive=live, games=none)["turn"] is False
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_one_awaiting_slot_does_not_open_the_other_slots_ordinary_holder(L):
    _staged_dev_session()
    sc.claim(LIVE, "other", "its own test", session="other")
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    waiting = sc.take_turn("probe", alive=live, games=none)
    assert waiting["turn"] is False and "'other'" in waiting["waiting_for"]
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_touch_keeps_the_await_user_mark(L):
    _staged_dev_session()
    sc.touch("dev")
    assert sc.Ledger(L).details(CONFIG)["awaiting_user"]["staged"] is True


def test_a_ticket_behind_another_does_not_take_an_awaiting_slot(L):
    _staged_dev_session()
    sc.enqueue("first", "r", ME, "background", alive=live, files=[])
    sc.enqueue("second", "r", OTHER, "background", alive=live, files=[])
    waiting = sc.take_turn("second", alive=live, games=none)
    assert waiting["turn"] is False and "ahead" in waiting["waiting_for"]
    assert sc.Ledger(L).value[CONFIG] == "dev"


def test_marking_await_user_after_another_tool_rewrote_the_ledger_restores_trust(L):
    """The holder marking itself is the holder acting: a queued test may then take the slot."""
    sc.claim(CONFIG, "dev", "swap", session="dev")
    value = json.loads(L.read_text(encoding="utf-8"))
    value["updated"] = "2026-11-15T03:00:00-05:00"
    L.write_text(json.dumps(value, indent=1), encoding="utf-8")
    sc.await_user("dev", staged=True)
    sc.enqueue("probe", "r", ME, "background", alive=live, files=[])
    assert sc.take_turn("probe", alive=live, games=none)["turn"] is True
