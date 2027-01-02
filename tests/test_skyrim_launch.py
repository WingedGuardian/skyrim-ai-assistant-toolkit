"""tools/skyrim-launch.py (flat SE/AE launcher through the launch queue) against a fake game folder, fake processes and
a fake queue -- never a real game."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "skyrim-launch.py"


@pytest.fixture
def sl(monkeypatch):
    sys.path.insert(0, str(REPO / "tools"))
    spec = importlib.util.spec_from_file_location("skyrim_launch", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeQueue:
    """The vr-headless queue helpers, recording the order they were called in."""

    def __init__(self, restored=True, parent=None, standing=()):
        self.calls = []
        self.standing = list(standing)      # what the user's own list adds to every queued run
        self.restored = restored
        self.parent = parent                # the pid of a live parent process that holds the turn, if one does

    PARENT_TURN = False

    def parent_still_holds(self, owner):
        return self.parent

    def leave_parent_turn(self, owner):
        self.calls.append("leave")

    def refuse_foreign_claims(self, owner):
        self.calls.append("foreign")

    def wait_for_turn(self, owner, desktop, reason, approved_at, timeout_min, files=(), game_files=(), undisturbed=False):
        self.calls.append(("turn", desktop, tuple(files), tuple(game_files)))
        self.undisturbed = undisturbed
        return {"turn": True, "files": list(files), "game_files": [*game_files, *self.standing]}

    def claim_live_test(self, owner):
        self.calls.append("claim")
        return None if self.PARENT_TURN else owner     # under a parent's turn nothing is claimed for this run

    def touch_claim(self, owner):
        pass

    def seal_test_files(self, owner):
        self.calls.append("seal")

    def restore_test_files(self, owner):
        self.calls.append("restore")

    def release_queued_claims(self, owner):
        self.calls.append("release")

    def give_turn_back(self, owner):
        self.calls.append("give back")

    def release_live_test(self, name):
        self.calls.append("release-live")


def game(tmp_path, *names):
    for name in names:
        (tmp_path / name).write_bytes(b"")
    return tmp_path


def wire(sl, monkeypatch, root, queue, games, restored=True, running=(), listed=True):
    """games: the list of (pid, start) lists find_game returns in turn (None = nothing found)."""
    monkeypatch.setattr(sl, "game_dir", lambda: root)
    monkeypatch.setattr(sl, "refuse_running_game",
                        lambda: (_ for _ in ()).throw(sl.Refused("already running: x")) if running else None)
    monkeypatch.setattr(sl, "refuse_without_steam", lambda root: None)
    monkeypatch.setattr(sl, "game_still_running", lambda: False)
    seq = list(games)
    monkeypatch.setattr(sl, "find_game", lambda since, timeout, touch, **kw: seq.pop(0) if seq else None)
    waited = []
    monkeypatch.setattr(sl, "wait_for_exit", lambda pid, start, touch, **kw: (waited.append(pid),
                                                                              queue.calls.append(("exit", pid))))
    monkeypatch.setattr(sl, "test_files_restored", lambda owner: restored)
    monkeypatch.setattr(sl, "turn_lists_files", lambda owner: listed)
    started = []

    def popen(argv, **kw):
        started.append((argv, kw))
        queue.calls.append(("start", Path(argv[0]).name))
    return started, popen


def call(sl, queue, popen, hold=False, vanilla=False, files=(), game_files=(), queued=True, parent_turn=False):
    return sl.run("tester", list(files), list(game_files), None, "test", 5, hold, vanilla, vr=queue, popen=popen,
                  sleep=lambda s: None, now=lambda: 1000.0, queue=queued, parent_turn=parent_turn)


def test_a_vr_install_is_sent_to_vr_headless(sl, tmp_path, monkeypatch):
    root = game(tmp_path, "SkyrimVR.exe", "SkyrimSE.exe")
    monkeypatch.setattr(sl, "game_dir", lambda: root)
    with pytest.raises(sl.Refused, match="vr-headless"):
        call(sl, FakeQueue(), lambda *a, **k: None)


def test_no_skyrimse_exe_refuses_before_queueing(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    monkeypatch.setattr(sl, "game_dir", lambda: tmp_path)
    with pytest.raises(sl.Refused, match="SkyrimSE.exe"):
        call(sl, queue, lambda *a, **k: None)
    assert queue.calls == []


def test_a_queued_run_waits_for_a_running_game_and_looks_again_after_its_turn(sl, tmp_path, monkeypatch):
    """The queue is what waits for the game to close; refusing before it meant that --queue never waited on SE and AE."""
    queue, order = FakeQueue(), []
    _, popen = wire(sl, monkeypatch, game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe"), queue, [(77, "s")])
    for name in ("refuse_running_game", "refuse_without_steam"):
        monkeypatch.setattr(sl, name, lambda *args, name=name: order.append((name, len(queue.calls))))
    assert call(sl, queue, popen) == 0
    assert order == [("refuse_without_steam", 0), ("refuse_running_game", 1), ("refuse_without_steam", 1)]


@pytest.mark.parametrize("who", ["refuse_running_game", "claim_live_test"])
def test_a_refusal_after_the_turn_gives_the_turn_back(sl, tmp_path, monkeypatch, who):
    queue = FakeQueue()
    started, popen = wire(sl, monkeypatch, game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe"), queue, [])

    def refuse(*args):
        raise sl.Refused("not now")
    monkeypatch.setattr(queue if who == "claim_live_test" else sl, who, refuse)
    with pytest.raises(sl.Refused, match="not now"):
        call(sl, queue, popen)
    assert queue.calls[1:] == ["give back"] and not started, "this run changed nothing, so it puts nothing back"


def test_a_refused_run_under_a_parents_turn_leaves_that_turn_alone(sl, tmp_path, monkeypatch):
    queue = FakeQueue(parent=4711)
    _, popen = wire(sl, monkeypatch, game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe"), queue, [], running=True)
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    with pytest.raises(sl.Refused, match="already running"):
        call(sl, queue, popen, queued=False, parent_turn=True)
    assert queue.calls == []


def test_a_run_that_measures_says_so_to_the_queue(sl, tmp_path, monkeypatch):
    queue, asked = FakeQueue(), []
    monkeypatch.setattr(sl, "run", lambda *args, **options: asked.append((args[5], options["undisturbed"])) or 0)
    assert sl.main(["run", "--owner", "me", "--queue", "--undisturbed"]) == 0
    assert sl.main(["run", "--owner", "me", "--queue"]) == 0
    assert asked == [(480, True), (480, False)]
    assert sl.main(["run", "--owner", "me", "--undisturbed"]) == 2


@pytest.mark.parametrize("names,vanilla,want", [
    (("SkyrimSE.exe", "skse64_loader.exe"), False, "skse64_loader.exe"),
    (("SkyrimSE.exe", "skse64_loader.exe"), True, "SkyrimSE.exe"),
    (("SkyrimSE.exe",), True, "SkyrimSE.exe"),
])
def test_the_loader_is_started_and_the_plain_game_only_on_request(sl, tmp_path, monkeypatch, names, vanilla, want):
    queue = FakeQueue()
    root = game(tmp_path, *names)
    started, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    assert call(sl, queue, popen, vanilla=vanilla) == 0
    assert Path(started[0][0][0]).name == want
    assert started[0][1]["creationflags"] & 0x08000000        # no console window for the loader


def test_a_missing_skse_loader_stops_before_the_queue(sl, tmp_path, monkeypatch):
    """The plain game would start, and a mod that needs SKSE would look broken or, worse, look fine."""
    queue = FakeQueue()
    _, popen = wire(sl, monkeypatch, game(tmp_path, "SkyrimSE.exe"), queue, [(77, "s")])
    with pytest.raises(sl.Refused, match="without SKSE.*--vanilla"):
        call(sl, queue, popen)
    assert queue.calls == []


def test_order_turn_seal_start_exit_restore_release(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    assert call(sl, queue, popen, files=["C:/x/a.ini"], game_files=["C:/x/b.yaml"]) == 0
    assert queue.calls == [("turn", "current", ("C:/x/a.ini",), ("C:/x/b.yaml",)), "claim", "seal",
                           ("start", "skse64_loader.exe"), ("exit", 77), "restore", "release", "release-live"]


def test_a_steam_relaunch_is_followed_to_the_second_game(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "a"), (78, "b")])
    assert call(sl, queue, popen) == 0
    assert [c for c in queue.calls if isinstance(c, tuple) and c[0] == "exit"] == [("exit", 77), ("exit", 78)]
    assert queue.calls.index("restore") > queue.calls.index(("exit", 78))


def test_an_unfinished_restore_keeps_the_turn(sl, tmp_path, monkeypatch, capsys):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")], restored=False)
    assert call(sl, queue, popen, files=["C:/x/a.ini"]) == 3
    assert "release" not in queue.calls and "release-live" not in queue.calls
    captured = capsys.readouterr()
    assert "KEPT" in captured.err
    # The same key vr-headless.py prints: a runner that starts either launcher looks for one thing.
    line = json.loads(captured.out.strip().splitlines()[-1])["restoration_unfinished"]
    assert line["owner"] == "tester" and "do not release" in line["next"] and "restore --owner tester" in line["next"]


def test_hold_stops_at_the_turn_without_starting(sl, tmp_path, monkeypatch, capsys):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    started, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    assert call(sl, queue, popen, hold=True, files=["C:/x/a.ini"]) == 10
    assert started == [] and "seal" not in queue.calls
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "skyrim-launch.py run --owner tester within" in out["next"] and "WITHOUT --queue" in out["next"]
    assert "restore --owner tester" in out["if_declined"]


def test_hold_without_files_does_not_name_a_restore(sl, tmp_path, monkeypatch, capsys):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [])
    assert call(sl, queue, popen, hold=True) == 10
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "restore" not in out["if_declined"] and "release SLOT --owner tester" in out["if_declined"]


def test_hold_names_the_restore_when_only_the_users_list_has_files(sl, tmp_path, monkeypatch, capsys):
    queue = FakeQueue(standing=["C:/x/SomeMod.ini"])
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [])
    assert call(sl, queue, popen, hold=True) == 10
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "restore --owner tester" in out["if_declined"]


def test_the_reconfirmed_run_takes_over_the_held_turn_without_a_second_one(sl, tmp_path, monkeypatch):
    # review 2026-12-09: a second --queue turn backed the files up again after the test changed them
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    assert call(sl, queue, popen, queued=False) == 0
    assert not any(isinstance(c, tuple) and c[0] == "turn" for c in queue.calls)
    assert queue.calls[:2] == ["claim", "seal"] and queue.calls[-3:] == ["restore", "release", "release-live"]


def test_a_turn_held_by_a_live_parent_process_is_left_to_it(sl, tmp_path, monkeypatch, capsys):
    """Issue #95: a runner that took the turn itself and starts this launcher as its child restores and releases
    afterwards; the launcher reports what the game did, not a cleanup that is not its own."""
    queue = FakeQueue(parent=4242)
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")], restored=False)     # the parent has not restored yet
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    assert call(sl, queue, popen, queued=False, parent_turn=True) == 0
    assert not {"restore", "release", "release-live"} & set(queue.calls) and queue.calls[-1] == "leave"
    captured = capsys.readouterr()
    assert "KEPT" not in captured.err and "WARNING" not in captured.err
    left = json.loads(captured.out.strip().splitlines()[-1])["turn_left_to_parent"]
    assert (left["owner"], left["pid"]) == ("tester", 4242)


def test_a_game_still_running_keeps_the_turn_even_under_a_parents_turn(sl, tmp_path, monkeypatch, capsys):
    queue = FakeQueue(parent=4242)
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    monkeypatch.setattr(sl, "game_still_running", lambda: True)
    assert call(sl, queue, popen, queued=False, parent_turn=True) == 3
    captured = capsys.readouterr()
    assert "KEPT" in captured.err and "leave" in queue.calls
    line = json.loads(captured.out.strip().splitlines()[-1])["restoration_unfinished"]
    assert line["owner"] == "tester" and "every game has closed" in line["next"] and "do not release" in line["next"]
    assert "restore --owner tester" in line["next"]


def test_a_kept_turn_that_listed_no_files_is_not_told_to_restore(sl, tmp_path, monkeypatch, capsys):
    """`restore` refuses a turn with no backed-up files, so a runner told to restore first could never release."""
    queue = FakeQueue(parent=4242)
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")], listed=False)
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    monkeypatch.setattr(sl, "game_still_running", lambda: True)
    assert call(sl, queue, popen, queued=False, parent_turn=True) == 3
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["restoration_unfinished"]
    assert "restore" not in line["next"] and "release SLOT --owner tester" in line["next"]
    assert "every game has closed" in line["next"]


def test_a_parents_turn_is_not_left_to_it_unless_the_parent_asked(sl, tmp_path, monkeypatch):
    queue = FakeQueue(parent=4242)
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    assert call(sl, queue, popen, queued=False) == 0
    assert queue.calls[-3:] == ["restore", "release", "release-live"] and "leave" not in queue.calls


def test_a_run_whose_parent_is_gone_restores_and_releases_itself(sl, tmp_path, monkeypatch):
    queue = FakeQueue(parent=None)
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: True)
    assert call(sl, queue, popen, queued=False, parent_turn=True) == 0
    assert queue.calls[-4:] == ["restore", "release", "release-live", "leave"]   # protected until it has restored


def test_parent_turn_does_not_go_with_queue(sl, capsys):
    assert sl.main(["run", "--owner", "tester", "--queue", "--parent-turn"]) == 2
    assert "--parent-turn" in capsys.readouterr().err


def test_a_run_without_queue_and_without_a_held_turn_refuses(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    started, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    monkeypatch.setattr(sl, "holds_queued_turn", lambda owner: False)
    with pytest.raises(sl.Refused, match="no queued turn"):
        call(sl, queue, popen, queued=False)
    assert started == [] and queue.calls == []


def test_a_turn_held_in_the_older_ledger_starts_no_game(sl, tmp_path, monkeypatch):
    """A turn taken with --hold before the update. Reconfirmed without --queue it would start a game that the other
    toolkits on this PC do not see."""
    import shared_claims as sc
    monkeypatch.delenv("SHARED_CLAIMS_LEDGER", raising=False)
    monkeypatch.setattr(sc, "CONF", tmp_path / "no.conf")
    monkeypatch.setattr(sc, "OWN_LEDGER", tmp_path / "own" / "shared-claims.json")
    sc.enqueue("tester", "test", os.getpid(), "current", files=[], path=str(sc.OWN_LEDGER))
    assert sc.take_turn("tester", path=str(sc.OWN_LEDGER), games=lambda: [])["turn"]
    started, popen = wire(sl, monkeypatch, game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe"), FakeQueue(), [(77, "s")])
    vr = sl._vr()
    with pytest.raises(vr.Refused, match="other toolkits do not see"):
        call(sl, vr, popen, queued=False)
    assert started == [] and all(sc.Ledger(sc.OWN_LEDGER).value[slot] == "tester" for slot in sc.SLOTS)


def test_a_game_that_never_appears_restores_releases_and_says_so(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [])
    assert call(sl, queue, popen) == 4          # not 0: "the game ran" would be false
    assert queue.calls[-3:] == ["restore", "release", "release-live"]


def test_a_game_still_running_at_the_end_keeps_the_turn_and_restores_nothing(sl, tmp_path, monkeypatch):
    # review round 4: a game that came up late (Steam slow to start) ran outside any turn, on restored files
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [])
    monkeypatch.setattr(sl, "game_still_running", lambda: True)
    assert call(sl, queue, popen, files=["C:/x/a.ini"]) == 3
    assert "restore" not in queue.calls and "release" not in queue.calls


def test_after_a_session_that_ran_a_new_game_is_never_adopted(sl, tmp_path, monkeypatch):
    # review round 4: any SkyrimSE.exe started within 45 s of a normal exit (the user's own game) was followed
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "a"), (78, "b")])
    monkeypatch.setattr(sl, "RELAUNCH_IF_UNDER_S", 0.0)
    assert call(sl, queue, popen) == 0
    assert [c for c in queue.calls if isinstance(c, tuple) and c[0] == "exit"] == [("exit", 77)]


def test_a_steam_build_refuses_while_steam_is_closed(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe", "steam_api64.dll")
    monkeypatch.setattr(sl, "game_dir", lambda: root)
    monkeypatch.setattr(sl, "refuse_running_game", lambda: None)
    monkeypatch.setattr(sl, "steam_running", lambda: False)
    with pytest.raises(sl.Refused, match="Steam is not running"):
        call(sl, queue, lambda *a, **k: None)
    assert queue.calls == []


def test_a_gog_build_does_not_need_steam(sl, tmp_path, monkeypatch):
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe", "skse64_loader.exe")
    monkeypatch.setattr(sl, "steam_running", lambda: (_ for _ in ()).throw(AssertionError("asked")))
    sl.refuse_without_steam(root)


def test_the_real_vr_headless_helpers_match_how_skyrim_launch_calls_them(sl):
    # review round 4: every other test injects a fake queue, so a renamed helper or changed signature stayed green
    import inspect
    vr = sl._vr()
    expected = {"refuse_foreign_claims": ["owner"], "claim_live_test": ["owner"], "touch_claim": ["owner"],
                "seal_test_files": ["owner"], "restore_test_files": ["owner"], "release_queued_claims": ["owner"],
                "release_live_test": ["name"]}
    for name, params in expected.items():
        assert list(inspect.signature(getattr(vr, name)).parameters) == params, name
    wait = inspect.signature(vr.wait_for_turn).parameters
    assert list(wait)[:5] == ["owner", "desktop", "reason", "approved_at", "timeout_min"]
    assert "files" in wait and "game_files" in wait


def test_a_failed_start_restores_and_releases(sl, tmp_path, monkeypatch):
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    wire(sl, monkeypatch, root, queue, [])

    def broken(*a, **k):
        raise OSError("cannot start")
    with pytest.raises(OSError):
        call(sl, queue, broken)
    assert queue.calls[-3:] == ["restore", "release", "release-live"]


def test_started_after_keeps_only_processes_from_this_run(sl, monkeypatch):
    import shared_claims
    monkeypatch.setattr(shared_claims, "parse", lambda s: __import__("datetime").datetime.fromisoformat(s))
    entries = [(1, "1970-01-01T00:16:00+00:00"), (2, "1970-01-01T00:16:50+00:00"), (3, "1970-01-01T00:17:00+00:00")]
    # since = 1000 s = 00:16:40 (2 s grace): 2 and 3 qualify, newest first
    assert sl.started_after(entries, 1000.0) == [(3, "1970-01-01T00:17:00+00:00"), (2, "1970-01-01T00:16:50+00:00")]


@pytest.mark.parametrize("argv", [["run", "--queue"], ["launch"], ["run", "--owner"],
                                  ["run", "--owner", "x", "--hold"], ["run", "--owner", "x", "--test-file", "a"]])
def test_usage_needs_run_owner_and_queue(sl, argv):
    assert sl.main(argv) == 2


def test_wait_for_exit_does_not_count_an_unreadable_check_as_an_exit(sl, monkeypatch):
    import shared_claims
    answers = [shared_claims.Unknown("busy"), True, False]

    def alive(pid, start):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(shared_claims, "process_alive", alive)
    sl.wait_for_exit(1, "s", lambda: None, sleep=lambda s: None, clock=lambda: 0.0)
    assert answers == []


# ----------------------------------------------------------------- devbench_own on SE/AE (4.5.0 parity audit)

def test_the_session_file_lives_while_the_game_runs_and_goes_after(sl, tmp_path, monkeypatch):
    monkeypatch.setenv("SKYRIM_LAUNCH_DIR", str(tmp_path / "state"))
    queue = FakeQueue()
    root = game(tmp_path, "SkyrimSE.exe", "skse64_loader.exe")
    _, popen = wire(sl, monkeypatch, root, queue, [(77, "s")])
    seen = []
    monkeypatch.setattr(sl, "wait_for_exit", lambda pid, start, touch, **kw: seen.append(
        json.loads((tmp_path / "state" / "session.json").read_text(encoding="utf-8"))))
    assert call(sl, queue, popen) == 0
    assert seen and seen[0]["pid"] == 77 and seen[0]["creator_pid"] == __import__("os").getpid()
    assert not (tmp_path / "state" / "session.json").exists()


def test_devbench_own_finds_a_flat_game_when_no_vr_session_is_active(tmp_path):
    import devbench_own as dbo
    (tmp_path / "flat").mkdir()
    (tmp_path / "flat" / "session.json").write_text(json.dumps({"pid": 77, "creator_pid": 5}), encoding="utf-8")
    assert dbo.session_pid(state_dir=tmp_path / "vr", flat_dir=tmp_path / "flat") == 77
    with pytest.raises(dbo.NotYours, match="started by process 5"):
        dbo.session_pid(creator=6, state_dir=tmp_path / "vr", flat_dir=tmp_path / "flat")
    with pytest.raises(dbo.NotYours, match="no active"):
        dbo.session_pid(state_dir=tmp_path / "vr", flat_dir=tmp_path / "none")


@pytest.mark.parametrize("exe,port", [("SkyrimVR.exe", 8921), ("SkyrimSE.exe", 8920)])
def test_devbench_own_defaults_to_the_runtimes_port(tmp_path, monkeypatch, exe, port):
    import devbench_own as dbo
    monkeypatch.delenv("DEVBENCH_PORT", raising=False)
    (tmp_path / exe).write_bytes(b"")
    monkeypatch.setattr(dbo, "_game_root", lambda: tmp_path)
    assert dbo._port() == port


def test_devbench_own_reads_the_game_folder_not_the_toolkit_folder(tmp_path, monkeypatch):
    # review round 4: a VR install with the toolkit elsewhere (SKYRIM_GAME_ROOT) got the SE port
    import devbench_own as dbo
    monkeypatch.delenv("DEVBENCH_PORT", raising=False)
    game = tmp_path / "game"
    game.mkdir()
    (game / "SkyrimSE.exe").write_bytes(b"")
    (tmp_path / "toolkit").mkdir()
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(game))
    monkeypatch.setattr(dbo, "ROOT", tmp_path / "toolkit")
    assert dbo._port() == 8920            # read from the game folder; the toolkit folder holds no exe


def test_whether_a_turn_listed_files_is_read_from_the_ledger_and_a_failed_read_names_the_restore(sl, tmp_path,
                                                                                                monkeypatch):
    import shared_claims
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "claims.json"))
    monkeypatch.setenv("SHARED_CLAIMS_LOCK", str(tmp_path / "claims.lock"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))          # no machine pin decides this test
    assert sl.turn_lists_files("tester") is False                               # no turn, so no listed files
    monkeypatch.setattr(shared_claims, "test_files", lambda owner, path=None: {"folder": "x"})
    assert sl.turn_lists_files("tester") is True
    monkeypatch.setattr(shared_claims, "test_files",
                        lambda owner, path=None: (_ for _ in ()).throw(shared_claims.Refused("two folders")))
    assert sl.turn_lists_files("tester") is True                                # `restore` then says so itself
