"""vr-headless keeps a headless test run from changing SkyrimNet's databases (tools/skyrimnet_db_guard.py).

`on` backs the database folder up before anything changes; `off` puts it back once the game is closed. A change it
cannot attribute to the test (made after the test game was last seen, with the headless setup no longer in place)
is held for the user: VR is restored anyway, `off` exits 4, and `on` refuses until `off --skyrimnet-db restore|keep`.
Nothing here reaches the real machine (the `tree` fixture stubs every process and desktop call)."""
import json
import os
from pathlib import Path
import time

import pytest

from test_headless_run_failure import _fail_first_wait
from test_vr_headless import load, tree, world  # noqa: F401  (the fixtures)

DB = ("Data", "SKSE", "Plugins", "SkyrimNet", "data")
GAME_RUNNING = [{"ProcessName": "SkyrimVR", "Id": 4242, "Path": "C:/fake/SkyrimVR.exe", "StartTime": "x"}]


@pytest.fixture
def net(tree):  # noqa: F811
    folder = tree["game"].joinpath(*DB)
    folder.mkdir(parents=True)
    (folder / "SkyrimNet-111.db").write_bytes(b"SQLite format 3\x00 the player's memories" + b"m" * 200)
    (folder / "SkyrimNet-222.db").write_bytes(b"SQLite format 3\x00 another save" + b"n" * 100)
    (folder / "bench").mkdir()                      # subfolders hold no databases; they are left alone
    return dict(tree, db=folder, before=files(folder))


def files(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


def state(t):
    return json.loads((t["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))


def play(t, name="SkyrimNet-111.db", data=b"changed by the test game", late=False):
    """Write to a database as the game would; `late` dates it long after the test game was last seen."""
    p = t["db"] / name
    p.write_bytes(data)
    when = time.time() + (100000 if late else 0)
    os.utime(p, (when, when))


def repair_vr_by_hand(t):
    """The user restores the exact ordinary settings, ending the headless setup."""
    ordinary = next(Path(entry["backup"]) for entry in state(t)["files"]
                    if Path(entry["path"]) == t["settings"])
    t["settings"].write_bytes(ordinary.read_bytes())


def test_a_session_puts_every_database_back_byte_for_byte(net, capsys):
    mod = net["mod"]
    assert mod.main(["on"]) == 0
    assert state(net)["skyrimnet_db"]["files"].keys() == net["before"].keys()
    play(net)
    (net["db"] / "SkyrimNet-333.db-journal").write_bytes(b"a journal the run left")
    assert mod.main(["off"]) == 0
    assert files(net["db"]) == net["before"]
    kept = list((net["tmp"] / "state").rglob("SkyrimNet-333.db-journal"))
    assert kept, "what the run left is moved aside, never deleted"
    assert "pre-run copy put back" in capsys.readouterr().out


def test_an_unchanged_database_is_left_alone(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    assert mod.main(["off"]) == 0
    assert files(net["db"]) == net["before"]
    assert "unchanged by the run" in capsys.readouterr().out


def test_without_skyrimnet_a_session_records_and_changes_nothing(tree):  # noqa: F811
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    assert "skyrimnet_db" not in json.loads((tree["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))
    assert mod.main(["off"]) == 0
    assert not (tree["tmp"] / "state" / "skyrimnet-db-store").exists()


def test_a_late_change_is_restored_while_the_headless_setup_stayed_in_place(net):
    """Normal VR play was impossible while the files `on` wrote are still in place, so the change was the test's."""
    mod = net["mod"]
    mod.main(["on"])
    play(net, late=True)
    assert mod.main(["off"]) == 0
    assert files(net["db"]) == net["before"]


def test_a_change_seen_while_the_test_game_ran_is_restored_after_vr_was_repaired(net):
    mod = net["mod"]
    mod.main(["on"])
    play(net)                                    # dated now, within the margin of the backup/last sighting
    repair_vr_by_hand(net)
    assert mod.main(["off"]) == 0
    assert files(net["db"]) == net["before"]


def test_play_after_vr_was_repaired_by_hand_is_held_and_vr_is_still_restored(net, capsys):
    mod = net["mod"]
    original_dll = net["dll"].read_bytes()
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    assert mod.main(["off"]) == 4
    err = capsys.readouterr().err
    assert "SKYRIMNET DATABASE NOT RESTORED" in err and "SkyrimNet-111.db" in err
    assert (net["db"] / "SkyrimNet-111.db").read_bytes() == b"changed by the test game"   # left as it is
    assert net["dll"].read_bytes() == original_dll                                           # VR restored anyway
    assert not (net["tmp"] / "state" / "state.json").exists()
    assert mod.main(["on"]) == 2                                                             # refuses until decided
    assert "waiting for your decision" in capsys.readouterr().err
    assert mod.main(["status"]) == 0
    assert "decision pending" in capsys.readouterr().out


def test_the_user_can_keep_a_held_database(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    mod.main(["off"])
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 0
    assert (net["db"] / "SkyrimNet-111.db").read_bytes() == b"changed by the test game"
    assert not (net["tmp"] / "state" / "skyrimnet-db-pending.json").exists()
    assert list((net["tmp"] / "state").glob("skyrimnet-db-decided-*.pending.json")), "the decision is kept on record"
    assert mod.main(["on"]) == 0


def test_the_user_can_put_the_pre_run_copy_back_after_a_hold(net):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    mod.main(["off"])
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 0
    assert files(net["db"]) == net["before"]


def test_restore_after_a_hold_never_undoes_newer_play_without_saying_so(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    mod.main(["off"])
    play(net, data=b"the player kept playing after the hold")
    capsys.readouterr()
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 2
    assert "changed after the hold was reported" in capsys.readouterr().err
    assert (net["db"] / "SkyrimNet-111.db").read_bytes() == b"the player kept playing after the hold"
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 0      # asked twice: the user means it
    assert files(net["db"]) == net["before"]


def test_keep_is_refused_after_an_interrupted_forced_restore(net, monkeypatch, capsys):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    mod.main(["off"])
    real = mod.skyrimnet_db_guard.restore

    def dies_midway(record, kept, idle, **kw):
        kw["on_first_change"]()
        raise OSError("power cut")
    monkeypatch.setattr(mod.skyrimnet_db_guard, "restore", dies_midway)
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 2
    monkeypatch.setattr(mod.skyrimnet_db_guard, "restore", real)
    capsys.readouterr()
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 2
    assert "interrupted" in capsys.readouterr().err
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 0
    assert files(net["db"]) == net["before"]


def test_a_failure_is_held_never_lost_and_vr_is_still_restored(net, monkeypatch, capsys):
    mod = net["mod"]
    original_dll = net["dll"].read_bytes()
    mod.main(["on"])
    play(net)

    def broken(*a, **k):
        raise RuntimeError("SkyrimNet database backup missing or corrupt")
    monkeypatch.setattr(mod.skyrimnet_db_guard, "restore", broken)
    assert mod.main(["off"]) == 4
    assert "was not put back" in capsys.readouterr().err
    assert net["dll"].read_bytes() == original_dll
    assert (net["tmp"] / "state" / "skyrimnet-db-pending.json").exists()


def test_nothing_starts_while_the_game_runs(net, monkeypatch, capsys):
    mod = net["mod"]
    monkeypatch.setattr(mod, "read_processes", lambda: GAME_RUNNING)
    before = net["settings"].read_bytes()
    assert mod.main(["on"]) == 2
    assert "SkyrimVR is running" in capsys.readouterr().err
    assert net["settings"].read_bytes() == before
    assert not (net["tmp"] / "state" / "state.json").exists()


def test_a_decision_waits_while_the_game_runs(net, monkeypatch):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    mod.main(["off"])
    monkeypatch.setattr(mod, "read_processes", lambda: GAME_RUNNING)
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 2
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 2
    assert (net["db"] / "SkyrimNet-111.db").read_bytes() == b"changed by the test game"


def test_a_game_that_starts_during_the_backup_starts_nothing(net, monkeypatch):
    mod = net["mod"]
    calls = []

    def processes():
        calls.append(1)
        return GAME_RUNNING if len(calls) > 1 else []
    monkeypatch.setattr(mod, "read_processes", processes)
    assert mod.main(["on"]) == 2
    assert not (net["tmp"] / "state" / "state.json").exists()


def test_a_sighting_counts_only_for_its_own_session(net):
    mod = net["mod"]
    mod.main(["on"])
    st = mod.load_state()
    mod.note_game_seen("some-other-session")
    assert mod.game_last_seen(st) == st["skyrimnet_db"]["taken_at"]
    mod.note_game_seen(st["since"])
    assert mod.game_last_seen(st) > st["skyrimnet_db"]["taken_at"]


def test_a_sighting_while_the_game_ran_covers_a_change_after_the_backup(net, monkeypatch):
    mod = net["mod"]
    mod.main(["on"])
    st = mod.load_state()
    repair_vr_by_hand(net)
    later = time.time() + 100000
    play(net, late=True)
    with monkeypatch.context() as m:
        m.setattr(mod.time, "time", lambda: later + 10)
        mod.note_game_seen(st["since"])              # the test game ran until after that change
    assert mod.main(["off"]) == 0
    assert files(net["db"]) == net["before"]


def test_the_exit_wait_records_sightings_while_the_game_runs(net, monkeypatch):
    mod = net["mod"]
    ticks = []

    class Watch:
        n = 0

        def __init__(self, games, port):
            pass

        def gone(self):
            Watch.n += 1
            return Watch.n > 3
    monkeypatch.setattr(mod, "ExitWatch", Watch)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    assert mod.wait_until_exited([], 8921, tick=lambda: ticks.append(1))
    assert len(ticks) == 3


def test_a_pending_decision_names_only_this_installs_folder_and_store(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    mod.main(["off"])
    pending = net["tmp"] / "state" / "skyrimnet-db-pending.json"
    doc = json.loads(pending.read_text(encoding="utf-8"))
    doc["record"]["folder"] = str(net["tmp"] / "elsewhere")
    pending.write_text(json.dumps(doc), encoding="utf-8")
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 2
    assert "names another folder" in capsys.readouterr().err


def test_the_cli_takes_only_restore_or_keep(net, capsys):
    mod = net["mod"]
    assert mod.main(["off", "--skyrimnet-db", "delete"]) == 2
    assert mod.main(["on", "--skyrimnet-db", "keep"]) == 2
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 2           # nothing is pending
    assert "no SkyrimNet database decision is pending" in capsys.readouterr().err


def _record_sightings(mod, world):  # noqa: F811
    seen = []
    real = mod.note_game_seen
    mod.note_game_seen = lambda since: (seen.append(world.clock.now), real(since))[1]
    return seen


def test_a_full_run_records_sightings_until_the_exit_and_puts_the_database_back(net, world):  # noqa: F811
    mod = net["mod"]
    seen = _record_sightings(mod, world)
    world.events.append((100, lambda: play(net)))       # the test game writes its memories while it runs
    world.events.append((245, world.game_exits))        # off the 30 s grid: no periodic sighting lands after it
    assert mod.main(["run", "--desktop", "background", "--park"]) == 0
    assert len([t for t in seen if t < 245]) >= 5, seen  # every SEEN_EVERY_S while the game runs
    assert max(seen) >= 245, "the exit the run waited for is a sighting too"
    assert files(net["db"]) == net["before"]


def test_an_orderly_stop_records_a_sighting_before_and_after_the_quit(net, world, capsys):  # noqa: F811
    mod = net["mod"]
    seen = _record_sightings(mod, world)
    _fail_first_wait(mod, mod.ProcessReadError("fixture: inventory failed"))
    assert mod.main(["run", "--desktop", "background"]) == 2
    assert world.quits, "the game was quit in order"
    assert len(seen) >= 2, seen
    assert files(net["db"]) == net["before"]


# ---- 4.3.2 release review (vr-headless)
def test_what_the_run_left_is_moved_aside_across_drives(net, monkeypatch):
    """The kept folder sits beside the toolkit, the database beside the game: on two drives os.replace between them
    fails (WinError 17), and every later restore failed the same way."""
    import errno
    mod = net["mod"]
    real_replace, real_rename = os.replace, os.rename

    def one_drive_only(real):
        def move(src, dst):
            if Path(src).parent.resolve() != Path(dst).parent.resolve():
                raise OSError(errno.EXDEV, "not the same device")
            return real(src, dst)
        return move
    mod.main(["on"])
    play(net)
    (net["db"] / "SkyrimNet-333.db-journal").write_bytes(b"a journal the run left")
    monkeypatch.setattr(os, "replace", one_drive_only(real_replace))
    monkeypatch.setattr(os, "rename", one_drive_only(real_rename))
    assert mod.main(["off"]) == 0
    assert files(net["db"]) == net["before"]
    assert list((net["tmp"] / "state").rglob("SkyrimNet-333.db-journal"))


def test_without_the_openvr_swap_a_late_change_is_held(net, capsys):
    """Release review: without OpenComposite in the game folder `on` swaps nothing there, and the settings file alone
    does not stop normal play through another runtime; the session is not vouched for, so a late change is held."""
    mod = net["mod"]
    (net["game"] / "openvr_api.dll").write_bytes(b"MZ Valve's own openvr_api.dll")
    assert mod.main(["on"]) == 0
    assert "not OpenComposite; left alone" in capsys.readouterr().out
    play(net, late=True)
    assert mod.main(["off"]) == 4
    assert (net["db"] / "SkyrimNet-111.db").read_bytes() == b"changed by the test game"


def _guard(net):
    return net["mod"].skyrimnet_db_guard


def test_a_staged_copy_left_by_an_interrupted_restore_is_never_a_late_change(net):
    guard = _guard(net)
    record = guard.take(net["tmp"] / "game", net["tmp"] / "store", lambda: None)
    play(net)
    part = net["db"] / ("SkyrimNet-111.db" + guard.PART)
    part.write_bytes(b"staged earlier")
    later = time.time() + 100000
    os.utime(part, (later, later))
    result = guard.restore(record, net["tmp"] / "kept", lambda: None, last_seen=time.time())
    assert result["restored"] and files(net["db"]) == net["before"]


def test_keep_moves_a_leftover_staged_copy_out_of_skyrimnets_folder(net):
    guard = _guard(net)
    record = guard.take(net["tmp"] / "game", net["tmp"] / "store", lambda: None)
    part = net["db"] / ("SkyrimNet-111.db" + guard.PART)
    part.write_bytes(b"staged earlier")
    guard.keep(record, net["tmp"] / "kept", lambda: None)
    assert not part.exists() and (net["tmp"] / "kept" / part.name).is_file()


def _held_with_vr_restore_failing_once(net, monkeypatch):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    real = mod.restore_context
    monkeypatch.setattr(mod, "restore_context", lambda *_: ["fixture: a file is held"])
    assert mod.main(["off"]) == 3                                   # held, and the VR restore did not verify
    monkeypatch.setattr(mod, "restore_context", real)
    return mod


def test_a_decision_given_while_the_session_is_still_open_is_applied(net, monkeypatch, capsys):
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 0
    assert not (net["tmp"] / "state" / mod.DB_PENDING).exists()
    assert (net["db"] / "SkyrimNet-111.db").read_bytes() == b"changed by the test game"
    assert "kept as it is" in capsys.readouterr().out


def test_run_refuses_to_adopt_a_session_whose_database_decision_is_pending(net, monkeypatch, capsys):
    """`run` refuses before it changes anything: it never reaches `emu on` or the launch."""
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    monkeypatch.setattr(mod, "IS_WINDOWS", True)        # off Windows `run` refuses earlier, before this check
    capsys.readouterr()
    reached = []
    monkeypatch.setattr(mod, "cmd_launch", lambda desktop: reached.append("launch") or {})
    monkeypatch.setattr(mod, "cmd_emu", lambda arg: reached.append("emu") or 0)
    assert mod.main(["run", "--desktop", "background"]) == 2
    assert "waiting for your decision" in capsys.readouterr().err
    assert reached == []


def test_a_briefly_held_database_file_is_replaced_on_a_retry(net, monkeypatch):
    """An antivirus or indexer holding the file for a moment (WinError 5/32) no longer stops the restore half way."""
    guard = _guard(net)
    record = guard.take(net["tmp"] / "game", net["tmp"] / "store", lambda: None)
    play(net)
    real, calls = os.replace, []

    def held_once(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError(32, "being used by another process")
        return real(src, dst)
    monkeypatch.setattr(guard.time, "sleep", lambda s: None)
    monkeypatch.setattr(os, "replace", held_once)
    assert guard.restore(record, net["tmp"] / "kept", lambda: None)["restored"]
    assert files(net["db"]) == net["before"] and len(calls) >= 2


# ---- 4.3.2 review of the fix commit
def test_a_refused_answer_still_restores_vr(net, monkeypatch, capsys):
    """F2: the answer is refused (the database changed after the hold), but VR goes back whatever happens."""
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    play(net, data=b"played again after the hold", late=True)
    capsys.readouterr()
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 4
    err = capsys.readouterr().err
    assert "the answer was not applied (Refused" in err and "changed after the hold" in err
    assert mod.load_state() is None, "VR restored, session closed"
    assert (net["tmp"] / "state" / mod.DB_PENDING).exists(), "the decision stays pending"


def test_launch_refuses_a_session_whose_database_was_already_handled(net, monkeypatch, capsys):
    """F3: the check sits in launch (the choke point), so a manual launch cannot reuse the session."""
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    monkeypatch.setattr(mod, "IS_WINDOWS", True)        # off Windows `launch` refuses earlier, before this check
    capsys.readouterr()
    assert mod.main(["launch", "--desktop", "background"]) == 2
    assert "waiting for your decision" in capsys.readouterr().err


def test_an_answer_with_no_pending_file_left_still_restores_vr(net, monkeypatch, capsys):
    """Review of d4d614a (F3): the session holds a held result but the pending file is gone: the cached result is
    reported, nothing is written for it, and VR goes back."""
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    pending = net["tmp"] / "state" / mod.DB_PENDING
    pending.rename(pending.with_name("moved-aside.json"))
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 4
    assert mod.load_state() is None


def test_a_malformed_pending_file_is_a_held_result_and_vr_still_goes_back(net, monkeypatch, capsys):
    """Review of d4d614a (F4): valid JSON of the wrong shape must not stop `off` before the VR files are restored."""
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    (net["tmp"] / "state" / mod.DB_PENDING).write_text("[1]", encoding="utf-8")
    capsys.readouterr()
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 4
    assert "the answer was not applied" in capsys.readouterr().err
    assert mod.load_state() is None


def test_an_applied_answer_whose_state_write_fails_says_so_and_vr_goes_back(net, monkeypatch, capsys):
    """Review of cac688c (G1): the answer is applied, then the session's state write fails: the real result is reported
    with a note, never "not applied", and `off` still restores VR."""
    mod = _held_with_vr_restore_failing_once(net, monkeypatch)
    real = mod.save_state
    calls = []

    def fails_once(st):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("fixture: state folder is read-only")
        return real(st)
    monkeypatch.setattr(mod, "save_state", fails_once)
    capsys.readouterr()
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 0
    out, err = capsys.readouterr()
    assert "the answer was applied" in err and "kept as it is" in out
    assert not (net["tmp"] / "state" / mod.DB_PENDING).exists() and mod.load_state() is None


# --- a test keeps nothing; the mods built on SkyrimNet and the settings a game rewrites -------------------------------

@pytest.fixture
def addons(net):
    """The files of the mods built on SkyrimNet, and what a mod install puts beside them."""
    plugins = net["tmp"] / "game" / "Data" / "SKSE" / "Plugins"
    covered = {"IntelEngine/data/intel-1.db": b"intel", "IntelEngine/political_state.json": b"{}",
               "RumourEngine/data/RumourEngine-1.db": b"rumours", "STFU/data/stfu.db": b"quiet",
               "SkyrimNet/config/SkyrimNet.yaml": b"logLevel: info\n",
               "SkyrimNet/config/plugins/IntelEngine/settings.yaml": b"mine: 1\n"}
    installed = {"IntelEngine/IntelEngine.toml": b"v1", "SkyrimNet/config/Providers.yaml": b"provider",
                 "SkyrimNet/config/plugins/IntelEngine/manifest.yaml": b"v1"}
    for name, data in {**covered, **installed}.items():
        (plugins / name).parent.mkdir(parents=True, exist_ok=True)
        (plugins / name).write_bytes(data)
    return dict(net, plugins=plugins, covered=covered, installed=installed)


def test_a_test_never_keeps_its_history_even_when_asked(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    play(net)
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 0
    assert files(net["db"]) == net["before"]
    assert "never keeps" in capsys.readouterr().err


def test_a_forced_keep_never_answers_the_hold_it_caused(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    repair_vr_by_hand(net)
    play(net, late=True)
    assert mod.main(["off", "--skyrimnet-db", "keep"]) == 4
    assert (net["tmp"] / "state" / "skyrimnet-db-pending.json").exists()
    assert mod.main(["on"]) != 0


def test_the_add_ons_files_and_skyrimnets_settings_come_back(addons):
    mod = addons["mod"]
    mod.main(["on"])
    for name in {**addons["covered"], **addons["installed"]}:
        (addons["plugins"] / name).write_bytes(b"changed while the test ran")
    (addons["plugins"] / "RumourEngine/data/RumourEngine-1.db-wal").write_bytes(b"left by the test")
    assert mod.main(["off"]) == 0
    for name, data in addons["covered"].items():
        assert (addons["plugins"] / name).read_bytes() == data, name
    for name in addons["installed"]:                    # a mod's own files, which an update may have replaced
        assert (addons["plugins"] / name).read_bytes() == b"changed while the test ran", name
    assert not (addons["plugins"] / "RumourEngine/data/RumourEngine-1.db-wal").exists()
    kept = next((addons["tmp"] / "state").rglob("skyrimnet-db-after-*"))
    assert (kept / "RumourEngine/data/RumourEngine-1.db-wal").read_bytes() == b"left by the test"
    assert (kept / "SkyrimNet/config/SkyrimNet.yaml").read_bytes() == b"changed while the test ran"


def test_a_late_change_to_an_add_ons_file_is_held(addons, capsys):
    mod = addons["mod"]
    mod.main(["on"])
    repair_vr_by_hand(addons)
    rumours = addons["plugins"] / "RumourEngine/data/RumourEngine-1.db"
    rumours.write_bytes(b"the player's own play")
    os.utime(rumours, (time.time() + 100000,) * 2)
    assert mod.main(["off"]) == 4
    assert "RumourEngine/data/RumourEngine-1.db" in capsys.readouterr().err
    assert rumours.read_bytes() == b"the player's own play"


def test_a_staged_settings_copy_left_beside_restored_settings_is_cleared(addons):
    guard = _guard(addons)
    record = guard.take(addons["tmp"] / "game", addons["tmp"] / "store", lambda: None)
    settings = addons["plugins"] / "SkyrimNet/config/SkyrimNet.yaml"
    part = settings.with_name(settings.name + guard.PART)
    part.write_bytes(b"staged earlier")
    assert guard.restore(record, addons["tmp"] / "kept", lambda: None)["restored"]
    assert settings.read_bytes() == b"logLevel: info\n" and not part.exists()


def test_a_record_from_before_the_add_ons_were_covered_still_restores(addons):
    guard = _guard(addons)
    record = guard.take(addons["tmp"] / "game", addons["tmp"] / "store", lambda: None)
    del record["more"]
    play(addons)
    assert guard.restore(record, addons["tmp"] / "kept", lambda: None)["changed"] == ["SkyrimNet-111.db"]
    assert files(addons["db"]) == addons["before"]


def test_a_pending_decision_cannot_name_an_add_on_folder_elsewhere(addons, capsys):
    mod = addons["mod"]
    mod.main(["on"])
    repair_vr_by_hand(addons)
    play(addons, late=True)
    mod.main(["off"])
    pending = addons["tmp"] / "state" / "skyrimnet-db-pending.json"
    data = json.loads(pending.read_text(encoding="utf-8"))
    data["record"]["more"][0]["folder"] = str(addons["tmp"] / "elsewhere")
    pending.write_text(json.dumps(data), encoding="utf-8")
    assert mod.main(["off", "--skyrimnet-db", "restore"]) == 2
    assert "names another folder" in capsys.readouterr().err


def test_every_file_put_back_is_named_and_an_edited_settings_file_says_where_its_edit_is(addons, capsys):
    """Anyone can edit a settings file while a test runs; only its version from before the run goes back."""
    mod = addons["mod"]
    mod.main(["on"])
    play(addons)
    (addons["plugins"] / "SkyrimNet/config/SkyrimNet.yaml").write_bytes(b"logLevel: debug\n")
    assert mod.main(["off"]) == 0
    said = capsys.readouterr()
    assert "SkyrimNet-111.db" in said.out
    line = next(line for line in said.err.splitlines() if line.startswith("RESET: "))
    kept = Path(line.rpartition(" is kept at ")[2])
    assert "SkyrimNet/config/SkyrimNet.yaml" in line and kept.read_bytes() == b"logLevel: debug\n"


def test_a_settings_edit_long_after_the_run_is_held_also_while_the_headless_setup_is_in_place(addons, capsys):
    """After a hard kill the setup stays for days. It rules out play, not an edit with a text editor."""
    mod = addons["mod"]
    mod.main(["on"])
    settings = addons["plugins"] / "SkyrimNet/config/SkyrimNet.yaml"
    settings.write_bytes(b"logLevel: mine\n")
    os.utime(settings, (time.time() + 100000,) * 2)
    assert mod.main(["off"]) == 4
    assert "SkyrimNet/config/SkyrimNet.yaml" in capsys.readouterr().err and settings.read_bytes() == b"logLevel: mine\n"


def test_an_add_ons_folder_that_the_test_created_is_emptied(net, capsys):
    mod = net["mod"]
    mod.main(["on"])
    made = net["tmp"] / "game/Data/SKSE/Plugins/RumourEngine/data"
    made.mkdir(parents=True)
    (made / "RumourEngine-1.db").write_bytes(b"rumours of the test")
    assert mod.main(["off"]) == 0
    assert not list(made.iterdir()) and "RumourEngine/data/RumourEngine-1.db" in capsys.readouterr().out


def test_databases_of_a_skyrimnet_that_had_none_before_the_test_are_taken_out(tree):  # noqa: F811
    mod, game = tree["mod"], tree["tmp"] / "game"
    (game / "Data/SKSE/Plugins/SkyrimNet/config").mkdir(parents=True)
    mod.main(["on"])
    data = game.joinpath(*DB)
    data.mkdir()
    (data / "SkyrimNet-111.db").write_bytes(b"memories of the test")
    assert mod.main(["off"]) == 0 and not list(data.iterdir())


def test_what_a_turn_lists_goes_back_to_the_turns_original(addons, tmp_path):
    """At `on` a listed file holds the test's version already. The game then writes to it too, and the turn alone would
    keep what it finds: neither its original nor what the test had put there."""
    guard = _guard(addons)
    memories, rumours = addons["db"] / "SkyrimNet-111.db", addons["plugins"] / "RumourEngine/data/made.db"
    original = tmp_path / "0000.original"
    original.write_bytes(memories.read_bytes())
    memories.write_bytes(b"seeded by the test")
    rumours.write_bytes(b"made by the test")
    record = guard.take(addons["tmp"] / "game", addons["tmp"] / "store", lambda: None,
                        originals={str(memories): original, str(rumours): None})
    memories.write_bytes(b"and the game's scenes")
    result = guard.restore(record, addons["tmp"] / "kept", lambda: None, force=True)
    assert files(addons["db"]) == addons["before"] and not rumours.exists()
    assert result["changed"] == ["SkyrimNet-111.db"] and result["moved_aside"] == ["RumourEngine/data/made.db"]


def test_on_takes_the_originals_of_its_turn(addons, monkeypatch, tmp_path):
    mod, settings = addons["mod"], addons["plugins"] / "SkyrimNet/config/SkyrimNet.yaml"
    original = tmp_path / "0000.original"
    original.write_bytes(settings.read_bytes())
    settings.write_bytes(b"logLevel: of the test\n")
    monkeypatch.setattr(mod, "turn_originals", lambda owner: {str(settings): original})
    assert mod.main(["on"]) == 0 and mod.main(["off"]) == 0
    assert settings.read_bytes() == b"logLevel: info\n"


def test_a_listed_state_file_the_game_wrote_to_is_the_players_again_after_both_restores(tmp_path, monkeypatch):
    import shared_claims as sc
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "claims.json"))
    monkeypatch.setattr(sc, "running_games", lambda: [])
    mod, folder = load(), tmp_path / "game/Data/SKSE/Plugins/IntelEngine"
    folder.mkdir(parents=True), (folder.parent / "SkyrimNet").mkdir()
    listed, made, game = folder / "political_state.json", folder / "new_state.json", tmp_path / "b.yaml"
    listed.write_bytes(b"\x00the player's"), game.write_text("y")
    assert mod.turn_originals("t") == {} == mod.turn_originals(None)
    sc.enqueue("t", "test", os.getpid(), "background", files=[str(listed), str(made)], game_files=[str(game)])
    assert sc.take_turn("t", games=lambda: [])["turn"]
    listed.write_bytes(b"\x00the test's"), made.write_bytes(b"\x00the test's")
    record = mod.skyrimnet_db_guard.take(tmp_path / "game", tmp_path / "store", lambda: None, originals=mod.turn_originals("t"))
    mod.seal_test_files("t")
    listed.write_bytes(b"\x00the test's and the game's")
    mod.skyrimnet_db_guard.restore(record, tmp_path / "kept", lambda: None, force=True)
    assert mod.restore_test_files("t") is True
    assert files(folder) == {"political_state.json": b"\x00the player's"}
    assert mod.turn_originals("t") == {}                        # restored: the files are what they were, for a next run too


def test_a_settings_file_the_run_deleted_is_put_back_and_said(addons, capsys):
    mod = addons["mod"]
    mod.main(["on"])
    settings = addons["plugins"] / "SkyrimNet/config/SkyrimNet.yaml"
    settings.unlink()
    assert mod.main(["off"]) == 0 and settings.read_bytes() == b"logLevel: info\n"
    line = next(line for line in capsys.readouterr().err.splitlines() if line.startswith("RESET: "))
    assert "was gone after the run" in line and "is kept at" not in line
