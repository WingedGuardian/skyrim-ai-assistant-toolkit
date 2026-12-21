"""Play-session claims (user ruling 2026-12-04): a queue turn handed to the user's game frees when that game closes."""
import datetime
import json
import os
import sys
from pathlib import Path

import pytest

from conftest import REPO  # noqa: E402
sys.path.insert(0, str(REPO / "tools"))
import shared_claims as sc  # noqa: E402

SHARED, LIVE = sc.SLOTS
T0 = datetime.datetime(2026, 12, 4, 6, 0, tzinfo=datetime.timezone.utc)
GAME_PID, GAME_START = 4242, "2026-12-04T06:00:00.000000+00:00"
STUB_PID = 4343                     # a launcher that is running but is not a game


def at(minutes):
    return T0 + datetime.timedelta(minutes=minutes)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "work-status.json"
    path.write_bytes(b'{\n "updated": null,\n "active_shared_config_owner": null,\n "active_live_test_owner": null\n}\n')
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(path))
    monkeypatch.delenv("SHARED_CLAIMS_LOCK", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-pin"))       # no machine pin in a test
    monkeypatch.setattr(sc, "process_start", lambda pid: GAME_START if int(pid) in (GAME_PID, STUB_PID) else None)
    monkeypatch.setattr(sc, "process_image", lambda pid: {GAME_PID: "x4.exe", STUB_PID: "steam.exe"}.get(int(pid)), raising=False)
    return path


def hold_both(owner="x4run-1-ab", minutes=0):
    for slot in sc.SLOTS:
        sc.claim(slot, owner, "queued launch: X4 play user play session", now=at(minutes))


def verdicts(minutes, alive, games=lambda: []):
    return {row["slot"]: row for row in sc.status(now=at(minutes), alive=alive, games=games)}


def game_alive(pid, start):
    return int(pid) == GAME_PID and start == GAME_START


def nothing_alive(pid, start):
    return False


def test_a_play_claim_frees_at_once_when_its_game_has_closed(ledger):
    hold_both()
    sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))
    for row in verdicts(1, nothing_alive).values():
        assert row["verdict"] == "quiet-releasable", row
        assert "play session's game 4242 has closed" in row["why"]
    done = sc.release_stale(LIVE, "x4run-2-cd", now=at(1), alive=nothing_alive, games=lambda: [])
    assert done["released"] is True and done["prior_owner"] == "x4run-1-ab"


def test_a_play_claim_is_live_while_its_game_runs(ledger):
    hold_both()
    sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))
    for row in verdicts(120, game_alive).values():
        assert row["verdict"] == "live" and "4242 is running" in row["why"]
    with pytest.raises(sc.Refused):
        sc.release_stale(LIVE, "x4run-2-cd", now=at(120), alive=game_alive, games=lambda: [])


def test_a_play_claim_is_live_while_any_game_or_vr_runs(ledger):
    hold_both()
    sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))
    for row in verdicts(1, nothing_alive, games=lambda: ["vrserver.exe"]).values():
        assert row["verdict"] == "live" and "vrserver.exe" in row["why"]


def test_an_ordinary_claim_still_waits_the_quiet_period(ledger):
    hold_both()
    for row in verdicts(1, nothing_alive).values():
        assert row["verdict"] == "live" and "min ago" in row["why"]
    for row in verdicts(sc.QUIET_MINUTES + 1, nothing_alive).values():
        assert row["verdict"] == "quiet-releasable"


def test_an_ordinary_process_claim_whose_holder_died_still_waits_the_quiet_period(ledger):
    for slot in sc.SLOTS:
        sc.claim(slot, "x4run-1-ab", "queued launch: X4 menu-only main menu", pid=GAME_PID, now=at(0))
    for row in verdicts(1, nothing_alive).values():
        assert row["details"]["kind"] == "process"
        assert row["verdict"] == "live" and "min ago" in row["why"]


def test_a_play_claim_without_a_recorded_game_is_not_released_early(ledger):
    hold_both()
    value = json.loads(ledger.read_text(encoding="utf-8"))
    for slot in sc.SLOTS:
        value["claim_details"]["slot:" + slot]["kind"] = "play"    # pid stays None: nothing bounds it
    ledger.write_text(json.dumps(value), encoding="utf-8")
    for row in verdicts(1, nothing_alive).values():
        assert row["verdict"] == "live" and "min ago" in row["why"]


def test_a_process_claim_named_play_by_reason_alone_is_not_a_play_claim(ledger):
    hold_both()
    for row in verdicts(1, nothing_alive).values():
        assert row["details"]["kind"] != "play"
        assert row["verdict"] == "live"


def test_bind_play_records_the_game_and_keeps_the_owner(ledger):
    hold_both()
    assert sc.bind_play("x4run-1-ab", GAME_PID, now=at(0)) == list(sc.SLOTS)
    value = json.loads(ledger.read_text(encoding="utf-8"))
    for slot in sc.SLOTS:
        row = value["claim_details"]["slot:" + slot]
        assert (value[slot], row["owner"], row["kind"], row["pid"], row["pid_start"]) == (
            "x4run-1-ab", "x4run-1-ab", "play", GAME_PID, GAME_START)
        assert row["reason"].startswith("play session: ")
        assert sc.check(slot, "x4run-1-ab")["held"] is True
    log = (Path(str(ledger) + ".claims-log.jsonl")).read_text(encoding="utf-8")
    assert '"event": "bind-play"' in log


def test_bind_play_refuses_an_owner_without_both_slots(ledger):
    sc.claim(SHARED, "x4run-1-ab", "x", now=at(0))
    with pytest.raises(sc.Refused, match="only active_shared_config_owner"):
        sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))
    with pytest.raises(sc.Refused, match="must hold both slots"):
        sc.bind_play("someone-else", GAME_PID, now=at(0))
    value = json.loads(ledger.read_text(encoding="utf-8"))
    assert value["claim_details"]["slot:" + SHARED]["kind"] != "play"


def test_bind_play_refuses_a_game_that_is_not_running(ledger):
    hold_both()
    with pytest.raises(sc.Refused, match="not running"):
        sc.bind_play("x4run-1-ab", 9999, now=at(0))


def test_bind_play_refuses_a_ledger_other_than_the_machine_pin(ledger, tmp_path, monkeypatch):
    pin = sc.machine_pin_path()                   # a per-test path (tests/conftest.py), never the machine's real pin
    pin.parent.mkdir(parents=True, exist_ok=True)
    pin.write_text(json.dumps({"ledger": str(tmp_path / "the-real-one.json")}), encoding="utf-8")
    with pytest.raises(sc.Refused, match="machine's launch ledger"):
        sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))


def test_the_command_line_binds_a_play_session(ledger, capsys):
    hold_both()
    assert sc.main(["bind-play", "--owner", "x4run-1-ab", "--pid", str(GAME_PID)]) == 0
    assert json.loads(capsys.readouterr().out) == list(sc.SLOTS)
    assert sc.main(["bind-play", "--owner", "nobody", "--pid", str(GAME_PID)]) == 3


def test_bind_play_refuses_a_process_that_is_not_a_game(ledger):
    """Skyrim review 2026-12-04: a launcher bound before the game appears would read as closed at once."""
    hold_both()
    with pytest.raises(sc.Refused, match="'steam.exe', not a game process"):
        sc.bind_play("x4run-1-ab", STUB_PID, now=at(0))
    value = json.loads(ledger.read_text(encoding="utf-8"))
    assert all(value["claim_details"]["slot:" + s]["kind"] != "play" for s in sc.SLOTS)


def test_bind_play_refuses_when_the_process_name_cannot_be_read(ledger, monkeypatch):
    hold_both()

    def unreadable(pid):
        raise sc.Unknown("access denied")
    monkeypatch.setattr(sc, "process_image", unreadable)
    with pytest.raises(sc.Unknown):
        sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))
    value = json.loads(ledger.read_text(encoding="utf-8"))
    assert all(value["claim_details"]["slot:" + s]["kind"] != "play" for s in sc.SLOTS)


def test_process_image_names_a_real_running_process():
    """Unfaked: the reader itself, on this platform (the fixture fakes it everywhere else)."""
    assert sc.process_image(os.getpid()).startswith("python")
    assert sc.process_image(2 ** 22 + 7) is None


def test_binding_play_after_another_tool_rewrote_the_ledger_restores_trust(ledger):
    """The owner binding its own play session is the owner acting: the game's exit frees the turn as usual."""
    hold_both()
    value = json.loads(ledger.read_text())
    value["updated"] = "2026-11-15T03:00:00-05:00"                    # another tool rewrote the file
    ledger.write_text(json.dumps(value, indent=1))
    sc.bind_play("x4run-1-ab", GAME_PID, now=at(0))
    for row in verdicts(1, nothing_alive).values():
        assert row["verdict"] == "quiet-releasable", row
