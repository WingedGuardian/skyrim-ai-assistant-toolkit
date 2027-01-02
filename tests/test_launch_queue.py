"""shared_claims launch queue, vr-headless --queue helpers and the devbench_own guard (fake processes, temp ledger)."""
import json, os, sys, time, importlib.util
from pathlib import Path
import pytest
REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))
import shared_claims as sc
import devbench_own as dbo

ME = os.getpid()


@pytest.fixture
def L(tmp_path, monkeypatch):
    led = tmp_path / "claims.json"
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(led))
    monkeypatch.setenv("SHARED_CLAIMS_LOCK", str(tmp_path / "claims.lock"))
    game = tmp_path / "game"                            # the launchers look for SKSE before they queue
    game.mkdir()
    (game / "sksevr_loader.exe").touch()
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(game))
    return led


@pytest.fixture(autouse=True)
def no_machine_pin(tmp_path, monkeypatch):
    """The real machine pin (if this machine has one) must not decide these tests; the pin tests set their own."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))


def _pin(ledger):
    pin = sc.machine_pin_path()
    pin.parent.mkdir(parents=True, exist_ok=True)
    pin.write_text(json.dumps({"ledger": str(ledger)}), encoding="utf-8")
    return pin


live = lambda pid, start: True
none = lambda: []


def test_a_private_ledger_cannot_join_the_queue_or_take_a_turn_when_the_machine_is_pinned(L, tmp_path):
    _pin(tmp_path / "the-real-ledger.json")
    for call in (lambda: sc.enqueue("x4run", "test", ME, "background", alive=live, files=[]),
                 lambda: sc.take_turn("x4run", alive=live, games=none),
                 lambda: sc.dequeue("x4run", alive=live)):
        with pytest.raises(sc.Refused, match="launch ledger is"):
            call()
    assert not L.exists()


def test_the_pinned_ledger_queues_normally(L):
    _pin(L)
    sc.enqueue("a", "test", ME, "background", alive=live, files=[])
    assert [t["owner"] for t in sc.queue_status(alive=live)] == ["a"]


def test_slot_claims_may_still_use_their_own_ledger_under_a_pin(L, tmp_path):
    L.write_text('{"active_shared_config_owner": null, "active_live_test_owner": null}', encoding="utf-8")
    _pin(tmp_path / "the-real-ledger.json")
    sc.claim("active_shared_config_owner", "gateway", "test", session="gateway")
    sc.release("active_shared_config_owner", "gateway")


def test_an_unreadable_pin_refuses_instead_of_falling_back(L):
    pin = sc.machine_pin_path()
    pin.parent.mkdir(parents=True, exist_ok=True)
    pin.write_text("{not json", encoding="utf-8")
    with pytest.raises(sc.Refused, match="unreadable"):
        sc.enqueue("a", "test", ME, "background", alive=live, files=[])


def test_fifo_and_turn_claims_both_slots_bound_to_pid(L):
    sc.enqueue("a", "r", ME, "background", approved_at="t0", alive=live, files=[])
    sc.enqueue("b", "r", ME, "background", alive=live, files=[])
    # b is second: must wait even though the install is free (red if FIFO is ignored)
    s = sc.take_turn("b", alive=live, games=none)
    assert s["turn"] is False and s["position"] == 2 and "ahead" in s["waiting_for"]
    t = sc.take_turn("a", alive=live, games=none)
    assert t["turn"] and t["approved_at"] == "t0"
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        assert led.value[slot] == "a" and led.details(slot)["pid"] == ME and led.details(slot)["reason"].startswith("queued launch")
    # a's ticket is gone; b is now head but slots are held by a (red if held slots are ignored)
    s = sc.take_turn("b", alive=live, games=none)
    assert s["turn"] is False and "slot held" in s["waiting_for"]


def test_game_running_blocks_turn(L):
    sc.enqueue("a", "r", ME, "background", alive=live, files=[])
    s = sc.take_turn("a", alive=live, games=lambda: ["skyrimvr.exe"])
    assert s["turn"] is False and "game or VR running" in s["waiting_for"]


def test_dead_ticket_never_blocks(L):
    sc.enqueue("dead", "r", ME, "background", alive=live, files=[])
    sc.enqueue("b", "r", ME, "background", alive=live, files=[])
    dead_only = lambda pid, start: False if False else True
    # mark 'dead' ticket dead by editing its pid_start so our fake alive says no
    v = json.loads(L.read_text()); v[sc.QUEUE][0]["pid_start"] = "gone"; L.write_text(json.dumps(v))
    alive = lambda pid, start: start != "gone"
    t = sc.take_turn("b", alive=alive, games=none)
    assert t["turn"] is True
    assert sc.queue_status(alive=alive) == []


def test_reentrant_enqueue_and_dequeue(L):
    a1 = sc.enqueue("a", "r", ME, "background", alive=live, files=[])
    a2 = sc.enqueue("a", "r", ME, "background", alive=live, files=[])
    assert a1["ticket"] == a2["ticket"] and len(sc.queue_status(alive=live)) == 1
    assert sc.dequeue("a", alive=live)["removed"] == 1
    with pytest.raises(sc.Refused):
        sc.take_turn("a", alive=live, games=none)


def test_unreadable_process_list_waits(L):
    sc.enqueue("a", "r", ME, "background", alive=live, files=[])
    def boom(): raise sc.Unknown("x")
    assert sc.take_turn("a", alive=live, games=boom)["turn"] is False


def test_guard_refuses_other_game():
    assert dbo.guard(111, read=lambda: {"pid": 111})["pid"] == 111
    with pytest.raises(dbo.NotYours):
        dbo.guard(111, read=lambda: {"pid": 222})       # red if the guard compared nothing


def test_session_pid_reads_vr_headless_state_and_refuses_closed_or_foreign(tmp_path):
    """The layout vr-headless.py itself writes (state.json, session.processes); review 2026-12-08: the recovered
    tool read the Skyrim VR install's own session files, which the toolkit never writes."""
    st = {"mode": "on", "session": {"creator_pid": 5, "processes": [{"ProcessName": "vrserver", "Id": 1},
                                                                   {"ProcessName": "SkyrimVR", "Id": 4242}]}}
    (tmp_path / "state.json").write_text(json.dumps(st))
    assert dbo.session_pid(state_dir=tmp_path) == 4242
    with pytest.raises(dbo.NotYours):
        dbo.session_pid(creator=6, state_dir=tmp_path)
    (tmp_path / "state.json").rename(tmp_path / "state-closed-1.json")         # `off` closes the state file
    with pytest.raises(dbo.NotYours, match="no active"):
        dbo.session_pid(state_dir=tmp_path)


def test_session_pid_matches_the_state_the_launcher_writes():
    """Pin the field names to vr-headless.py's own writer, so a rename there cannot strand this tool."""
    src = (TOOLS / "vr-headless.py").read_text(encoding="utf-8")
    assert '"creator_pid": os.getpid()' in src and '"processes": []' in src
    assert 'state_dir() / "state.json"' in src


def test_guard_refuses_a_health_answer_without_a_pid():
    with pytest.raises(dbo.NotYours):
        dbo.guard(111, read=lambda: {"pid": None})


def test_launcher_wait_for_turn_and_timeout(L, monkeypatch):
    spec = importlib.util.spec_from_file_location("vrh", TOOLS / "vr-headless.py"); vrh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vrh)
    monkeypatch.setattr(sc, "running_games", lambda: [])
    t = vrh.wait_for_turn("a", "background", "r", "t0", 1, sleep=lambda s: None)
    assert t["turn"] and sc.Ledger(L).value["active_live_test_owner"] == "a"
    vrh.release_queued_claims("a")
    assert all(sc.Ledger(L).value.get(s) is None for s in sc.SLOTS)
    # timeout path removes the ticket (red if a timed-out waiter keeps blocking the queue)
    monkeypatch.setattr(sc, "running_games", lambda: ["skyrimvr.exe"])
    ticks = iter(range(0, 10000, 100))
    with pytest.raises((RuntimeError, vrh.Refused)):
        vrh.wait_for_turn("b", "background", "r", None, 1, sleep=lambda s: None, clock=lambda: next(ticks))
    assert sc.queue_status() == []


def test_release_queued_claims_leaves_normal_claims(L):
    sc.claim("active_live_test_owner", "a", "manual", session="s")
    spec = importlib.util.spec_from_file_location("vrh", TOOLS / "vr-headless.py"); vrh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vrh)
    vrh.release_queued_claims("a")
    assert sc.Ledger(L).value["active_live_test_owner"] == "a"   # red if it released a non-queued claim


def test_cli_queue_flags_need_owner_and_queue(L, capsys):
    spec = importlib.util.spec_from_file_location("vrh", TOOLS / "vr-headless.py"); vrh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vrh)
    assert vrh.main(["run", "--queue", "--desktop", "background"]) == 2
    assert "--queue needs --owner" in capsys.readouterr().err
    assert vrh.main(["run", "--hold", "--owner", "a", "--desktop", "background"]) == 2
    assert "--hold needs --queue" in capsys.readouterr().err
    assert sc.queue_status() == []          # nothing was enqueued by a refused command


def _vrh():
    spec = importlib.util.spec_from_file_location("vrh_q", TOOLS / "vr-headless.py")
    vrh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vrh)
    return vrh


def test_a_busy_lock_during_a_poll_only_delays_the_turn(L, monkeypatch):
    """Review 2026-12-08: a busy ledger lock threw the waiter out of the queue with a traceback."""
    vrh = _vrh()
    monkeypatch.setattr(sc, "enqueue", lambda *a, **k: {"owner": "a", "ticket": "t"})
    answers = [sc.Refused("the ledger lock is busy: x"), sc.Unknown("process list"), {"turn": True}]

    def take(owner, **_):
        r = answers.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(sc, "take_turn", take)
    assert vrh.wait_for_turn("a", "background", "t", None, 5, sleep=lambda s: None)["turn"] is True


def test_a_queue_refusal_is_a_clean_refusal_and_removes_the_ticket(L, monkeypatch):
    vrh = _vrh()
    removed = []
    monkeypatch.setattr(sc, "enqueue", lambda *a, **k: {"owner": "a", "ticket": "t"})
    monkeypatch.setattr(sc, "take_turn", lambda owner, **_: (_ for _ in ()).throw(sc.Refused("a has no live ticket")))
    monkeypatch.setattr(sc, "dequeue", lambda owner, **kw: removed.append(owner) or {"removed": 1})
    with pytest.raises(vrh.Refused, match="no live ticket"):
        vrh.wait_for_turn("a", "background", "t", None, 5, sleep=lambda s: None)
    assert removed == ["a"]


def test_a_refused_enqueue_is_a_clean_refusal(L, monkeypatch):
    vrh = _vrh()
    monkeypatch.setattr(sc, "enqueue", lambda *a, **k: (_ for _ in ()).throw(sc.Refused("pinned elsewhere")))
    with pytest.raises(vrh.Refused, match="the launch queue refused: pinned elsewhere"):
        vrh.wait_for_turn("a", "background", "t", None, 5)


def test_a_turn_keeps_a_claim_its_owner_already_held_so_the_run_never_releases_it(L, monkeypatch):
    """Review 2026-12-08: take_turn relabelled an earlier claim as "queued launch", and the run's cleanup released it."""
    L.write_text('{"active_shared_config_owner": null, "active_live_test_owner": null}', encoding="utf-8")
    sc.claim("active_shared_config_owner", "a", "config work", pid=ME)
    sc.enqueue("a", "test", ME, "background", alive=live, files=[])
    assert sc.take_turn("a", alive=live, games=lambda: [])["turn"] is True
    ledger = sc.Ledger(L)
    assert all(ledger.details(slot)["reason"].startswith("queued launch") for slot in sc.SLOTS), "one turn, for every reader"
    vrh = _vrh()
    monkeypatch.setattr(sc, "ledger_path", lambda *a: L)
    vrh.release_queued_claims("a")
    after = sc.Ledger(L)
    assert after.value["active_shared_config_owner"] == "a"     # red if the earlier claim was released
    assert after.details("active_shared_config_owner")["reason"] == "config work"
    assert after.value["active_live_test_owner"] is None


def test_a_waiting_poll_does_not_rewrite_the_ledger(L):
    L.write_text('{"active_shared_config_owner": "other", "active_live_test_owner": null}', encoding="utf-8")
    sc.enqueue("a", "test", ME, "background", alive=live, files=[])
    before = L.read_bytes()
    assert sc.take_turn("a", alive=live, games=lambda: [])["turn"] is False
    assert L.read_bytes() == before                             # red if every poll saves



# --------------------------------------------------------------------------- review 2026-12-08, part A #4 #6 #8 #10

PARENT = os.getppid()


def test_a_second_process_cannot_share_an_owners_ticket(L):
    sc.enqueue("a", "test", ME, "background", alive=live, files=[])
    assert sc.enqueue("a", "test", ME, "background", alive=live, files=[])["pid"] == ME     # same process: re-entrant
    with pytest.raises(sc.Refused, match="already queued by process"):
        sc.enqueue("a", "test", PARENT, "background", alive=live, files=[])


def test_a_waiter_cleaning_up_removes_only_its_own_ticket(L):
    sc.enqueue("a", "test", PARENT, "background", alive=live, files=[])
    assert sc.dequeue("a", alive=live, pid=ME)["removed"] == 0      # another process's ticket stays
    assert [t["owner"] for t in sc.queue_status(alive=live)] == ["a"]
    assert sc.dequeue("a", alive=live)["removed"] == 1              # the CLI (a person cancelling) removes it


def test_wait_for_turn_dequeues_by_its_own_pid(L, monkeypatch):
    vrh = _vrh()
    seen = {}
    monkeypatch.setattr(sc, "take_turn", lambda owner, **_: (_ for _ in ()).throw(KeyboardInterrupt()))
    real = sc.dequeue
    monkeypatch.setattr(sc, "dequeue", lambda owner, **kw: seen.update(kw) or real(owner, **kw))
    with pytest.raises(KeyboardInterrupt):
        vrh.wait_for_turn("a", "background", "r", None, 1, sleep=lambda s: None)
    assert seen.get("pid") == ME


def test_claims_of_a_run_go_to_the_pinned_ledger(L, tmp_path, monkeypatch):
    real = tmp_path / "the-real-ledger.json"
    real.write_text('{"active_shared_config_owner": "a", "active_live_test_owner": null}', encoding="utf-8")
    L.write_text('{"active_shared_config_owner": null, "active_live_test_owner": null}', encoding="utf-8")
    _pin(real)
    vrh = _vrh()
    monkeypatch.setenv("SHARED_CLAIMS_LOCK", str(tmp_path / "real.lock"))
    assert vrh.claim_live_test("a") == "a"
    assert sc.Ledger(real).value["active_live_test_owner"] == "a"   # red if it claimed in $SHARED_CLAIMS_LEDGER
    assert sc.Ledger(L).value["active_live_test_owner"] is None
    vrh.release_live_test("a")
    assert sc.Ledger(real).value["active_live_test_owner"] is None


def test_touch_without_a_ledger_leaves_no_lock_file(tmp_path, monkeypatch):
    led = tmp_path / "none.json"
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(led))
    monkeypatch.delenv("SHARED_CLAIMS_LOCK", raising=False)
    vrh = _vrh()
    vrh.touch_claim("a")
    assert list(tmp_path.glob("none*")) == []


def test_a_failed_restore_keeps_the_runs_claims(L, monkeypatch):
    L.write_text('{"active_shared_config_owner": null, "active_live_test_owner": null}', encoding="utf-8")
    vrh = _vrh()
    monkeypatch.setattr(vrh, "IS_WINDOWS", True)
    states = iter([None, {"mode": "on", "session": {"processes": []}}])
    monkeypatch.setattr(vrh, "load_state", lambda: next(states))

    def session(desktop, **_):
        raise vrh.Refused("restore did not verify")
    monkeypatch.setattr(vrh, "_run_session", session)
    with pytest.raises(vrh.Refused):
        vrh.cmd_run("background")
    assert sc.Ledger(L).value["active_live_test_owner"] == "vr-headless"   # red if released on a half-restored install
    assert vrh.RESTORE_UNFINISHED is True
    marked = sc.Ledger(L).details("active_live_test_owner").get("restore_pending")
    assert marked and marked.endswith("state.json")          # red if another session could release it by age


def test_a_run_refused_before_changing_anything_still_releases(L, monkeypatch):
    L.write_text('{"active_shared_config_owner": null, "active_live_test_owner": null}', encoding="utf-8")
    vrh = _vrh()
    monkeypatch.setattr(vrh, "IS_WINDOWS", True)
    prepared = {"mode": "on", "since": "x"}
    monkeypatch.setattr(vrh, "load_state", lambda: dict(prepared))   # an `on` made before the run, unchanged
    monkeypatch.setattr(vrh, "_run_session", lambda desktop, **_: (_ for _ in ()).throw(vrh.Refused("early")))
    with pytest.raises(vrh.Refused):
        vrh.cmd_run("background")
    assert sc.Ledger(L).value["active_live_test_owner"] is None
    assert vrh.RESTORE_UNFINISHED is False


def test_main_keeps_a_queued_turn_when_restore_is_unfinished(L, monkeypatch):
    vrh = _vrh()
    released = []
    monkeypatch.setattr(vrh, "wait_for_turn", lambda *a, **k: {"turn": True})
    monkeypatch.setattr(vrh, "release_queued_claims", lambda owner: released.append(owner))

    def run(desktop, **_):
        vrh.RESTORE_UNFINISHED = True
        return 3
    monkeypatch.setattr(vrh, "cmd_run", run)
    assert vrh.main(["run", "--owner", "a", "--queue", "--desktop", "background"]) == 3
    assert released == []                                            # red if the turn is handed on
    monkeypatch.setattr(vrh, "cmd_run", lambda desktop, **_: 0)
    vrh.RESTORE_UNFINISHED = False
    assert vrh.main(["run", "--owner", "a", "--queue", "--desktop", "background"]) == 0
    assert released == ["a"]


def test_hold_prints_the_full_rerun_command_and_exits_10(L, monkeypatch, capsys):
    vrh = _vrh()
    monkeypatch.setattr(vrh, "wait_for_turn", lambda *a, **k: {"turn": True})
    assert vrh.main(["run", "--owner", "a", "--queue", "--hold", "--desktop", "background"]) == 10
    out = capsys.readouterr().out
    assert "--desktop background --owner a" in out
    assert "shared_claims.py restore" not in out              # re-review N7: nothing listed, nothing to restore


def test_hold_keeps_the_flags_and_names_restore_when_files_were_listed(L, monkeypatch, capsys, tmp_path):
    """Re-review N7: the printed next command is the exact one (--park/--emu kept); a declined hold that listed
    files is told to restore before releasing."""
    vrh = _vrh()
    f = tmp_path / "x.yaml"
    monkeypatch.setattr(vrh, "wait_for_turn", lambda *a, files, **k: {"turn": True, "files": files, "game_files": []})
    assert vrh.main(["run", "--owner", "a", "--queue", "--hold", "--test-file", str(f), "--desktop", "background",
                     "--park", "--emu"]) == 10
    out = json.loads(capsys.readouterr().out)
    assert "run --desktop background --park --emu --owner a" in out["next"]
    # round 2: background --emu refuses until the driver is in place, so the preparation steps come first
    assert "close Steam, `bash tools/vr-headless.sh on --park --owner a` and `bash tools/vr-headless.sh emu on --owner a`" \
        in out["next"]
    assert out["if_declined"].startswith("python tools/shared_claims.py restore --owner a")


def test_hold_keeps_force_in_the_next_command(L, monkeypatch, capsys):
    vrh = _vrh()
    monkeypatch.setattr(vrh, "wait_for_turn", lambda *a, **k: {"turn": True})
    assert vrh.main(["run", "--owner", "a", "--queue", "--hold", "--desktop", "current", "--force"]) == 10
    out = json.loads(capsys.readouterr().out)
    assert "run `bash tools/vr-headless.sh run --desktop current --force --owner a`" in out["next"]
    assert "close Steam" not in out["next"]


# --------------------------------------------------------------------------- declared test files (user ruling 2026-12-08)

def test_a_test_that_lists_no_files_is_refused_and_a_play_session_is_not(L):
    for files in (None, "C:/one/file.yaml"):
        with pytest.raises(sc.Refused, match="must list the files"):
            sc.enqueue("a", "test", ME, "background", alive=live, files=files)
    with pytest.raises(sc.Refused, match="absolute"):
        sc.enqueue("a", "test", ME, "background", alive=live, files=["relative.yaml"])
    with pytest.raises(sc.Refused, match="play session lists no"):
        sc.enqueue("a", "play", ME, "background", alive=live, files=["C:/x.yaml"], kind="play")
    with pytest.raises(sc.Refused, match="unknown launch kind"):
        sc.enqueue("a", "r", ME, "background", alive=live, files=[], kind="other")
    sc.enqueue("player", "play", ME, "main", alive=live, kind="play")
    turn = sc.take_turn("player", alive=live, games=none)
    assert turn["turn"] and turn["context"] is None
    for slot in sc.SLOTS:
        sc.release(slot, "player")


def test_a_ticket_from_an_older_queue_without_files_gets_no_turn(L):
    sc.enqueue("old", "r", ME, "background", alive=live, files=[])
    v = json.loads(L.read_text())
    del v[sc.QUEUE][0]["files"], v[sc.QUEUE][0]["kind"]
    L.write_text(json.dumps(v))
    with pytest.raises(sc.Refused, match="must list the files"):
        sc.take_turn("old", alive=live, games=none)
    assert all(json.loads(L.read_text()).get(slot) is None for slot in sc.SLOTS)


def _staged_run(L, tmp_path):
    config = tmp_path / "live" / "NpcThoughts.yaml"
    config.parent.mkdir()
    config.write_bytes(b"enabled: true\ncooldown: 60\nhistory: 35\n")
    sc.enqueue("t", "test", ME, "background", alive=live, files=[str(config)])
    turn = sc.take_turn("t", alive=live, games=none)
    assert turn["turn"] and Path(turn["context"]).is_dir()
    config.write_bytes(b"enabled: false\ncooldown: 60\nhistory: 35\n")     # the test stages its change
    sc.seal("t")
    return config, turn


def test_the_turn_backs_up_and_release_waits_for_restore(L, tmp_path):
    config, turn = _staged_run(L, tmp_path)
    config.write_bytes(config.read_bytes().replace(b"history: 35", b"history: 50"))   # another session, mid-run
    for slot in sc.SLOTS:
        with pytest.raises(sc.Refused, match="not restored yet"):
            sc.release(slot, "t")
    with pytest.raises(sc.Refused, match="still running"):
        sc.restore("t", games=lambda: ["skyrimvr.exe"])
    report = sc.restore("t", games=none)
    assert report["merged"] == [str(config)]
    assert config.read_bytes() == b"enabled: true\ncooldown: 60\nhistory: 50\n"
    for slot in sc.SLOTS:
        sc.release(slot, "t")
    assert all(json.loads(L.read_text()).get(slot) is None for slot in sc.SLOTS)


def test_an_unrestored_test_is_never_released_as_stale(L, tmp_path):
    _staged_run(L, tmp_path)
    led = sc.Ledger(L)
    old = "2000-01-01T00:00:00Z"
    for slot in sc.SLOTS:
        led.details(slot)["last_activity"] = old
    led.save(sc.now_utc())
    gone = lambda pid, start: False
    row = sc.verdict(sc.Ledger(L), sc.SLOTS[0], alive=gone, games=none)
    assert row["verdict"] == "restore-unfinished" and "restore --owner t" in row["why"]
    with pytest.raises(sc.Refused, match="restore-unfinished"):
        sc.release_stale(sc.SLOTS[0], "someone", alive=gone, games=none)


def test_a_backup_that_cannot_be_taken_gives_no_turn(L, tmp_path):
    folder = tmp_path / "live"
    folder.mkdir()
    sc.enqueue("t", "test", ME, "background", alive=live, files=[str(folder)])     # a directory, not a file
    with pytest.raises(sc.Refused, match="could not be backed up"):
        sc.take_turn("t", alive=live, games=none)
    assert all(json.loads(L.read_text()).get(slot) is None for slot in sc.SLOTS)
    assert [t["owner"] for t in sc.queue_status(alive=live)] == ["t"]


def test_seal_and_restore_from_the_command_line(L, tmp_path, capsys):
    config, _ = _staged_run(L, tmp_path)
    sc.running_games, saved = (lambda: []), sc.running_games
    try:
        assert sc.main(["restore", "--owner", "t"]) == 0
    finally:
        sc.running_games = saved
    assert json.loads(capsys.readouterr().out)["restored"] == [str(config)]
    assert sc.main(["seal", "--owner", "nobody"]) == 3


def test_vr_headless_backs_up_listed_test_files_and_restores_them_before_release(L, tmp_path, monkeypatch, capsys):
    """User ruling 2026-12-08: a caller (e.g. a Delirium runner) lists the config files its test changes."""
    vrh = _vrh()
    config = tmp_path / "SkyrimNet.yaml"
    config.write_bytes(b"a: 1\nb: 2\nc: 3\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    turn = vrh.wait_for_turn("d", "background", "r", "t0", 1, sleep=lambda s: None, files=[str(config)])
    assert turn["turn"] and turn["files"] == [str(config.resolve())]
    config.write_bytes(b"a: 9\nb: 2\nc: 3\n")                  # the test stages its change
    vrh.seal_test_files("d")
    assert sc.test_files("d")["sealed"]
    config.write_bytes(b"a: 9\nb: 2\nc: 4\n")                  # another session edits during the run
    vrh.release_queued_claims("d")                             # not restored yet: the queue keeps the turn
    assert all(sc.Ledger(L).value.get(s) == "d" for s in sc.SLOTS)
    monkeypatch.setattr(sc, "running_games", lambda: ["skyrimvr.exe"])
    vrh.restore_test_files("d")                                # the game still runs: refused, turn kept
    assert "turn stays held" in capsys.readouterr().err and not sc.test_files("d")["restored"]
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.restore_test_files("d")
    assert config.read_bytes() == b"a: 1\nb: 2\nc: 4\n"
    vrh.release_queued_claims("d")
    assert all(sc.Ledger(L).value.get(s) is None for s in sc.SLOTS)


def test_vr_headless_without_listed_files_seals_and_restores_nothing(L, monkeypatch):
    vrh = _vrh()
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.wait_for_turn("e", "background", "r", None, 1, sleep=lambda s: None)
    assert sc.test_files("e") is None
    vrh.seal_test_files("e")
    vrh.restore_test_files("e")
    vrh.release_queued_claims("e")
    assert all(sc.Ledger(L).value.get(s) is None for s in sc.SLOTS)


def test_cli_test_file_needs_a_path_and_the_queue(L, capsys):
    vrh = _vrh()
    assert vrh.main(["run", "--queue", "--owner", "a", "--test-file", "--desktop", "background"]) == 2
    assert "--test-file needs a path" in capsys.readouterr().err
    assert vrh.main(["run", "--owner", "a", "--test-file", "C:/x.yaml", "--desktop", "background"]) == 2
    assert sc.queue_status() == []


def test_game_files_are_reset_after_the_run_and_their_live_copy_kept(L, tmp_path, monkeypatch, capsys):
    """User ruling 2026-12-09: SkyrimNet settings the test's game rewrites go back after the run (not saves)."""
    vrh = _vrh()
    settings = tmp_path / "Agents.yaml"
    settings.write_bytes(b"model: a\n")
    with pytest.raises(sc.Refused, match="play session lists no"):
        sc.enqueue("p", "play", ME, "main", alive=live, kind="play", game_files=[str(settings)])
    monkeypatch.setattr(sc, "running_games", lambda: [])
    turn = vrh.wait_for_turn("g", "background", "r", None, 1, sleep=lambda s: None, game_files=[str(settings)])
    assert turn["game_files"] == [str(settings.resolve())] and turn["context"]
    vrh.seal_test_files("g")
    settings.write_bytes(b"model: rewritten by the game\n")
    capsys.readouterr()                                    # what the queue said before the run
    vrh.restore_test_files("g")
    assert settings.read_bytes() == b"model: a\n"
    err = capsys.readouterr().err
    assert err.startswith("RESET: ") and str(Path(turn["context"]) / "0000.after-run") in err
    assert (Path(turn["context"]) / "0000.after-run").read_bytes() == b"model: rewritten by the game\n"
    vrh.release_queued_claims("g")
    assert all(sc.Ledger(L).value.get(s) is None for s in sc.SLOTS)


def test_a_reset_names_every_version_the_run_left(L, tmp_path, monkeypatch, capsys):
    """A restore that failed once and was repeated keeps a second version when a program wrote the file in between."""
    vrh = _vrh()
    settings = tmp_path / "Agents.yaml"
    settings.write_bytes(b"model: a\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    turn = vrh.wait_for_turn("g", "background", "r", None, 1, sleep=lambda s: None, game_files=[str(settings)])
    vrh.seal_test_files("g")
    settings.write_bytes(b"model: from the game\n")
    with monkeypatch.context() as once:
        def in_use(*args):
            raise OSError("in use")
        once.setattr(sc._declared_module(), "_replace", in_use)
        assert vrh.restore_test_files("g") is False
    settings.write_bytes(b"model: written after the game\n")
    capsys.readouterr()
    assert vrh.restore_test_files("g") is True
    line, = [row for row in capsys.readouterr().err.splitlines() if row.startswith("RESET: ")]
    first, later = sorted(Path(turn["context"]).glob("0000.after-run*"), key=lambda path: len(path.name))
    assert settings.read_bytes() == b"model: a\n" and first.read_bytes() == b"model: from the game\n"
    assert line.index("is kept at " + str(first)) < line.index("also kept: " + str(later))


def test_a_reset_of_a_file_the_run_removed_names_no_version_of_it(L, tmp_path, monkeypatch, capsys):
    vrh = _vrh()
    settings = tmp_path / "Agents.yaml"
    settings.write_bytes(b"model: a\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.wait_for_turn("g", "background", "r", None, 1, sleep=lambda s: None, game_files=[str(settings)])
    vrh.seal_test_files("g")
    settings.unlink()
    capsys.readouterr()
    assert vrh.restore_test_files("g") is True and settings.read_bytes() == b"model: a\n"
    line, = [row for row in capsys.readouterr().err.splitlines() if row.startswith("RESET: ")]
    assert line == "RESET: {} was gone after the run and was put back".format(settings)


# --- the user's own list of files that go back after every run (.claude/headless-game-files.txt) ----------------------

@pytest.fixture
def standing(tmp_path, monkeypatch):
    """A file on the user's list, which no run names."""
    settings = tmp_path / "SomeMod.ini"
    settings.write_bytes(b"a=1\n")
    monkeypatch.setattr(sc, "STANDING_FILES", tmp_path / "headless-game-files.txt")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    sc.STANDING_FILES.write_text("# mine\n{}\n".format(settings), encoding="utf-8")
    return settings


def test_no_test_reads_the_users_own_list():
    assert REPO not in sc.STANDING_FILES.parents


def test_a_listed_file_is_put_back_after_a_queued_run_that_did_not_name_it(L, standing):
    vrh = _vrh()
    turn = vrh.wait_for_turn("g", "background", "r", None, 1, sleep=lambda s: None)
    vrh.seal_test_files("g")
    standing.write_bytes(b"a=2\n")
    assert vrh.restore_test_files("g") is True
    assert standing.read_bytes() == b"a=1\n"
    assert (Path(turn["context"]) / "0000.after-run").read_bytes() == b"a=2\n"


def test_hold_names_the_restore_when_only_the_users_list_has_files(L, standing, capsys):
    vrh = _vrh()
    assert vrh.main(["run", "--owner", "a", "--queue", "--hold", "--desktop", "background"]) == 10
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["if_declined"].startswith("python tools/shared_claims.py restore --owner a")


@pytest.mark.parametrize("line", ["SomeMod.ini", "{folder}", "{folder}/Saves/Save1.ess", "{folder}/SkyrimNet.db"],
                         ids=["relative", "folder", "save", "database"])
def test_a_line_that_cannot_be_protected_stops_the_run_before_it_queues(L, standing, tmp_path, capsys, line):
    sc.STANDING_FILES.write_text("# mine\n" + line.format(folder=tmp_path), encoding="utf-8")
    assert _vrh().main(["run", "--owner", "a", "--queue", "--desktop", "background"]) == 2
    assert "line 2 of " in capsys.readouterr().err and sc.queue_status() == []


def test_cli_game_file_needs_a_path(L, capsys):
    vrh = _vrh()
    assert vrh.main(["run", "--queue", "--owner", "a", "--game-file", "--desktop", "background"]) == 2
    assert "--game-file needs a path" in capsys.readouterr().err


# --- 4.5.0 review fixes (A-H1, A-M4, B8) -----------------------------------------------------------------------------

def test_a_running_test_reads_as_live_not_restore_unfinished(L, tmp_path):
    """A-H1: while the holder runs, its turn is live (restore pending by design), never an invitation to restore."""
    _staged_run(L, tmp_path)
    row = sc.verdict(sc.Ledger(L), sc.SLOTS[0], alive=live, games=none)
    assert row["verdict"] == "live" and "restores its test files when it finishes" in row["why"]
    assert "restore --owner" not in row["why"]


def test_another_process_cannot_restore_a_running_test(L, tmp_path):
    config, _ = _staged_run(L, tmp_path)
    with pytest.raises(sc.Refused, match="still running \\(process"):
        sc.restore("t", games=none, alive=live, caller=ME + 1)
    assert config.read_bytes() == b"enabled: false\ncooldown: 60\nhistory: 35\n"     # nothing was put back
    assert sc.restore("t", games=none, alive=live, caller=ME)["restored"] == [str(config)]   # the holder itself may


def test_a_dead_holders_test_can_be_restored_by_another_session(L, tmp_path):
    config, _ = _staged_run(L, tmp_path)
    gone = lambda pid, start: False
    assert sc.restore("t", games=none, alive=gone, caller=ME + 1)["restored"] == [str(config)]


def test_a_restored_run_cannot_be_sealed_again(L, tmp_path):
    _staged_run(L, tmp_path)
    sc.restore("t", games=none)
    with pytest.raises(sc.Refused, match="already restored"):
        sc.seal("t")


@pytest.mark.parametrize("name", ["Saves/quicksave.ess", "elsewhere/quicksave.ess", "Saves/quicksave.skse", "profile/save/save_001.xml.gz",
                                  "My Games/Skyrim VR/SAVES/notes.txt"])
def test_a_save_is_never_a_test_or_game_file(L, tmp_path, name):
    """B8: a listed save would be put back after the run; refused at enqueue, as test file and as game file."""
    save = tmp_path / name
    with pytest.raises(sc.Refused, match="a save is never"):
        sc.enqueue("t", "test", ME, "background", alive=live, files=[str(save)])
    with pytest.raises(sc.Refused, match="a save is never"):
        sc.enqueue("t", "test", ME, "background", alive=live, files=[], game_files=[str(save)])


def test_status_and_restore_read_the_pinned_queue_ledger(L, tmp_path, monkeypatch):
    """A-M4: on a pinned machine the queue's turns live in the pinned ledger; status/seal/restore read it by default."""
    real = tmp_path / "real-ledger.json"
    _pin(real)
    real.write_text(json.dumps({"updated": None, sc.SLOTS[0]: "q", sc.SLOTS[1]: None,
                                "claim_details": {sc.key(sc.SLOTS[0]): {"owner": "q", "pid": ME, "pid_start": "x",
                                                                        "last_activity": "2026-12-09T00:00:00Z"}}}))
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "elsewhere.json"))
    rows = sc.status(alive=live, games=none)
    assert rows[0]["owner"] == "q"


def test_a_name_only_claim_cannot_take_a_turn_that_backs_up_files(L, tmp_path):
    """A-L1: the turn's backup is recorded in the claim details; a name-only claim has none, so it is refused."""
    config = tmp_path / "c.yaml"
    config.write_bytes(b"a: 1\n")
    L.write_text(json.dumps({"updated": None, sc.SLOTS[0]: "t", sc.SLOTS[1]: None}))
    sc.enqueue("t", "test", ME, "background", alive=live, files=[str(config)])
    with pytest.raises(sc.Refused, match="by name only"):
        sc.take_turn("t", alive=live, games=none)


def test_the_reconfirmed_run_after_hold_takes_over_the_turn(L, tmp_path):
    """Re-review N2: after `--hold` the waiting process exits; the reconfirmed run rebinds the turn to itself, so the
    turn reads as live (not restore-unfinished) and another session cannot restore its files mid-test."""
    config = tmp_path / "c.yaml"
    config.write_bytes(b"a: 1\n")
    waiter = ME + 100000
    sc.enqueue("t", "test", ME, "background", alive=live, files=[str(config)])
    sc.take_turn("t", alive=live, games=none)
    led = sc.Ledger(L)
    for slot in sc.SLOTS:                                   # the turn was taken by the --hold process, now gone
        led.details(slot).update(pid=waiter, pid_start="gone")
    led.save(sc.now_utc())
    gone = lambda pid, start: pid == ME                     # only this (the reconfirmed run's) process runs
    assert sc.verdict(sc.Ledger(L), sc.SLOTS[0], alive=gone, games=none)["verdict"] == "restore-unfinished"
    assert sorted(sc.rebind_turn("t", ME, alive=gone)) == sorted(sc.SLOTS)
    assert sc.verdict(sc.Ledger(L), sc.SLOTS[0], alive=gone, games=none)["verdict"] == "live"
    with pytest.raises(sc.Refused, match="still running"):
        sc.restore("t", games=none, alive=gone, caller=ME + 1)
    assert sc.rebind_turn("t", ME, alive=gone) == []                         # already bound: a no-op


def test_a_turn_held_by_a_running_process_is_not_taken_over(L, tmp_path):
    config = tmp_path / "c.yaml"
    config.write_bytes(b"a: 1\n")
    sc.enqueue("t", "test", ME, "background", alive=live, files=[str(config)])
    sc.take_turn("t", alive=live, games=none)
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        led.details(slot).update(pid=ME + 100000, pid_start="x")
    led.save(sc.now_utc())
    with pytest.raises(sc.Refused, match="held by the running process"):
        sc.rebind_turn("t", ME, alive=live)


# --- a parent process owns the turn and runs the launcher as its child (issue #95) -------------------------------

def _parent_turn(L, tmp_path, pid=None, start=None, files=True):
    """This test process takes a queued turn for owner "t" with one declared file, changes it and seals. With `pid`,
    the turn is then recorded as held by that process instead. `files=False`: a turn that lists no files, as most
    VR runs take, so nothing but the slots themselves stands between a wrong cleanup and a freed turn."""
    config = tmp_path / "c.yaml"
    config.write_bytes(b"a: 1\n")
    sc.enqueue("t", "test", ME, "background", files=[str(config)] if files else [])
    sc.take_turn("t", games=none)
    if files:
        config.write_bytes(b"a: TEST\n")
        sc.seal("t")
    if pid is not None:
        led = sc.Ledger(L)
        for slot in sc.SLOTS:
            led.details(slot).update(pid=pid, pid_start=start)
        led.save(sc.now_utc())
    return config


def _sleeper():
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    return proc


def _held_by(L):
    led = sc.Ledger(L)
    return {slot: (led.value.get(slot), (led.details(slot) or {}).get("pid")) for slot in sc.SLOTS}


CHILD = r"""
import contextlib, importlib.util, io, json, sys
sys.path.insert(0, sys.argv[1])
spec = importlib.util.spec_from_file_location("vrh_child", sys.argv[1] + "/vr-headless.py")
vrh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vrh)
import shared_claims
shared_claims.running_games = lambda: []      # no game runs in this test: a refusal below is about the turn's holder
vrh.PARENT_TURN = "--parent-turn" in sys.argv
out, err = io.StringIO(), io.StringIO()
result = {}
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    try:
        result["claimed"] = vrh.claim_live_test("t")
    except vrh.Refused as error:
        result["refused"] = str(error)
    result["finished"] = vrh.finish_turn("t")
result.update(out=out.getvalue(), err=err.getvalue())
print(json.dumps(result))
"""


def _launcher_child(*flags):
    import subprocess
    done = subprocess.run([sys.executable, "-B", "-c", CHILD, str(TOOLS)] + list(flags), capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_live_ancestor_that_holds_the_turn_is_named_as_its_parent(L, tmp_path):
    import subprocess
    _parent_turn(L, tmp_path)
    code = "import sys; sys.path.insert(0, sys.argv[1]); import shared_claims as sc; print(sc.turn_parent('t'))"
    done = subprocess.run([sys.executable, "-B", "-c", code, str(TOOLS)], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == str(ME), done


def test_a_process_is_not_its_own_turns_parent(L, tmp_path):
    _parent_turn(L, tmp_path)
    assert sc.turn_parent("t") is None


def test_a_live_holder_that_is_not_an_ancestor_is_not_a_parent(L, tmp_path):
    other = _sleeper()
    try:
        _parent_turn(L, tmp_path, pid=other.pid, start=sc.process_start(other.pid))
        assert sc.turn_parent("t") is None
    finally:
        other.kill()
        other.wait()


def test_a_holder_that_has_exited_is_not_a_parent(L, tmp_path):
    _parent_turn(L, tmp_path, pid=ME + 100000, start="gone")
    dead = lambda pid, start: False
    assert sc.turn_parent("t", alive=dead, ancestors=lambda pid: [ME + 100000]) is None


def test_an_owner_with_no_turn_has_no_parent(L):
    assert sc.turn_parent("nobody") is None


def test_a_reused_pid_in_the_parent_chain_is_not_an_ancestor():
    """Windows keeps a process's parent pid after that parent exits, and the number can be given to a new process:
    a 'parent' that started after its child never started it."""
    starts = {10: 300.0, 20: 200.0, 30: 250.0, 40: 100.0}
    parents = {10: 20, 20: 30, 30: 40}                  # 30 started after 20: the pid was reused
    assert sc.ancestor_pids(10, parents=parents, started=starts.get) == [20]
    starts[30] = 150.0
    assert sc.ancestor_pids(10, parents=parents, started=starts.get) == [20, 30, 40]


def test_a_parent_chain_that_loops_or_cannot_be_read_ends(L):
    assert sc.ancestor_pids(10, parents={10: 20, 20: 10}, started={10: 2.0, 20: 1.0}.get) == [20]
    assert sc.ancestor_pids(10, parents={}, started=lambda pid: 1.0) == []
    assert sc.ancestor_pids(10, parents={10: 20}, started=lambda pid: None) == []


def test_this_process_has_a_real_parent_chain():
    chain = sc.ancestor_pids()
    assert chain and chain[0] == os.getppid() and ME not in chain


def test_the_launcher_under_a_parents_turn_leaves_the_files_and_the_slots_to_the_parent(L, tmp_path):
    """Issue #95: the parent restores its declared files and releases its slots after the child has exited. The child
    must not report a cleanup failure for work that is not its own."""
    config = _parent_turn(L, tmp_path)
    child = _launcher_child("--parent-turn")
    assert "refused" not in child, child                 # it runs under the parent's turn; nothing is taken over
    assert child["claimed"] is None
    assert child["finished"] is True
    assert "WARNING" not in child["err"], child["err"]
    assert str(ME) in child["out"] and "left to" in child["out"]
    assert _held_by(L) == {slot: ("t", ME) for slot in sc.SLOTS}             # still the parent's turn
    assert all("child_run" not in sc.Ledger(L).details(slot) for slot in sc.SLOTS)     # the run has left the turn
    assert config.read_bytes() == b"a: TEST\n"                                # not restored by the child
    sc.restore("t", games=none)                                               # the parent finishes its own turn
    assert config.read_bytes() == b"a: 1\n"
    for slot in sc.SLOTS:
        sc.release(slot, "t")
    assert _held_by(L) == {slot: (None, None) for slot in sc.SLOTS}


def test_the_launcher_does_not_run_under_a_turn_held_by_an_unrelated_running_process(L, tmp_path):
    """Unchanged: a second run for a turn another live process holds is refused, and nothing is released early."""
    other = _sleeper()
    try:
        config = _parent_turn(L, tmp_path, pid=other.pid, start=sc.process_start(other.pid))
        child = _launcher_child()
        assert "held by the running process" in child["refused"] and "--parent-turn" not in child["refused"]
        assert child["finished"] is False
        assert "still running (process {})".format(other.pid) in child["err"]
        assert _held_by(L) == {slot: ("t", other.pid) for slot in sc.SLOTS}
        assert config.read_bytes() == b"a: TEST\n"
    finally:
        other.kill()
        other.wait()


def test_without_being_asked_the_launcher_does_not_run_under_its_parents_turn(L, tmp_path):
    """The hand-over is the parent's to ask for (`--parent-turn`): a turn recorded under a long-lived host process
    must not let every later run from that host through, with nobody left to restore."""
    config = _parent_turn(L, tmp_path)
    child = _launcher_child()
    assert "held by the running process {}".format(ME) in child["refused"]
    assert "--parent-turn" in child["refused"]                                # the refusal names the way to ask
    assert child["finished"] is False and "still running (process {})".format(ME) in child["err"]
    assert config.read_bytes() == b"a: TEST\n" and _held_by(L) == {slot: ("t", ME) for slot in sc.SLOTS}


def test_parent_turn_is_refused_when_no_parent_of_the_run_holds_the_turn(L, tmp_path):
    other = _sleeper()
    try:
        _parent_turn(L, tmp_path, pid=other.pid, start=sc.process_start(other.pid))
        child = _launcher_child("--parent-turn")
        assert "no running process that started this run holds" in child["refused"]
        assert _held_by(L) == {slot: ("t", other.pid) for slot in sc.SLOTS}
    finally:
        other.kill()
        other.wait()


def test_a_parents_turn_carries_one_run_at_a_time(L, tmp_path):
    """Two children of one parent must not both prepare and launch: the first run is recorded on the turn."""
    first = _sleeper()
    try:
        config = _parent_turn(L, tmp_path)
        assert sorted(sc.join_parent_turn("t", first.pid, ME)) == sorted(sc.SLOTS)
        child = _launcher_child("--parent-turn")
        assert "already has a run in progress (process {})".format(first.pid) in child["refused"]
        assert "t's turn stays held" in child["refused"]
        # A run that never joined the turn has no part in its cleanup: nothing restored or freed, and no warning
        # about a restore that was never this run's to make.
        assert child["finished"] is True and "WARNING" not in child["err"], child
        assert config.read_bytes() == b"a: TEST\n" and _held_by(L) == {slot: ("t", ME) for slot in sc.SLOTS}
        assert all(sc.Ledger(L).details(slot)["child_run"]["pid"] == first.pid for slot in sc.SLOTS)
    finally:
        first.kill()
        first.wait()
    assert "refused" not in _launcher_child("--parent-turn")                  # the first run ended: the next may join
    assert config.read_bytes() == b"a: TEST\n" and _held_by(L) == {slot: ("t", ME) for slot in sc.SLOTS}


def test_the_next_session_in_the_queue_gets_its_turn_only_once_the_parent_has_released(L, tmp_path):
    """Issue #95, seen in a real run on 2026-12-27: the turn listed no files, the child freed the slots as the game closed,
    and a waiting session took them while the parent still had its staged plugin installed."""
    _parent_turn(L, tmp_path, files=False)
    sc.enqueue("next", "another test", ME, "background", files=[])
    child = _launcher_child("--parent-turn")
    assert "refused" not in child and child["finished"] is True, child
    assert not sc.take_turn("next", games=none).get("turn"), "the parent has not finished cleaning up"
    for slot in sc.SLOTS:
        sc.release(slot, "t")
    assert sc.take_turn("next", games=none).get("turn")


def test_a_run_after_hold_puts_the_staged_files_back_before_it_frees_the_slots(L, tmp_path):
    """`--queue --hold`, then the runner stages, then `run`: no live process holds that turn, so the run itself must
    restore what was listed. The next session in the queue may never start among the staged files (issue #95)."""
    config = _parent_turn(L, tmp_path, pid=ME + 100000, start="gone")      # the --hold process has exited
    sc.enqueue("next", "another test", ME, "background", files=[])
    assert not sc.take_turn("next", games=none).get("turn")
    child = _launcher_child()
    assert child.get("finished") is True, child
    assert config.read_bytes() == b"a: 1\n"
    assert sc.take_turn("next", games=none).get("turn")


def test_a_refused_run_never_releases_the_turn_of_the_running_process_that_holds_it(L, tmp_path):
    """A turn with no listed files has nothing to restore, so only the release itself protects it: the cleanup of a
    run that was refused must leave the holder's slots alone (4.6.0 released them)."""
    _parent_turn(L, tmp_path, files=False)
    child = _launcher_child()                                                 # the parent did not ask
    assert "held by the running process {}".format(ME) in child["refused"]
    assert _held_by(L) == {slot: ("t", ME) for slot in sc.SLOTS}


def test_a_refused_parent_turn_run_never_releases_an_unrelated_holders_turn(L, tmp_path):
    other = _sleeper()
    try:
        _parent_turn(L, tmp_path, pid=other.pid, start=sc.process_start(other.pid), files=False)
        child = _launcher_child("--parent-turn")
        assert "no running process that started this run holds" in child["refused"]
        assert _held_by(L) == {slot: ("t", other.pid) for slot in sc.SLOTS}
    finally:
        other.kill()
        other.wait()


def test_a_second_run_never_releases_the_turn_of_a_run_whose_parent_has_died(L, tmp_path):
    """The parent is gone and its child run is still going: a second run must neither join, nor take the turn over,
    nor free it."""
    first = _sleeper()
    try:
        _parent_turn(L, tmp_path, files=False)
        sc.join_parent_turn("t", first.pid, ME)
        led = sc.Ledger(L)
        for slot in sc.SLOTS:                               # the parent has exited
            led.details(slot).update(pid=ME + 100000, pid_start="gone")
        led.save(sc.now_utc())
        for flags, why in ((("--parent-turn",), "no running process that started this run holds"),
                           ((), "a run under it is in progress (process {})".format(first.pid))):
            child = _launcher_child(*flags)
            assert why in child.get("refused", ""), (flags, child)
            assert _held_by(L) == {slot: ("t", ME + 100000) for slot in sc.SLOTS}, flags
            assert all(sc.Ledger(L).details(slot)["child_run"]["pid"] == first.pid for slot in sc.SLOTS), flags
    finally:
        first.kill()
        first.wait()


def test_a_turn_is_not_taken_over_while_a_run_under_it_is_alive(L, tmp_path):
    _parent_turn(L, tmp_path, pid=4242, start="s", files=False)
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        led.details(slot)["child_run"] = {"pid": 5555, "pid_start": "s"}
    led.save(sc.now_utc())
    with pytest.raises(sc.Refused, match="a run under it is in progress .process 5555."):
        sc.rebind_turn("t", ME, alive=lambda pid, start: pid in (5555, ME))    # the parent 4242 has exited
    assert sorted(sc.rebind_turn("t", ME, alive=lambda pid, start: pid == ME)) == sorted(sc.SLOTS)   # that run too


def test_a_turn_whose_parent_died_reads_as_live_while_its_run_is_alive(L, tmp_path):
    """Never "restore-unfinished" for a running test: that wording invites another session to restore it."""
    _parent_turn(L, tmp_path, pid=4242, start="s")
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        led.details(slot)["child_run"] = {"pid": 5555, "pid_start": "s"}
    led.save(sc.now_utc())
    running = lambda pid, start: pid == 5555
    row = sc.verdict(sc.Ledger(L), sc.SLOTS[0], alive=running, games=none)
    assert row["verdict"] == "live" and "5555" in row["why"]
    assert sc.verdict(sc.Ledger(L), sc.SLOTS[0], alive=lambda pid, start: False, games=none)["verdict"] == \
        "restore-unfinished"


def test_a_reclaim_by_the_parent_keeps_the_run_recorded_on_its_turn(L, tmp_path):
    _parent_turn(L, tmp_path, files=False)
    sc.join_parent_turn("t", ME, ME)                      # any live pid stands in for the child run
    sc.claim(sc.SLOTS[0], "t", "again", pid=ME)
    assert sc.Ledger(L).details(sc.SLOTS[0])["child_run"]["pid"] == ME


def test_a_run_record_that_is_not_a_record_is_read_as_none(L, tmp_path):
    _parent_turn(L, tmp_path)
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        led.details(slot)["child_run"] = "edited by hand"
    led.save(sc.now_utc())
    sc.restore("t", games=none)                           # the holder itself: nothing else is alive under the turn
    assert sorted(sc.join_parent_turn("t", ME, ME)) == sorted(sc.SLOTS)


def test_a_run_record_whose_pid_is_not_a_number_is_read_as_none(L, tmp_path):
    _parent_turn(L, tmp_path)
    for pid in ("edited by hand", True, None, 1.5):
        led = sc.Ledger(L)
        for slot in sc.SLOTS:
            led.details(slot)["child_run"] = {"pid": pid, "pid_start": "s"}
        led.save(sc.now_utc())
        assert sc.verdict(sc.Ledger(L), sc.SLOTS[0], games=none)["verdict"] == "live", pid     # this process holds it
    sc.restore("t", games=none)
    assert sorted(sc.join_parent_turn("t", ME, ME)) == sorted(sc.SLOTS)


def test_a_run_whose_parent_is_gone_leaves_the_turn_only_after_it_has_restored(L, tmp_path, monkeypatch):
    """Between leaving and restoring nothing would protect the turn's files from another session's restore."""
    vrh = _vrh()
    order = []
    monkeypatch.setattr(vrh, "PARENT_TURN", True)
    monkeypatch.setattr(vrh, "JOINED_PARENT", (4242, "s"))
    monkeypatch.setattr(vrh, "parent_still_holds", lambda owner: None)
    monkeypatch.setattr(vrh, "restore_test_files", lambda owner: order.append("restore") or True)
    monkeypatch.setattr(vrh, "release_queued_claims", lambda owner: order.append("release"))
    monkeypatch.setattr(vrh, "leave_parent_turn", lambda owner: order.append("leave"))
    assert vrh.finish_turn("t") is True
    assert order == ["restore", "release", "leave"]


def test_a_parent_whose_life_cannot_be_read_is_not_taken_for_gone(L, monkeypatch):
    vrh = _vrh()
    monkeypatch.setattr(vrh, "JOINED_PARENT", (4242, "s"))
    monkeypatch.setattr(sc, "process_alive", lambda pid, start: (_ for _ in ()).throw(sc.Unknown("cannot tell")))
    assert vrh.parent_still_holds("t") == 4242
    monkeypatch.setattr(sc, "process_alive", lambda pid, start: False)
    assert vrh.parent_still_holds("t") is None
    monkeypatch.setattr(vrh, "JOINED_PARENT", (4242, None))
    assert vrh.parent_still_holds("t") == 4242                               # no start to compare: cannot be read
    monkeypatch.setattr(vrh, "JOINED_PARENT", None)
    assert vrh.parent_still_holds("t") is None                               # a run that never joined a parent's turn


def test_a_run_does_not_join_the_turn_of_a_parent_that_has_exited(L, tmp_path, monkeypatch):
    """The parent's start is read before the run is recorded on its turn: a run recorded under a parent it then
    cannot recognise would treat that parent as gone and clean up a turn that is not its own."""
    vrh = _vrh()
    _parent_turn(L, tmp_path, pid=4242, start="s", files=False)
    read = sc.process_start
    monkeypatch.setattr(vrh, "PARENT_TURN", True)
    monkeypatch.setattr(vrh, "parent_owned_turn", lambda owner, ledger=None: 4242)
    monkeypatch.setattr(sc, "process_start", lambda pid: None if pid == 4242 else read(pid))
    with pytest.raises(vrh.Refused, match="--parent-turn: process 4242, which held t's turn, has exited. This run "
                                          "changed nothing and t's turn stays held.*restore --owner t"):
        vrh.claim_live_test("t")
    assert vrh.JOINED_PARENT is None
    assert all("child_run" not in sc.Ledger(L).details(slot) for slot in sc.SLOTS)


def test_a_holder_whose_life_cannot_be_read_keeps_its_turn_and_the_note_says_what_to_do(L, tmp_path, monkeypatch,
                                                                                         capsys):
    """"Holds the turn" would be a guess; the note names the check that failed and the release that is left."""
    vrh = _vrh()
    _parent_turn(L, tmp_path, pid=4242, start="s", files=False)
    monkeypatch.setattr(sc, "process_alive", lambda pid, start: (_ for _ in ()).throw(sc.Unknown("cannot tell")))
    vrh.release_queued_claims("t")
    err = capsys.readouterr().err
    assert _held_by(L) == {slot: ("t", 4242) for slot in sc.SLOTS}
    for slot in sc.SLOTS:
        assert ("{} stays held: process 4242 could not be checked; release it by hand once that process is gone: "
                "python tools/shared_claims.py release {} --owner t".format(slot, slot)) in err
    assert "holds t's turn" not in err


def test_a_live_holder_is_named_before_a_run_under_it_that_could_not_be_checked(L, tmp_path, monkeypatch, capsys):
    """The note for an unchecked process invites a release by hand; with the holder confirmed alive that is wrong."""
    vrh = _vrh()
    _parent_turn(L, tmp_path, pid=4242, start="s", files=False)
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        led.details(slot)["child_run"] = {"pid": 5555, "pid_start": "s"}
    led.save(sc.now_utc())

    def alive(pid, start):
        if pid == 5555:
            raise sc.Unknown("cannot tell")
        return True

    monkeypatch.setattr(sc, "process_alive", alive)
    vrh.release_queued_claims("t")
    err = capsys.readouterr().err
    assert "process 4242 holds t's turn" in err and "could not be checked" not in err


def test_a_holder_whose_pid_is_not_a_number_keeps_its_turn(L, tmp_path, monkeypatch, capsys):
    vrh = _vrh()
    _parent_turn(L, tmp_path, pid="edited by hand", start="s", files=False)
    monkeypatch.setattr(sc, "process_alive", lambda pid, start: False)
    vrh.release_queued_claims("t")
    assert _held_by(L) == {slot: ("t", "edited by hand") for slot in sc.SLOTS}
    assert "could not be checked" in capsys.readouterr().err


def test_a_parent_turn_run_whose_owner_holds_no_turn_is_not_told_a_turn_stays_held(L, monkeypatch):
    vrh = _vrh()
    L.write_text(json.dumps({"updated": None, **{slot: None for slot in sc.SLOTS}}))
    monkeypatch.setattr(vrh, "PARENT_TURN", True)
    with pytest.raises(vrh.Refused, match="no running process that started this run holds t's queued turn") as no:
        vrh.claim_live_test("t")
    assert "stays held" not in str(no.value)


def test_a_parent_turn_run_stopped_by_a_check_that_could_not_run_is_told_the_turn_stays_held(L, tmp_path,
                                                                                            monkeypatch):
    vrh = _vrh()
    _parent_turn(L, tmp_path, pid=4242, start="s", files=False)
    read = sc.process_start
    monkeypatch.setattr(vrh, "PARENT_TURN", True)
    monkeypatch.setattr(vrh, "parent_owned_turn", lambda owner, ledger=None: 4242)
    monkeypatch.setattr(sc, "process_start",
                        lambda pid: (_ for _ in ()).throw(sc.Unknown("cannot tell")) if pid == 4242 else read(pid))
    with pytest.raises(vrh.Refused, match="not launching. This run changed nothing and t's turn stays held"):
        vrh.claim_live_test("t")


def test_a_live_holder_keeps_its_turn_and_the_note_names_it(L, tmp_path, monkeypatch, capsys):
    vrh = _vrh()
    _parent_turn(L, tmp_path, pid=4242, start="s", files=False)
    monkeypatch.setattr(sc, "process_alive", lambda pid, start: True)
    vrh.release_queued_claims("t")
    err = capsys.readouterr().err
    assert _held_by(L) == {slot: ("t", 4242) for slot in sc.SLOTS}
    assert "stays held: process 4242 holds t's turn or runs under it" in err and "could not be checked" not in err


def test_an_unfinished_restoration_is_also_said_in_a_line_a_parent_can_read(L, monkeypatch, capsys):
    """The exit code cannot say it: 2 is also an ordinary refusal, after which a parent restores and releases."""
    vrh = _vrh()
    monkeypatch.setattr(vrh, "state_dir", lambda: Path("C:/nowhere"))
    monkeypatch.setattr(sc, "mark_restore_pending", lambda *a, **k: [])
    vrh.keep_claims_for_restore("t")
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["restoration_unfinished"]["owner"] == "t" and "do not release" in line["restoration_unfinished"]["next"]


@pytest.mark.parametrize("listed", [True, False], ids=["files-listed", "nothing-listed"])
def test_the_steps_after_an_unfinished_clean_up_end_the_turn(L, standing, tmp_path, monkeypatch, capsys, listed):
    """`off` undoes the launcher's own changes only, and a slot is not released before the turn's files are back. For a turn
    without files `restore` refuses, so it is not named there."""
    vrh, state = _vrh(), tmp_path / "state" / "state.json"
    state.parent.mkdir()
    state.write_text("{}")
    monkeypatch.setattr(vrh, "state_dir", lambda: state.parent)
    if not listed:
        sc.STANDING_FILES.unlink()
    vrh.wait_for_turn("me", "background", "r", None, 1, sleep=lambda s: None)
    vrh.seal_test_files("me")
    standing.write_bytes(b"a=2\n")
    capsys.readouterr()
    vrh.keep_claims_for_restore("me")
    said = capsys.readouterr()
    step = "`python tools/shared_claims.py restore --owner me`"
    following = json.loads(said.out.strip().splitlines()[-1])["restoration_unfinished"]["next"]
    if listed:
        assert said.err.index("vr-headless.py off") < said.err.index(step) < said.err.index("release SLOT --owner me")
        assert following.index("`off`") < following.index(step) < following.index("do not release")
    else:
        assert "restore --owner" not in said.err + following
    state.unlink()                                          # what `off` ends with
    if listed:
        sc.restore("me")
    for slot in sc.SLOTS:
        sc.release(slot, "me")
    assert standing.read_bytes() == (b"a=1\n" if listed else b"a=2\n")


def test_a_turn_that_cannot_be_read_counts_as_one_with_files(L):
    """Naming the restore once too often costs a refusal; leaving it out would keep the game's version of the files."""
    vrh = _vrh()
    assert vrh.turn_lists_files("me") is False
    L.write_text("{not json", encoding="utf-8")
    assert vrh.turn_lists_files("me") is True


def test_joining_and_leaving_a_parents_turn(L, tmp_path):
    _parent_turn(L, tmp_path, pid=4242, start="s")
    alive = lambda pid, start: pid in (4242, ME)
    with pytest.raises(sc.Refused, match="not held by process 9999"):
        sc.join_parent_turn("t", ME, 9999, alive=alive)
    assert sorted(sc.join_parent_turn("t", ME, 4242, alive=alive)) == sorted(sc.SLOTS)
    assert all(sc.Ledger(L).details(slot)["child_run"]["pid"] == ME for slot in sc.SLOTS)
    assert sorted(sc.join_parent_turn("t", ME, 4242, alive=alive)) == sorted(sc.SLOTS)      # the same run again
    assert sc.leave_parent_turn("t", ME + 1) == []                             # another process's record stays
    assert sorted(sc.leave_parent_turn("t", ME)) == sorted(sc.SLOTS)
    assert all("child_run" not in sc.Ledger(L).details(slot) for slot in sc.SLOTS)
    assert sc.leave_parent_turn("t", ME) == []


def test_a_run_that_ended_without_leaving_does_not_block_the_next(L, tmp_path):
    _parent_turn(L, tmp_path, pid=4242, start="s")
    led = sc.Ledger(L)
    for slot in sc.SLOTS:
        led.details(slot)["child_run"] = {"pid": 5555, "pid_start": "gone"}
    led.save(sc.now_utc())
    assert sorted(sc.join_parent_turn("t", ME, 4242, alive=lambda pid, start: pid in (4242, ME))) == sorted(sc.SLOTS)


def test_nobody_restores_a_turn_while_its_child_run_is_alive(L, tmp_path):
    """The parent may have died: the run on its turn still counts as the turn's test."""
    run = _sleeper()
    try:
        config = _parent_turn(L, tmp_path)
        sc.join_parent_turn("t", run.pid, ME)
        with pytest.raises(sc.Refused, match="still running .process {}.".format(run.pid)):
            sc.restore("t", games=none)                                       # even the parent that holds the turn
        with pytest.raises(sc.Refused, match="still running"):
            sc.restore("t", games=none, caller=ME + 1, alive=lambda pid, start: pid == run.pid)   # parent gone
        sc.restore("t", games=none, caller=run.pid, alive=lambda pid, start: pid == run.pid)      # the run itself
        assert config.read_bytes() == b"a: 1\n"
    finally:
        run.kill()
        run.wait()


def test_only_a_queued_turn_has_a_parent(L):
    child, started_by_me = ME + 1, lambda pid: [ME]        # a process this one started asks
    sc.claim(sc.SLOTS[0], "t", "by hand", pid=ME)
    assert sc.turn_parent("t", pid=child, ancestors=started_by_me) is None
    sc.release(sc.SLOTS[0], "t")
    sc.enqueue("t", "test", ME, "background", files=[])
    sc.take_turn("t", games=none)
    assert sc.turn_parent("t", pid=child, ancestors=started_by_me) == ME


def test_a_parent_that_started_in_the_same_clock_tick_is_still_a_parent():
    """Creation times are coarse (10 to 16 ms): a launcher shim and the interpreter it starts can share one."""
    assert sc.ancestor_pids(10, parents={10: 20}, started={10: 1.0, 20: 1.0}.get) == [20]


def test_a_launcher_that_owns_its_turn_still_restores_releases_and_reports_a_failed_restore(L, tmp_path, monkeypatch):
    vrh = _vrh()
    config = tmp_path / "c.yaml"
    config.write_bytes(b"a: 1\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.wait_for_turn("h", "background", "r", None, 1, sleep=lambda s: None, files=[str(config)])
    config.write_bytes(b"a: TEST\n")
    vrh.seal_test_files("h")
    monkeypatch.setattr(sc, "running_games", lambda: ["skyrimvr.exe"])
    assert vrh.finish_turn("h") is False                                      # a genuine failure is still reported
    assert _held_by(L) == {slot: ("h", ME) for slot in sc.SLOTS}
    monkeypatch.setattr(sc, "running_games", lambda: [])
    assert vrh.finish_turn("h") is True
    assert config.read_bytes() == b"a: 1\n"
    assert _held_by(L) == {slot: (None, None) for slot in sc.SLOTS}


@pytest.mark.parametrize("flags,parent,restored,expected", [
    (["--parent-turn"], 4242, False, 0), (["--parent-turn"], None, False, 3), ([], 4242, False, 3),
    ([], None, False, 3), ([], None, True, 0)],
    ids=["parent-owned", "parent-gone-restore-failed", "not-asked-restore-failed", "own-turn-restore-failed",
         "own-turn-restored"])
def test_the_exit_code_is_the_games_unless_a_restore_that_was_the_launchers_failed(L, monkeypatch, flags, parent,
                                                                                  restored, expected):
    vrh = _vrh()
    left = []
    monkeypatch.setattr(vrh, "cmd_run", lambda desktop, **_: 0)
    if flags:
        monkeypatch.setattr(vrh, "JOINED_PARENT", (4242, "s"))     # the stubbed run was recorded on the parent's turn
    monkeypatch.setattr(vrh, "parent_still_holds", lambda owner: parent)
    monkeypatch.setattr(sc, "leave_parent_turn", lambda owner, pid, **_: left.append(owner) or [])
    monkeypatch.setattr(vrh, "restore_test_files", lambda owner: restored)
    monkeypatch.setattr(vrh, "release_queued_claims", lambda owner: None)
    assert vrh.main(["run", "--owner", "a", "--desktop", "background"] + flags) == expected
    assert left == (["a"] if flags else [])                # a run under a parent's turn always leaves it


def test_parent_turn_does_not_go_with_queue(L, capsys):
    vrh = _vrh()
    waited = []
    vrh.wait_for_turn = lambda *a, **k: waited.append(a)          # the queue must not even be joined
    assert vrh.main(["run", "--owner", "a", "--desktop", "background", "--queue", "--parent-turn"]) == 2
    assert "it does not go with --queue" in capsys.readouterr().err and waited == []


def test_restore_give_up_releases_a_file_that_keeps_failing(L, tmp_path, monkeypatch, capsys):
    """Re-review N3: a persisting OS error keeps the turn held (retry); `restore --give-up` (the user's call) records
    it under kept, so the turn can be released."""
    config, _ = _staged_run(L, tmp_path)
    monkeypatch.setattr(sc, "running_games", lambda: [])
    module = sc._declared_module()
    monkeypatch.setattr(module, "_replace", lambda *a: (_ for _ in ()).throw(PermissionError("denied")))
    assert sc.main(["restore", "--owner", "t"]) == 2                      # retryable: nothing recorded as finished
    assert "DeclaredRetry" in capsys.readouterr().out
    assert sc.main(["restore", "--owner", "t", "--give-up"]) == 0
    assert "given up by the user" in json.loads(capsys.readouterr().out)["kept"][str(config)]
    for slot in sc.SLOTS:
        sc.release(slot, "t")


def test_release_defaults_to_the_pinned_queue_ledger(L, tmp_path, monkeypatch):
    """Re-review N6: release/touch/release-stale/queue read the queue's own (pinned) ledger by default."""
    real = tmp_path / "real-ledger.json"
    _pin(real)
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "elsewhere.json"))
    sc.claim(sc.SLOTS[0], "q", "work", pid=ME)                 # claim and release share one default (round 2)
    assert json.loads(real.read_text()).get(sc.SLOTS[0]) == "q"
    sc.check(sc.SLOTS[0], "q")
    sc.release(sc.SLOTS[0], "q")
    assert json.loads(real.read_text()).get(sc.SLOTS[0]) is None


def test_a_second_turn_over_an_unrestored_one_is_refused(L, tmp_path):
    """4.5.0 review F1: a new turn for the same owner while the previous turn's files are unrestored would back up the
    test's edit as the original and orphan the real backup."""
    config = tmp_path / "test.ini"
    config.write_bytes(b"a=1\n")
    sc.enqueue("t", "test", ME, "first", alive=live, files=[str(config)])
    sc.take_turn("t", alive=live, games=none)
    config.write_bytes(b"a=TEST\n")                                          # the test's edit; restore never ran
    sc.enqueue("t", "test", ME, "second", alive=live, files=[str(config)])
    with pytest.raises(sc.Refused, match="unfinished earlier turn"):
        sc.take_turn("t", alive=live, games=none)
    assert len(list(sc._contexts_dir(L).iterdir())) == 1                    # refused before any second backup
    report = sc.restore("t", games=none)                                     # the first turn's backup still works
    assert config.read_bytes() == b"a=1\n", report


def test_a_turn_with_an_unfinished_off_is_not_retaken(L, tmp_path):
    sc.enqueue("t", "test", ME, "first", alive=live, files=[])
    sc.take_turn("t", alive=live, games=none)
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    sc.mark_restore_pending("t", state)
    sc.enqueue("t", "test", ME, "second", alive=live, files=[])
    with pytest.raises(sc.Refused, match="restoration has not finished"):
        sc.take_turn("t", alive=live, games=none)
    state.unlink()
    assert sc.take_turn("t", alive=live, games=none)["turn"]


def test_a_reclaim_keeps_the_turns_restore_obligation(L, tmp_path):
    """4.5.0 review F2: claiming a slot you already hold must not erase its backed-up files or the queued reason."""
    config = tmp_path / "test.ini"
    config.write_bytes(b"a=1\n")
    sc.enqueue("t", "test", ME, "first", alive=live, files=[str(config)])
    sc.take_turn("t", alive=live, games=none)
    before = sc.Ledger(L).details(sc.SLOTS[0])
    sc.claim(sc.SLOTS[0], "t", "still working")
    after = sc.Ledger(L).details(sc.SLOTS[0])
    assert after["context"] == before["context"] and after["reason"] == before["reason"]
    with pytest.raises(sc.Refused, match="not restored yet"):
        sc.release(sc.SLOTS[0], "t")


def test_a_run_whose_listed_files_were_not_restored_exits_3(L, monkeypatch):
    """4.5.0 review F4: a failed restore of the listed files keeps the turn and is not exit 0."""
    vrh = _vrh()
    monkeypatch.setattr(vrh, "wait_for_turn", lambda *a, **k: {"turn": True})
    monkeypatch.setattr(vrh, "release_queued_claims", lambda owner: None)
    monkeypatch.setattr(vrh, "cmd_run", lambda desktop, **_: 0)
    vrh.RESTORE_UNFINISHED = False
    monkeypatch.setattr(vrh, "restore_test_files", lambda owner: False)
    assert vrh.main(["run", "--owner", "a", "--queue", "--desktop", "background"]) == 3
    monkeypatch.setattr(vrh, "restore_test_files", lambda owner: True)
    assert vrh.main(["run", "--owner", "a", "--queue", "--desktop", "background"]) == 0


def test_restore_test_files_says_whether_it_finished(L, tmp_path, monkeypatch):
    vrh = _vrh()
    config = tmp_path / "c.yaml"
    config.write_bytes(b"a: 1\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.wait_for_turn("h", "background", "r", None, 1, sleep=lambda s: None, files=[str(config)])
    vrh.seal_test_files("h")
    monkeypatch.setattr(sc, "running_games", lambda: ["skyrimvr.exe"])
    assert vrh.restore_test_files("h") is False
    monkeypatch.setattr(sc, "running_games", lambda: [])
    assert vrh.restore_test_files("h") is True
    assert vrh.restore_test_files("nobody") is True


def test_seal_warns_when_a_listed_test_file_is_unchanged_since_the_turn(L, tmp_path, monkeypatch, capsys):
    """4.5.0 review F3: only edits made between the turn and the seal are undone; an untouched listed file says so."""
    vrh = _vrh()
    edited, untouched = tmp_path / "a.ini", tmp_path / "b.ini"
    edited.write_bytes(b"a=1\n")
    untouched.write_bytes(b"b=1\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.wait_for_turn("w", "background", "r", None, 1, sleep=lambda s: None, files=[str(edited), str(untouched)])
    edited.write_bytes(b"a=TEST\n")
    vrh.seal_test_files("w")
    err = capsys.readouterr().err
    assert "unchanged since the turn began" in err and str(untouched.resolve()) in err
    assert str(edited.resolve()) not in err


def test_a_shared_claims_refusal_in_a_queued_run_is_exit_2_not_a_traceback(L, monkeypatch, capsys):
    vrh = _vrh()
    monkeypatch.setattr(vrh, "wait_for_turn", lambda *a, **k: {"turn": True})

    def refuse(desktop, **_):
        raise sc.Refused("sealed twice")
    monkeypatch.setattr(vrh, "cmd_run", refuse)
    monkeypatch.setattr(vrh, "restore_test_files", lambda owner: True)
    monkeypatch.setattr(vrh, "release_queued_claims", lambda owner: None)
    assert vrh.main(["run", "--owner", "a", "--queue", "--desktop", "background"]) == 2
    assert "ERROR: sealed twice" in capsys.readouterr().err


def test_a_missing_backup_folder_is_named_not_reported_as_restorable(L, tmp_path):
    """4.5.0 fix-review nit 3: a deleted backup folder says so instead of pointing at a restore that cannot run."""
    import shutil
    config = tmp_path / "c.ini"
    config.write_bytes(b"a=1\n")
    sc.enqueue("t", "test", ME, "r", alive=live, files=[str(config)])
    turn = sc.take_turn("t", alive=live, games=none)
    shutil.rmtree(turn["context"])
    with pytest.raises(sc.Refused, match="backup folder .* is gone"):
        sc.release(sc.SLOTS[0], "t")


def test_the_unchanged_warning_never_stops_a_launch(L, tmp_path, monkeypatch, capsys):
    """4.5.0 fix-review nit 1: an unreadable manifest after the seal skips the advisory warning only."""
    vrh = _vrh()
    config = tmp_path / "c.ini"
    config.write_bytes(b"a=1\n")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    vrh.wait_for_turn("u", "background", "r", None, 1, sleep=lambda s: None, files=[str(config)])
    real_seal = sc.seal

    def seal_then_lose_the_manifest(*a, **k):
        rows = real_seal(*a, **k)
        monkeypatch.setattr(sc, "_owned_context", lambda *a, **k: (_ for _ in ()).throw(OSError("gone")))
        return rows
    monkeypatch.setattr(sc, "seal", seal_then_lose_the_manifest)
    vrh.seal_test_files("u")
    assert "test_files_sealed" in capsys.readouterr().out


@pytest.mark.parametrize("loss", ["folder", "manifest", "garbled"])
def test_give_up_closes_a_turn_whose_backup_is_lost(L, tmp_path, loss):
    """4.5.0 nit review: with the backup gone, only the user's give-up frees the turn, and the loss is recorded."""
    import shutil
    config = tmp_path / "c.ini"
    config.write_bytes(b"a=1\n")
    sc.enqueue("t", "test", ME, "r", alive=live, files=[str(config)])
    folder = Path(sc.take_turn("t", alive=live, games=none)["context"])
    if loss == "folder":
        shutil.rmtree(folder)
    elif loss == "manifest":
        (folder / "manifest.json").unlink()
    else:
        (folder / "manifest.json").write_bytes(b"{bad")
    with pytest.raises(ValueError):
        sc.restore("t", games=none)                                          # without the user's word: refused
    report = sc.restore("t", games=none, give_up=True)
    assert "backup was lost" in report["kept"][str(folder)]
    assert "backup was lost" in json.loads((folder / "restored.json").read_text())["kept"][str(folder)]
    for slot in sc.SLOTS:
        sc.release(slot, "t")
    assert all(sc.Ledger(L).value.get(s) is None for s in sc.SLOTS)


def test_give_up_never_skips_a_readable_backup(L, tmp_path, monkeypatch):
    config = tmp_path / "c.ini"
    config.write_bytes(b"a=1\n")
    sc.enqueue("t", "test", ME, "r", alive=live, files=[str(config)])
    sc.take_turn("t", alive=live, games=none)
    module = sc._declared_module()
    monkeypatch.setattr(module.DeclaredFiles, "restore",
                        lambda self, give_up=False: (_ for _ in ()).throw(module.DeclaredConflict("refused")))
    with pytest.raises(module.DeclaredConflict, match="refused"):
        sc.restore("t", games=none, give_up=True)
    assert sc.test_files("t")["restored"] is False


# --- declared launch holds: marker files outside the slots that tell sessions not to launch ------------------------

import datetime

NOTE = "set by the study's sealer; clear with its own command"


def _declare_hold(L, tmp_path, note=NOTE, path=None):
    marker = tmp_path / "HOLD"
    Path(str(L) + sc.HOLDS_SUFFIX).write_text(json.dumps([{"path": path or str(marker), "note": note}]),
                                              encoding="utf-8")
    return marker


def _set(marker, minutes_ago=0):
    marker.write_text("why")
    when = time.time() - minutes_ago * 60
    os.utime(str(marker), (when, when))
    return marker


def _queued(owner="t", **more):
    sc.enqueue(owner, "test", ME, "background", files=[], honors_holds=True, **more)


def test_a_hold_nobody_holds_a_slot_for_is_reported_as_orphaned(L, tmp_path):
    """The case that cost a night: both slots free, the queue empty, and a marker file still telling every session
    not to launch."""
    marker = _declare_hold(L, tmp_path)
    assert sc.launch_holds() == []                                           # declared, not set
    _set(marker, minutes_ago=300)
    (row,) = sc.launch_holds()
    assert (row["hold"], row["verdict"], row["note"]) == (str(marker), "orphaned", NOTE)
    assert 299 <= row["age_minutes"] <= 301 and "no session holds a slot" in row["why"]


def test_a_hold_set_under_a_held_slot_is_reported_under_that_claim(L, tmp_path):
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "installer", "writing", pid=ME)
    _set(marker)
    (row,) = sc.launch_holds()
    assert row["verdict"] == "under-claim" and "installer" in row["why"]


def test_whose_hold_it_is_is_not_guessed_from_another_sessions_claim(L, tmp_path):
    """File times and claim times of other sessions prove nothing either way (a reclaim, a copied file, a share's
    clock): while another session works under a slot, the hold is reported under that claim, whatever its age."""
    _set(_declare_hold(L, tmp_path), minutes_ago=300)
    sc.claim(sc.SLOTS[0], "later", "other work", pid=ME)
    (row,) = sc.launch_holds()
    assert row["verdict"] == "under-claim" and "later" in row["why"] and "counts as that session's" in row["why"]


def test_a_holder_that_only_waits_for_the_user_covers_no_hold_and_is_named(L, tmp_path):
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "installer", "writing", pid=ME)
    _set(marker)
    sc.await_user("installer", staged=True)
    (row,) = sc.launch_holds()
    assert row["verdict"] == "orphaned" and "installer holds a slot but only waits for the user" in row["why"]


def test_slot_details_left_by_another_owner_prove_nothing_about_a_hold(L, tmp_path):
    """Another tool rewrote the slot to a new owner and left the old owner's details: its waiting mark is not the
    new owner's."""
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "old", "writing", pid=ME)
    sc.await_user("old", staged=True)
    led = sc.Ledger(L)
    led.value[sc.SLOTS[0]] = "new"
    led.save(sc.now_utc())
    _set(marker)
    (row,) = sc.launch_holds()
    assert row["verdict"] == "under-claim" and "new" in row["why"]


@pytest.mark.parametrize("code,anchor_exists,expected", [(2, True, []), (3, True, []), (3, False, ["unreadable"]),
                                                         (53, True, ["unreadable"]), (67, True, ["unreadable"])],
                         ids=["no-file", "no-folder", "no-drive", "host-does-not-answer", "no-such-share"])
def test_only_a_missing_file_or_folder_means_the_hold_is_not_set(L, tmp_path, monkeypatch, code, anchor_exists,
                                                                 expected):
    """Windows calls a drive letter this logon lacks and a share that does not answer "not found" as well."""
    marker = _declare_hold(L, tmp_path)
    real_stat, real_exists = Path.stat, Path.exists

    def stat(self, *args, **kwargs):
        if self == marker:
            error = FileNotFoundError(2, "not found")
            error.winerror = code
            raise error
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "exists", lambda self: anchor_exists if str(self) == marker.anchor else real_exists(self))
    assert [row["verdict"] for row in sc.launch_holds()] == expected


def test_a_hold_path_with_characters_a_console_cannot_print_is_escaped(L, tmp_path, capsys):
    marker = tmp_path / "HOLD-\u00e9\u4e2d"
    Path(str(L) + sc.HOLDS_SUFFIX).write_text(json.dumps([{"path": str(marker), "note": "caf\u00e9"}]),
                                              encoding="utf-8")
    _set(marker)
    (row,) = sc.launch_holds()
    assert row["hold"].isascii() and row["note"].isascii() and row["why"].isascii()
    assert sc.main(["status"]) == 0 and capsys.readouterr().out.isascii()


def test_a_hold_declaration_that_cannot_be_read_is_reported_not_ignored(L, tmp_path):
    declared = Path(str(L) + sc.HOLDS_SUFFIX)
    declared.write_text("{not json", encoding="utf-8")
    (row,) = sc.launch_holds()
    assert row["verdict"] == "unreadable" and row["hold"] == str(declared) and str(declared) in row["why"]
    declared.write_text(json.dumps([{"note": "no path"}]), encoding="utf-8")
    assert sc.launch_holds()[0]["verdict"] == "unreadable"


def test_a_declared_path_that_is_not_a_full_path_is_reported_not_read_as_unset(L, tmp_path, monkeypatch):
    """Resolved against each caller's folder it would be set for one session and unset for the next."""
    monkeypatch.chdir(tmp_path)
    _set(_declare_hold(L, tmp_path, path="HOLD"))
    (row,) = sc.launch_holds()
    assert row["verdict"] == "unreadable" and "not a full path" in row["why"]


def test_a_hold_file_that_cannot_be_checked_is_reported_not_read_as_unset(L, tmp_path, monkeypatch):
    marker = _set(_declare_hold(L, tmp_path))
    real = Path.stat

    def stat(self, *args, **kwargs):
        if self == marker:
            raise PermissionError(13, "Access is denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    (row,) = sc.launch_holds()
    assert row["verdict"] == "unreadable" and "cannot be checked" in row["why"]


def test_status_shows_a_hold_that_is_set_and_nothing_when_none_is(L, tmp_path, capsys):
    marker = _declare_hold(L, tmp_path)
    assert sc.main(["status"]) == 0
    assert "launch_holds" not in capsys.readouterr().out
    _set(marker)
    assert sc.main(["status"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[-1]["launch_holds"][0]["verdict"] == "orphaned" and len(rows) == len(sc.SLOTS) + 1


def test_the_queue_gives_no_turn_under_an_orphaned_hold_and_says_it_is_not_a_queue_wait(L, tmp_path):
    marker = _set(_declare_hold(L, tmp_path), minutes_ago=65)
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is False and state["needs_decision"] is True
    assert str(marker) in state["waiting_for"] and "not a queue wait" in state["waiting_for"]
    assert NOTE in state["waiting_for"] and "1 h 05 min" in state["waiting_for"]
    marker.unlink()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is True and "undecided_since" not in state          # the first-sight stamp goes with it


def test_a_launch_of_another_game_is_not_held_up_by_this_installs_hold(L, tmp_path):
    """The queue is shared with other games' launchers and the user's play sessions; their loops know no holds."""
    _set(_declare_hold(L, tmp_path))
    sc.enqueue("other-game", "test", ME, "main", files=[])
    assert sc.take_turn("other-game", games=none)["turn"] is True


def test_a_queued_launch_under_an_orphaned_hold_is_refused_after_five_minutes_and_its_ticket_removed(L, tmp_path):
    _set(_declare_hold(L, tmp_path))
    _queued()
    start = sc.now_utc()
    assert sc.take_turn("t", games=none, now=start)["needs_decision"] is True
    assert sc.take_turn("t", games=none, now=start + datetime.timedelta(minutes=4, seconds=59))["turn"] is False
    with pytest.raises(sc.Refused, match="needs a decision, not a queue wait.*Tell the user"):
        sc.take_turn("t", games=none, now=start + datetime.timedelta(minutes=5))
    assert sc.queue_status() == []                       # a waiter that never dequeues must not block the rest


def test_the_five_minutes_start_again_after_a_hold_was_cleared_and_set_anew(L, tmp_path):
    marker = _set(_declare_hold(L, tmp_path))
    _queued()
    start = sc.now_utc()
    sc.take_turn("t", games=none, now=start)
    marker.unlink()
    busy = lambda: ["skyrimvr.exe"]
    state = sc.take_turn("t", games=busy, now=start + datetime.timedelta(minutes=1))
    assert "needs_decision" not in state and state["waiting_for"].startswith("game or VR running")
    _set(marker)
    later = start + datetime.timedelta(minutes=6)
    assert sc.take_turn("t", games=none, now=later)["needs_decision"] is True              # counted from here
    with pytest.raises(sc.Refused, match="needs a decision"):
        sc.take_turn("t", games=none, now=later + datetime.timedelta(minutes=5))


def test_a_waiter_behind_the_head_of_the_queue_is_told_about_the_hold_too(L, tmp_path):
    marker = _set(_declare_hold(L, tmp_path))
    sc.enqueue("ahead", "test", ME, "main", files=[])
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["needs_decision"] is True and state["position"] == 2
    assert "(ahead) is ahead" in state["waiting_for"] and str(marker) in state["waiting_for"]
    assert state["waiting_for"].endswith("This is not a queue wait")


def test_a_hold_of_a_holder_that_only_waits_for_the_user_is_not_launched_under(L, tmp_path):
    """Its slot may be taken by a background test, but its do-not-launch file still stands: that needs a decision."""
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "installer", "writing", pid=ME)
    _set(marker)
    sc.await_user("installer", staged=True)
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is False and state["needs_decision"] is True and str(marker) in state["waiting_for"]


def test_a_session_that_awaits_the_user_still_gets_its_own_launch_under_its_own_hold(L, tmp_path):
    """Its own queued run is a supported flow; only OTHER sessions' waiting marks stop covering a hold."""
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "t", "installing", pid=ME)
    _set(marker)
    sc.await_user("t", staged=True)
    _queued()
    assert sc.take_turn("t", games=none)["turn"] is True


def test_a_hold_under_another_sessions_slot_is_an_ordinary_queue_wait(L, tmp_path):
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "installer", "writing", pid=ME)
    _set(marker)
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is False and "needs_decision" not in state and state["waiting_for"].startswith("slot held")
    # Named all the same: if that session has died, releasing its slot is not the end of this wait.
    assert "launch hold {} ({}) is set under that claim".format(marker, NOTE) in state["waiting_for"]
    assert "undecided_since" not in sc.queue_status()[0]


def test_a_session_that_set_the_hold_under_its_own_slot_still_gets_its_turn(L, tmp_path):
    """An installer that holds a slot, set the hold and then queues its check launch waits on nobody."""
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[0], "t", "installing", pid=ME)
    _set(marker)
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is True
    # Said, not assumed: written while t held its slot does not prove t wrote it.
    assert [hold["hold"] for hold in state["under_own_holds"]] == [str(marker)]
    turn = [json.loads(line) for line in Path(str(L) + ".claims-log.jsonl").read_text().splitlines()][-1]
    assert turn["event"] == "turn" and turn["under_own_holds"] == [str(marker)]


def test_a_turn_with_no_hold_set_says_nothing_about_holds(L, tmp_path):
    _declare_hold(L, tmp_path)
    _queued()
    assert "under_own_holds" not in sc.take_turn("t", games=none)


def test_a_slot_of_its_own_does_not_let_a_session_launch_under_someone_elses_old_hold(L, tmp_path):
    _set(_declare_hold(L, tmp_path), minutes_ago=300)
    sc.claim(sc.SLOTS[0], "t", "other work", pid=ME)
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is False and state["needs_decision"] is True
    assert "set before t's current claim" in state["waiting_for"] and "if t set it" in state["waiting_for"]


def test_its_own_slot_does_not_make_a_hold_its_own_while_a_session_that_awaits_the_user_holds_one_too(L, tmp_path):
    """The other session may have written it: with no slot of its own this launch would be asked for a decision,
    and holding an unrelated slot must not change that."""
    marker = _declare_hold(L, tmp_path)
    sc.claim(sc.SLOTS[1], "t", "earlier work", pid=ME)
    sc.claim(sc.SLOTS[0], "installer", "writing", pid=ME)
    _set(marker)
    sc.await_user("installer", staged=True)
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["turn"] is False and state["needs_decision"] is True
    assert "installer holds a slot but only waits for the user, and t holds one too" in state["waiting_for"]


def test_a_name_only_claim_of_its_own_covers_no_hold(L, tmp_path):
    """A claim with no recorded time cannot show the hold came after it."""
    marker = _declare_hold(L, tmp_path)
    led = sc.Ledger(L)
    led.value[sc.SLOTS[0]] = "t"
    led.save(sc.now_utc())
    _set(marker)
    _queued()
    assert sc.take_turn("t", games=none)["needs_decision"] is True


def test_an_unreadable_hold_declaration_stops_a_queued_launch_too(L, tmp_path):
    Path(str(L) + sc.HOLDS_SUFFIX).write_text("{not json", encoding="utf-8")
    _queued()
    state = sc.take_turn("t", games=none)
    assert state["needs_decision"] is True and "cannot be read" in state["waiting_for"]


def test_a_waiter_behind_the_head_is_refused_after_the_five_minutes_as_well(L, tmp_path):
    _set(_declare_hold(L, tmp_path))
    sc.enqueue("ahead", "test", ME, "main", files=[])
    _queued()
    start = sc.now_utc()
    sc.take_turn("t", games=none, now=start)
    with pytest.raises(sc.Refused, match="needs a decision"):
        sc.take_turn("t", games=none, now=start + datetime.timedelta(minutes=5))
    assert [ticket["owner"] for ticket in sc.queue_status()] == ["ahead"]


def test_a_poll_under_a_hold_rewrites_the_ledger_once_not_every_ten_seconds(L, tmp_path):
    _set(_declare_hold(L, tmp_path))
    _queued()
    start = sc.now_utc()
    sc.take_turn("t", games=none, now=start)
    first = L.read_bytes()
    sc.take_turn("t", games=none, now=start + datetime.timedelta(seconds=10))
    assert L.read_bytes() == first


def test_a_first_sight_stamp_nobody_can_read_is_set_again_not_waited_on(L, tmp_path):
    _set(_declare_hold(L, tmp_path))
    _queued()
    for bad in ("not a time", 12, "2999-01-01T00:00:00+00:00"):
        led = sc.Ledger(L)
        led.value[sc.QUEUE][0]["undecided_since"] = bad
        led.save(sc.now_utc())
        start = sc.now_utc()
        assert sc.take_turn("t", games=none, now=start)["needs_decision"] is True
        with pytest.raises(sc.Refused, match="needs a decision"):
            sc.take_turn("t", games=none, now=start + datetime.timedelta(minutes=5))
        _queued()


def test_hold_files_are_read_before_the_ledger_lock_is_taken(L, tmp_path, monkeypatch):
    """One may sit on a share that does not answer; every other session's claim waits on that lock."""
    _set(_declare_hold(L, tmp_path))
    _queued()
    order, read, enter = [], sc._hold_markers, sc._Lock.__enter__
    monkeypatch.setattr(sc, "_hold_markers", lambda *a, **k: (order.append("holds"), read(*a, **k))[1])
    monkeypatch.setattr(sc._Lock, "__enter__", lambda self: (order.append("lock"), enter(self))[1])
    sc.take_turn("t", games=none)
    assert order == ["holds", "lock"]


def test_a_look_at_the_queue_that_fails_costs_one_poll_and_judges_nothing(L, tmp_path, monkeypatch):
    """The ledger is being replaced at that instant: an asking launch is neither let through unchecked nor counted
    as waiting under a hold, and another game's launch gets its turn without the hold files being read."""
    _set(_declare_hold(L, tmp_path))
    _queued()
    real, calls = sc.Ledger, []

    def ledger(path):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("being replaced")
        return real(path)

    monkeypatch.setattr(sc, "Ledger", ledger)
    state = sc.take_turn("t", games=none)
    assert state == {"turn": False, "position": 1, "of": 1,
                     "waiting_for": "the launch holds, which could not be checked this time"}
    assert "undecided_since" not in sc.queue_status()[0]
    assert sc.take_turn("t", games=none)["needs_decision"] is True           # the next poll reads them
    sc.dequeue("t")
    sc.enqueue("other-game", "test", ME, "main", files=[])
    calls.clear()
    monkeypatch.setattr(sc, "_hold_markers", lambda *a, **k: pytest.fail("read the hold files"))
    assert sc.take_turn("other-game", games=none)["turn"] is True


def test_a_launch_the_holds_do_not_apply_to_never_reads_the_hold_files(L, tmp_path, monkeypatch):
    """Another game's launcher polls this queue every two seconds; a hold on a share that does not answer must not
    cost it anything."""
    _set(_declare_hold(L, tmp_path))
    sc.enqueue("other-game", "test", ME, "main", files=[])
    monkeypatch.setattr(sc, "_hold_markers", lambda *a, **k: pytest.fail("read the hold files"))
    assert sc.take_turn("other-game", games=none)["turn"] is True


def test_the_vr_launcher_queues_as_a_launch_the_holds_apply_to_and_ends_its_wait_on_the_refusal(L, tmp_path,
                                                                                                monkeypatch):
    vrh = _vrh()
    monkeypatch.setattr(sc, "running_games", lambda: [])
    monkeypatch.setattr(sc, "HOLD_GRACE", datetime.timedelta(0))
    marker = _set(_declare_hold(L, tmp_path))
    with pytest.raises(vrh.Refused, match="needs a decision, not a queue wait") as refused:
        vrh.wait_for_turn("t", "background", "r", None, 240, poll=10.0, sleep=lambda s: None, clock=lambda: 0.0)
    assert str(marker) in str(refused.value) and sc.queue_status() == []


def test_a_vr_run_that_may_not_start_undoes_nobodys_change(L, tmp_path, monkeypatch, capsys):
    """The user changed a setting between the turn and the refusal. The run itself never got to change anything."""
    vrh, settings = _vrh(), tmp_path / "SkyrimNet.yaml"
    settings.write_text("a: 1")
    monkeypatch.setattr(vrh, "startup_wait", lambda: None)
    monkeypatch.setattr(sc, "running_games", lambda: [])

    def refused(*args, **kwargs):
        settings.write_text("a: 2")
        raise vrh.Refused("a game runs")
    monkeypatch.setattr(vrh, "cmd_run", refused)
    assert vrh.main(["run", "--desktop", "background", "--owner", "me", "--queue", "--game-file", str(settings)]) == 2
    assert settings.read_text() == "a: 2" and "left_as_they_are" in capsys.readouterr().out
    assert [sc.Ledger(L).value[slot] for slot in sc.SLOTS] == [None, None]
