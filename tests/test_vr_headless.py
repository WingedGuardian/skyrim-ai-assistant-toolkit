"""tools/vr-headless.py against a fake Steam and a fake game folder -- never the real ones.

The promise is that the user's VR setup is never left broken: both files are backed up and verified before the
first change, a failure partway puts them back, `off` restores byte-exact and verifies, and `off` is safe to repeat.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import BASH, REPO

TOOL = REPO / "tools" / "vr-headless.py"
OC_BYTES = b"MZ...OpenComposite runtime..." + b"x" * 64
VALVE_BYTES = b"MZ...Valve Corporation openvr..." + b"y" * 32
SETTINGS = {"steamvr": {"enableHomeApp": False}, "driver_oculus": {"something": 1}}


def load():
    spec = importlib.util.spec_from_file_location("vr_headless", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A Steam folder whose SteamVR lives in a SECOND library (found through libraryfolders.vdf), and a VR game."""
    steam = tmp_path / "Steam"
    (steam / "config").mkdir(parents=True)
    (steam / "steamapps").mkdir()
    lib2 = tmp_path / "Library Two"
    vr = lib2 / "steamapps" / "common" / "SteamVR"
    (vr / "bin" / "win64").mkdir(parents=True)
    (vr / "drivers" / "null" / "bin" / "win64").mkdir(parents=True)
    (vr / "bin" / "win64" / "openvr_api.dll").write_bytes(VALVE_BYTES)
    (vr / "drivers" / "null" / "bin" / "win64" / "driver_null.dll").write_bytes(b"stock null driver")
    (vr / "drivers" / "null" / "bin" / "win64" / "driver_null.dll.sig").write_bytes(b"valve signature of stock")
    (vr / "drivers" / "null" / "driver.vrdrivermanifest").write_bytes(b'{"name": "null"}\n')
    (vr / "drivers" / "null" / "resources" / "settings").mkdir(parents=True)
    (vr / "drivers" / "null" / "resources" / "settings" / "default.vrsettings").write_bytes(b'{"driver_null": {}}\n')
    (vr / "bin" / "win64" / "vrstartup.exe").write_bytes(b"fixture runtime launcher")
    vdf = '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % (
        str(steam).replace("\\", "\\\\"), str(lib2).replace("\\", "\\\\"))
    (steam / "steamapps" / "libraryfolders.vdf").write_text(vdf, encoding="utf-8")
    (steam / "config" / "steamvr.vrsettings").write_text(json.dumps(SETTINGS, indent=3) + "\n", encoding="utf-8")
    game = tmp_path / "game"
    game.mkdir()
    (game / "SkyrimVR.exe").write_bytes(b"")
    (game / "openvr_api.dll").write_bytes(OC_BYTES)
    (game / "sksevr_loader.exe").write_bytes(b"")
    (steam / "steam.exe").write_bytes(b"")
    plugins = game / "Data" / "SKSE" / "Plugins"
    plugins.mkdir(parents=True)
    (plugins / "OpenCompositeInput.dll").write_bytes(b"oc input plugin")
    (plugins / "Unrelated.dll").write_bytes(b"someone else's plugin")
    local = tmp_path / "LocalAppData"
    (local / "SkyrimVR Devkit" / "Actions").mkdir(parents=True)
    (local / "SkyrimVR Devkit" / "Actions" / "controls.txt").write_bytes(b"turn_speed 216\r\nmouse_enabled 1\r\n")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("STEAM_ROOT", str(steam))
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(game))
    monkeypatch.setenv("VR_HEADLESS_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("DEVBENCH_PORT", raising=False)
    monkeypatch.delenv("VR_HEADLESS_MENU_TIMEOUT_S", raising=False)
    mod = load()
    if os.name != "nt":
        pytest.skip("the VR publication backend is qualified on Windows NTFS")
    mod.CLAIM_OWNER = "test-turn"
    monkeypatch.setattr(mod, "pinned_ledger", lambda: tmp_path / "test-queue.json")
    monkeypatch.setattr(mod, "require_held_turn", lambda owner: None)
    import shared_claims
    turn = {"owner": "test-turn", "kind": "process", "pid": 42, "pid_start": "fixture",
            "claimed_at": "test-turn", "reason": "queued launch: modelled headless fixture"}
    ledger = SimpleNamespace(value={slot: turn["owner"] for slot in shared_claims.SLOTS},
                             details=lambda _slot: turn, trusted=lambda: True, save=lambda _now: None)
    real_ledger = shared_claims.Ledger
    monkeypatch.setattr(shared_claims, "Ledger",
                        lambda path: ledger if Path(path) == tmp_path / "test-queue.json" else real_ledger(path))
    monkeypatch.setattr(mod, "refuse_foreign_claims", lambda owner: None)
    monkeypatch.setattr(mod, "touch_claim", lambda owner: None)
    monkeypatch.setattr(mod, "claim_live_test", lambda owner: None)
    # Nothing here may reach the real machine: no process list, desktop, DevBench call or process handle.
    monkeypatch.setattr(mod, "steamvr_running", lambda: False)
    monkeypatch.setattr(mod, "read_processes", lambda: [])
    monkeypatch.setattr(mod, "make_desktop", lambda *a, **k: pytest.fail("a real desktop was requested"))
    monkeypatch.setattr(mod, "devbench_health", lambda port: None)
    monkeypatch.setattr(mod, "devbench_quit", lambda port: pytest.fail("a real quit was requested"))
    monkeypatch.setattr(mod, "process_alive", lambda pid, start: False)
    monkeypatch.setattr(mod, "terminate_verified", lambda pid, start: pytest.fail("a real terminate was requested"))
    monkeypatch.setattr(mod, "parent_pid", lambda pid: None)
    package = tmp_path / "emu-package" / "null"
    monkeypatch.setattr(mod, "EMU_PACKAGE", package)
    fetch = SimpleNamespace(DLL="bin/win64/driver_null.dll", DRIVER_DLL_SHA256=hashlib.sha256(EMU_DLL).hexdigest(),
                            SWAPPED=("bin/win64/driver_null.dll", "driver.vrdrivermanifest",
                                     "resources/settings/default.vrsettings"))
    monkeypatch.setattr(mod, "load_fetch", lambda: fetch)
    null = vr / "drivers" / "null"
    return {"mod": mod, "steam": steam, "game": game, "vr": vr, "tmp": tmp_path, "package": package,
            "settings": steam / "config" / "steamvr.vrsettings", "dll": game / "openvr_api.dll",
            "null": null / "bin" / "win64" / "driver_null.dll", "sig": null / "bin" / "win64" / "driver_null.dll.sig",
            "manifest": null / "driver.vrdrivermanifest", "defaults": null / "resources" / "settings" / "default.vrsettings",
            "controls": local / "SkyrimVR Devkit" / "Actions" / "controls.txt",
            "oc_plugin": plugins / "OpenCompositeInput.dll", "other_plugin": plugins / "Unrelated.dll"}


EMU_DLL = b"MZ official devkit 2.0.1 driver"
WATCHED = ("settings", "dll", "null", "sig", "manifest", "defaults", "controls", "oc_plugin", "other_plugin")


def snapshot(t):
    return {k: t[k].read_bytes() if t[k].exists() else None for k in WATCHED}


def fetch_package(t, dll=EMU_DLL):
    files = {"bin/win64/driver_null.dll": dll, "driver.vrdrivermanifest": b'{"name": "null", "devkit": 1}\n',
             "resources/settings/default.vrsettings": b'{"driver_null": {"serialNumber": "devkit"}}\n'}
    for rel, body in files.items():
        (t["package"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (t["package"] / rel).write_bytes(body)
    return files


def test_on_swaps_opencomposite_and_enables_the_null_driver_then_off_restores_byte_exact(tree):
    before = snapshot(tree)
    assert tree["mod"].main(["on"]) == 0
    assert tree["dll"].read_bytes() == VALVE_BYTES
    assert tree["controls"].read_bytes() == b"turn_speed 216\r\nmouse_enabled 0\r\n"
    s = json.loads(tree["settings"].read_text(encoding="utf-8"))
    assert s["driver_null"]["enable"] is True and s["steamvr"]["forcedDriver"] == "null"
    assert s["steamvr"]["activateMultipleDrivers"] is False and s["driver_oculus"]["enable"] is False
    assert s["power"]["pauseCompositorOnStandby"] is False
    assert tree["mod"].main(["off"]) == 0
    assert snapshot(tree) == before
    assert not (tree["tmp"] / "state" / "state.json").exists()


def test_off_keeps_a_file_that_changed_after_on_before_restoring_over_it(tree, capsys):
    """Independent settings and DLL versions stay live while cleanup restores proven files."""
    before = snapshot(tree)
    assert tree["mod"].main(["on"]) == 0
    tree["settings"].write_bytes(b'{"steamvr": {"x": 1}, "user_change_during_session": true}\n')
    tree["dll"].write_bytes(b"MZ OpenComposite NEWER build installed by user")
    assert tree["mod"].main(["off"]) == 3
    assert tree["dll"].read_bytes() == b"MZ OpenComposite NEWER build installed by user"
    # Review B3: the settings file is SteamVR's own while the run lasts (it rewrites it on start and exit), so it
    # goes back to the original; the version the run left is kept in the journal.
    assert tree["settings"].read_bytes() == before["settings"]
    kept = list((tree["tmp"] / "state").rglob("*.after-run"))
    assert [k.read_bytes() for k in kept] == [b'{"steamvr": {"x": 1}, "user_change_during_session": true}\n']
    assert tree["controls"].read_bytes() == before["controls"]
    assert "publication" in capsys.readouterr().err
    assert tree["mod"].load_state()["test_context"]


def test_on_works_on_a_machine_without_a_ledger_pin(tree, monkeypatch, tmp_path):
    """Review B1: the machine pin is optional. Without one, the queue turn is read from the queue's own ledger."""
    mod = tree["mod"]
    monkeypatch.setattr(mod, "pinned_ledger", lambda: None)
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "test-queue.json"))
    assert mod.main(["on"]) == 0
    assert mod.main(["off"]) == 0


def test_off_restores_after_the_runs_turn_was_lost(tree, monkeypatch):
    """Review B2: a hard-killed run's turn was released (or the owner re-queued): `off` still puts VR back while no
    other owner holds a slot and SteamVR is idle, instead of leaving the headset on the null driver."""
    mod = tree["mod"]
    before = snapshot(tree)
    assert mod.main(["on"]) == 0
    monkeypatch.setattr(mod, "require_context_turn", lambda owner, cold=False: (_ for _ in ()).throw(
        mod.Refused("the VR test needs both slots from the same verified queue turn")))
    assert mod.main(["off"]) == 0
    assert tree["settings"].read_bytes() == before["settings"]
    assert tree["dll"].read_bytes() == before["dll"]


def test_off_restores_after_the_same_owner_took_a_new_turn(tree, monkeypatch):
    """Re-review N5: the owner re-queued, so require_context_turn returns a DIFFERENT turn; `off` still puts VR back."""
    mod = tree["mod"]
    before = snapshot(tree)
    assert mod.main(["on"]) == 0
    monkeypatch.setattr(mod, "require_context_turn", lambda owner, cold=False: {"owner": owner, "claimed_at": "new"})
    assert mod.main(["off"]) == 0
    assert tree["settings"].read_bytes() == before["settings"]


def test_off_after_a_lost_turn_waits_while_another_owner_holds_a_slot(tree, monkeypatch, capsys):
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    headless = tree["settings"].read_bytes()
    monkeypatch.setattr(mod, "require_context_turn", lambda owner, cold=False: (_ for _ in ()).throw(
        mod.Refused("the VR test needs both slots from the same verified queue turn")))
    import shared_claims
    real = shared_claims.Ledger
    monkeypatch.setattr(shared_claims, "Ledger", lambda path: SimpleNamespace(
        value={slot: "another-session" for slot in shared_claims.SLOTS}, details=lambda _s: {}, trusted=lambda: True))
    assert mod.main(["off"]) == 2                                          # refused: nothing changed
    assert "another owner (another-session) holds a slot" in capsys.readouterr().err
    assert tree["settings"].read_bytes() == headless                        # nothing restored under a foreign turn
    monkeypatch.setattr(shared_claims, "Ledger", real)


def test_on_marks_the_turn_restore_pending_before_the_first_change(tree, monkeypatch):
    """Review B2: the mark is made before anything changes, so a hard kill can never let the turn go stale."""
    mod = tree["mod"]
    import shared_claims
    seen = []
    def mark(owner, state_file, path=None, now=None):
        seen.append((owner, Path(state_file).name, tree["settings"].read_bytes()))
        return []
    monkeypatch.setattr(shared_claims, "mark_restore_pending", mark)
    before = tree["settings"].read_bytes()
    assert mod.main(["on"]) == 0
    assert seen == [("test-turn", "state.json", before)]


def test_the_reconfirmed_run_rebinds_its_turn(tree, monkeypatch, tmp_path):
    """Re-review N2: `run` after `--hold` holds the slots already; it takes the turn over for its own process."""
    fresh = load()                                    # the real claim_live_test (the fixture stubs it on `mod`)
    import shared_claims
    calls = []
    monkeypatch.setattr(shared_claims, "rebind_turn", lambda owner, pid, path=None: calls.append((owner, pid)) or [])
    monkeypatch.setattr(fresh, "launch_ledger", lambda *_: (tmp_path / "test-queue.json", True))
    monkeypatch.setattr(fresh, "touch_claim", lambda owner: None)
    assert fresh.claim_live_test("test-turn") is None
    assert calls == [("test-turn", os.getpid())]


def test_off_closes_the_state_file_by_renaming_it_never_deleting(tree):
    """Review L5 F4: state.json was written by an earlier run (`on`), so it is not same-run scratch."""
    assert tree["mod"].main(["on"]) == 0
    record = (tree["tmp"] / "state" / "state.json").read_text(encoding="utf-8")
    assert tree["mod"].main(["off"]) == 0
    closed = list((tree["tmp"] / "state").glob("state-closed-*.json"))
    assert len(closed) == 1 and json.loads(closed[0].read_text(encoding="utf-8"))["since"] == json.loads(record)["since"]
    assert tree["mod"].main(["off"]) == 0                     # a closed record is never read as an open one


def test_off_is_safe_to_repeat_and_with_nothing_recorded(tree, capsys):
    assert tree["mod"].main(["off"]) == 0
    assert "nothing to restore" in capsys.readouterr().out
    tree["mod"].main(["on"])
    assert tree["mod"].main(["off"]) == 0
    assert tree["mod"].main(["off"]) == 0


def test_a_valve_dll_is_left_alone(tree):
    tree["dll"].write_bytes(b"MZ an old Valve openvr_api build")
    assert tree["mod"].main(["on"]) == 0
    assert tree["dll"].read_bytes() == b"MZ an old Valve openvr_api build"


def test_backups_are_taken_and_recorded_before_the_first_change(tree, monkeypatch):
    mod = tree["mod"]
    seen = {}
    from modding_harness.test_context import Journal
    real = Journal.publish

    def spy(journal, dst, data, backend, baseline):
        if dst == tree["settings"]:
            st = json.loads((tree["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))
            seen["files"] = [(e["path"], open(e["backup"], "rb").read()) for e in st["files"]]
        return real(journal, dst, data, backend, baseline)

    monkeypatch.setattr(Journal, "publish", spy)
    assert mod.main(["on"]) == 0
    assert dict(seen["files"])[str(tree["dll"])] == OC_BYTES
    assert dict(seen["files"])[str(tree["controls"])] == b"turn_speed 216\r\nmouse_enabled 1\r\n"
    entry = next(e for e in mod.load_state()["files"] if e["path"] == str(tree["controls"]))
    assert entry["applied_sha256"] == mod.sha(tree["controls"])


def test_a_failure_midway_restores_both_files(tree, monkeypatch, capsys):
    """The dll swap fails after the settings were already rewritten: both must come back, verified."""
    mod = tree["mod"]
    before = snapshot(tree)

    from modding_harness.test_context import Journal
    real = Journal.publish

    calls = []

    def failing(journal, dst, data, backend, baseline):
        # The DLL swap (the last publication) fails after the settings were rewritten: failing the first one proved
        # nothing (there was nothing to undo), and the restore twin survived (4.5.0 CI).
        calls.append(dst)
        if dst == tree["dll"]:
            assert tree["settings"].read_bytes() != before["settings"], "the settings were not rewritten first"
            raise OSError("the file is in use")
        return real(journal, dst, data, backend, baseline)

    monkeypatch.setattr(Journal, "publish", failing)
    rc = mod.main(["on"])
    err = capsys.readouterr().err
    assert rc == 2 and "every file was restored and verified" in err, err
    assert len(calls) >= 2 and calls[-1] == tree["dll"], calls
    assert snapshot(tree) == before
    assert not (tree["tmp"] / "state" / "state.json").exists()


def test_off_refuses_a_backup_that_does_not_verify_and_keeps_the_state(tree, capsys):
    mod = tree["mod"]
    mod.main(["on"])
    st = json.loads((tree["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))
    dll_backup = next(e["backup"] for e in st["files"] if e["path"] == str(tree["dll"]))
    open(dll_backup, "wb").write(b"tampered")
    assert mod.main(["off"]) == 3
    assert "retained original failed verification" in capsys.readouterr().err
    assert (tree["tmp"] / "state" / "state.json").exists(), "the record of what to restore was thrown away"
    assert tree["dll"].read_bytes() == VALVE_BYTES, "a bad backup must not be copied over the live file"


def test_off_after_a_crash_between_backup_and_change_restores(tree):
    """A state file left at "backed-up" (the tool died after the first change): `off` restores from the backups."""
    mod = tree["mod"]
    before = snapshot(tree)
    mod.main(["on"])
    st = json.loads((tree["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))
    st["mode"] = "backed-up"
    (tree["tmp"] / "state" / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert mod.main(["on"]) == 2, "an unfinished run must be cleared with off first"
    assert mod.main(["off"]) == 0
    assert snapshot(tree) == before


def test_se_and_ae_are_refused(tree, capsys):
    (tree["game"] / "SkyrimVR.exe").unlink()
    (tree["game"] / "SkyrimSE.exe").write_bytes(b"")
    before = snapshot(tree)
    assert tree["mod"].main(["on"]) == 2
    assert "Skyrim VR only" in capsys.readouterr().err
    assert snapshot(tree) == before


def test_steamvr_running_is_refused_unless_forced(tree, monkeypatch):
    monkeypatch.setattr(tree["mod"], "steamvr_running", lambda: True)
    assert tree["mod"].main(["on"]) == 2
    assert tree["dll"].read_bytes() == OC_BYTES
    assert tree["mod"].main(["on", "--force"]) == 2


def test_steam_is_found_through_the_registry(tree, monkeypatch):
    monkeypatch.delenv("STEAM_ROOT")
    monkeypatch.setattr(tree["mod"], "registry_steam_paths", lambda: [str(tree["tmp"] / "nowhere"), str(tree["steam"])])
    assert tree["mod"].steam_root() == tree["steam"]
    assert tree["mod"].steamvr_folder(tree["steam"]) == tree["vr"]


def test_emu_needs_a_fetch_swaps_the_driver_and_is_restored_by_off(tree, capsys):
    mod = tree["mod"]
    before = snapshot(tree)
    mod.main(["on"])
    assert mod.main(["emu", "on"]) == 2 and "not fetched" in capsys.readouterr().err
    files = fetch_package(tree)
    assert mod.main(["emu", "on"]) == 0
    assert tree["null"].read_bytes() == EMU_DLL
    assert tree["manifest"].read_bytes() == files["driver.vrdrivermanifest"]
    assert tree["defaults"].read_bytes() == files["resources/settings/default.vrsettings"]
    assert not tree["sig"].exists(), "Valve's signature of the stock DLL must be out of play"
    assert [p.read_bytes() for p in (tree["tmp"] / "state").glob("test-context-runs/*/*.parked")] == [
        before["sig"]]
    assert tree["controls"].read_bytes() == b"turn_speed 216\r\nmouse_enabled 0\r\n"
    assert mod.main(["off"]) == 0
    assert snapshot(tree) == before


def test_a_steamvr_update_during_the_session_is_kept_not_downgraded(tree, capsys):
    """4.3.2: SteamVR updates itself while Steam is open (background sessions need it open), replacing the swapped-in
    driver and writing a new signature. `off` keeps those newer stock files, restores everything else, and FINISHES:
    the session closes instead of holding the turn on a clash with SteamVR's own files (4.5.0, user 2026-12-10)."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    stock_manifest = tree["manifest"].read_bytes()
    _steamvr_build(tree, "27046144")
    assert mod.main(["emu", "on"]) == 0
    tree["null"].write_bytes(b"stock null driver, newer build")       # what the update wrote
    tree["sig"].write_bytes(b"signature of the newer build")
    _steamvr_build(tree, "27046145")
    assert mod.main(["off"]) == 0
    assert tree["null"].read_bytes() == b"stock null driver, newer build"
    assert tree["sig"].read_bytes() == b"signature of the newer build"
    assert tree["manifest"].read_bytes() == stock_manifest, "a file the update did not touch goes back to stock"
    out = capsys.readouterr().out
    assert "kept SteamVR's own update of" in out
    assert "of SteamVR's own updated file(s) kept" in out, "the summary must not claim every file was restored"
    assert tree["dll"].read_bytes() == OC_BYTES, "the rest of the install is restored as before"
    assert mod.load_state() is None, "the session must close, not hold the turn"


def test_a_torn_restore_is_never_kept_as_steamvrs_update(tree):
    """An earlier `off` was cut off while writing the driver back (the journal's restore-from record exists) and the
    build then moved: the half-written file is not SteamVR's update, so `off` fails and keeps the state (review H1)."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    _steamvr_build(tree, "27046144")
    assert mod.main(["emu", "on"]) == 0
    tree["null"].write_bytes(b"half of the stock driver")
    context = mod.open_context(mod.load_state(), "emu_context")
    context.journal.entry(Path(tree["null"]), "restore-from").write_bytes(EMU_DLL)
    _steamvr_build(tree, "27046145")
    assert mod.main(["off"]) == 3
    assert mod.load_state() is not None


def test_a_clash_on_the_tests_own_driver_is_not_steamvrs_update(tree, monkeypatch):
    """SteamVR's build moved, but the driver file still holds the test's emulator DLL and its restore fails for another
    reason (a locked file): that is no update to keep, so `off` fails and keeps the state."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    _steamvr_build(tree, "1")
    assert mod.main(["emu", "on"]) == 0
    assert tree["null"].read_bytes() == EMU_DLL
    _steamvr_build(tree, "2")
    from modding_harness.test_context import Journal
    real = Journal.restore_one

    def locked(journal, target, *a, **k):
        if Path(target) == Path(tree["null"]):
            raise OSError("the file is in use")
        return real(journal, target, *a, **k)
    monkeypatch.setattr(Journal, "restore_one", locked)
    assert mod.main(["off"]) == 3
    assert mod.load_state() is not None


def test_a_changed_null_driver_without_a_steamvr_update_still_fails(tree, capsys):
    """Same change to the driver, but SteamVR's build id did not move: no evidence of an update, so the clash stays a
    failed restore and the state is kept (release review of f3ae63a: a changed file alone is no evidence)."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    _steamvr_build(tree, "27046144")
    assert mod.main(["emu", "on"]) == 0
    tree["null"].write_bytes(b"something else wrote this")
    assert mod.main(["off"]) == 3
    assert tree["null"].read_bytes() == b"something else wrote this"
    assert mod.load_state() is not None


def _steamvr_build(tree, build):
    (tree["vr"].parents[1] / "appmanifest_250820.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"250820"\n\t"buildid"\t\t"' + build + '"\n}\n', encoding="utf-8")


@pytest.mark.parametrize("after", ["2", "1", None])
def test_legacy_recovery_recognizes_only_verified_steamvr_updates(tree, after):
    mod = tree["mod"]
    old = hashlib.sha256(b"old bytes").hexdigest()
    applied = hashlib.sha256(b"temporary bytes").hexdigest()
    def entry(key, **fields):
        return {"path": str(tree[key]), "backup": str(tree["tmp"] / (key + ".original")),
                "sha256": old, **fields}
    emu = [entry("null", applied_sha256=applied), entry("sig", set_aside=True),
           entry("manifest"), entry("controls", controls=True, applied_sha256=applied)]
    ordinary = [entry("dll", applied_sha256=applied)]
    if after is not None:
        _steamvr_build(tree, after)
    updated = mod.steamvr_updated({"emu_steamvr_build": "1", "emu": emu, "files": ordinary})
    assert updated == (frozenset(row["path"] for row in emu[:3]) if after == "2" else frozenset())
    before = snapshot(tree)
    conflicts = mod.restore_entries(emu + ordinary, updated)
    expected = emu[2:] + ordinary if after == "2" else emu + ordinary
    assert {row["path"] for row in expected} == {
        row["path"] for row in emu + ordinary if any(msg.startswith(row["path"] + ":") for msg in conflicts)}
    assert snapshot(tree) == before


@pytest.mark.parametrize("build_after", ["27046144", None])
def test_a_changed_null_driver_without_a_steamvr_update_goes_back_to_stock(tree, build_after):
    """A third version stays live even when SteamVR's version gives no attribution."""
    mod = tree["mod"]
    before = snapshot(tree)
    mod.main(["on"])
    fetch_package(tree)
    _steamvr_build(tree, "27046144")
    assert mod.main(["emu", "on"]) == 0
    tree["null"].write_bytes(b"some other driver build")
    tree["sig"].write_bytes(b"some signature")
    if build_after is None:
        (tree["vr"].parents[1] / "appmanifest_250820.acf").unlink()
    else:
        _steamvr_build(tree, build_after)
    assert mod.main(["off"]) == 3
    assert tree["null"].read_bytes() == b"some other driver build"
    assert tree["sig"].read_bytes() == b"some signature"
    assert tree["dll"].read_bytes() == before["dll"]


def test_an_unverified_swap_goes_back_to_stock_even_after_an_update(tree):
    """An interrupted publication cannot authorize writing back the older bytes."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    _steamvr_build(tree, "1")
    assert mod.main(["emu", "on"]) == 0
    st = mod.load_state()
    context = mod.open_context(st, "emu_context")
    context.journal.entry(tree["null"], "publication").unlink()
    tree["null"].write_bytes(b"half-written swap")
    _steamvr_build(tree, "2")
    assert mod.main(["off"]) == 3
    assert tree["null"].read_bytes() == b"half-written swap"


def test_a_file_changed_outside_steamvrs_driver_is_still_restored_after_an_update(tree):
    """Only the emulator-swapped null-driver files: the game's openvr_api.dll goes back even when SteamVR updated."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    _steamvr_build(tree, "1")
    assert mod.main(["emu", "on"]) == 0
    tree["dll"].write_bytes(b"something else wrote this")
    _steamvr_build(tree, "2")
    assert mod.main(["off"]) == 3
    assert tree["dll"].read_bytes() == b"something else wrote this"


def test_a_file_changed_outside_steamvrs_driver_is_still_restored(tree):
    """The control: only SteamVR's own null-driver files are kept; the game's openvr_api.dll goes back as before."""
    mod = tree["mod"]
    mod.main(["on"])
    tree["dll"].write_bytes(b"something else wrote this")
    assert mod.main(["off"]) == 3
    assert tree["dll"].read_bytes() == b"something else wrote this"


def test_emu_refuses_a_package_that_is_not_the_pinned_build(tree, capsys):
    """Twin vr-headless-emu-pin-unchecked: a fetched DLL that does not hash to the pin is never swapped in."""
    mod = tree["mod"]
    before = snapshot(tree)
    mod.main(["on"])
    fetch_package(tree, dll=b"MZ something else")
    assert mod.main(["emu", "on"]) == 2 and "not the pinned" in capsys.readouterr().err
    assert tree["null"].read_bytes() == b"stock null driver"
    assert mod.main(["off"]) == 0 and snapshot(tree) == before


def test_emu_refuses_while_steam_or_steamvr_runs(tree, monkeypatch, capsys):
    """Twin vr-headless-emu-ignores-steam: Steam and SteamVR hold the driver files; swapping under them fails."""
    mod = tree["mod"]
    mod.main(["on"])
    fetch_package(tree)
    monkeypatch.setattr(mod, "read_processes", lambda: [{"Id": 1, "ProcessName": "steam"}])
    assert mod.main(["emu", "on"]) == 2 and "close Steam and SteamVR first" in capsys.readouterr().err
    assert tree["null"].read_bytes() == b"stock null driver" and not mod.load_state().get("emu")


def test_failed_emulator_swap_and_restore_retain_recovery_for_retry(tree, monkeypatch, capsys):
    mod = tree["mod"]
    before = snapshot(tree)
    assert mod.main(["on"]) == 0
    fetch_package(tree)
    from modding_harness.test_context import Journal
    real = Journal.publish
    def broken_swap_and_restore(journal, dst, data, backend, baseline):
        result = real(journal, dst, data, backend, baseline)
        if dst == tree["null"]:
            dst.write_bytes(b"failed swap")
            raise PermissionError("temporarily held")
        return result
    monkeypatch.setattr(Journal, "publish", broken_swap_and_restore)
    assert mod.main(["emu", "on"]) == 3
    assert "recovery is incomplete" in capsys.readouterr().err
    state = mod.load_state()
    assert state["emu"][0]["path"] == str(tree["null"])
    assert mod.main(["emu", "on"]) == 2
    assert "recovery" in capsys.readouterr().err
    assert mod.main(["off"]) == 3 and mod.load_state()["emu"]
    monkeypatch.setattr(Journal, "publish", real)
    tree["null"].write_bytes(before["null"])
    assert mod.main(["off"]) == 0
    assert snapshot(tree) == before and mod.load_state() is None


def test_bad_usage_is_exit_2(tree):
    for args in (["sideways"], ["on", "--bogus"], ["emu"], ["emu", "maybe"], ["run"], ["run", "--desktop"],
                 ["run", "--desktop", "elsewhere"], ["launch", "--desktop", "current", "--park"],
                 ["on", "--park", "--park"]):
        assert tree["mod"].main(args) == 2, args


def test_no_driver_binary_or_upstream_source_is_tracked():
    r = subprocess.run(["git", "-C", str(REPO), "ls-files", "tools/vr-emu-driver"], capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        pytest.skip("COULD NOT CHECK: not a git work tree")
    tracked = sorted(r.stdout.split())
    allowed = {"tools/vr-emu-driver/README.md", "tools/vr-emu-driver/fetch.py", "tools/vr-emu-driver/UPSTREAM-LICENSE.txt"}
    assert set(tracked) <= allowed and "tools/vr-emu-driver/fetch.py" in tracked, tracked


def test_the_shell_wrapper_runs_the_tool():
    r = subprocess.run([BASH, str(REPO / "tools" / "vr-headless.sh"), "sideways"], capture_output=True, text=True,
                       timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 2 and "usage" in r.stderr, r.stdout + r.stderr


# =========================================================================== the managed lifecycle
# A fake machine: processes, the private desktop, DevBench, process handles and the clock are all simulated.
# Nothing below starts Steam, SteamVR, the game, a desktop or a real process query.

class Clock:
    def __init__(self, world):
        self.now, self.world = 0.0, world

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.world.tick()

    def __getattr__(self, name):          # time.time() etc. for anything else
        import time
        return getattr(time, name)


def proc(pid, name, path="C:/fake/{}.exe", start="2026-10-25T10:00:00.0000000Z"):
    return {"Id": pid, "ProcessName": name, "Path": path.format(name), "StartTime": start}


class World:
    """The simulated machine. `events` are (time, callable) applied as the clock passes them."""

    def __init__(self, t, steam_open=True, isolated=True, room=None):
        self.t, self.isolated, self.room = t, isolated, room
        self.procs = [proc(10, "steam"), proc(13, "steamwebhelper")] if steam_open else []
        self.health = None
        self.events = []
        self.reads = 0
        self.drop_window = None           # (from, to): snapshots then omit the still-running game
        self.failed_reads = set()         # read numbers that fail outright
        self.quits, self.terminated, self.started = [], [], []
        self.frame_advances = True
        self.lifecycle = "dataLoaded"
        self.main_thread_runs = True      # a task queued on the main thread runs (False: a stalled game)
        self.probes = []
        self.desktop_closed = 0
        self.private_windows = True
        self.roots = []
        self.roots_visible = True
        self.steam_handoff = False
        self.launch_exit = "2026-10-25T10:00:05Z"
        self.clock = Clock(self)

    def tick(self):
        for when, fn in list(self.events):
            if self.clock.now >= when:
                self.events.remove((when, fn))
                fn()
        if self.health and self.frame_advances:
            self.health["frame"] += 90

    def game(self):
        return next((p for p in self.procs if p["ProcessName"] == "SkyrimVR"), None)

    def read(self):
        self.reads += 1
        if self.reads in self.failed_reads:
            raise self.t["mod"].ProcessReadError("fixture: enumeration failed")
        dropping = self.drop_window and self.drop_window[0] <= self.clock.now <= self.drop_window[1]
        return [dict(p) for p in self.procs if not (dropping and p["ProcessName"] == "SkyrimVR")]

    def game_exits(self):
        self.procs = [p for p in self.procs if p["ProcessName"] not in ("SkyrimVR", "sksevr_loader")]
        self.health = None

    # --- the fakes the tool calls
    def devbench_health(self, port):
        if not self.health:
            return None
        return dict(self.health, lastLifecycle=self.lifecycle)

    def devbench_probe(self, port):
        """The main-thread task probe: answered, stalled (504 / no answer in time) or nothing listening."""
        self.probes.append(self.clock.now)
        if not self.health:
            return "absent"
        if self.main_thread_runs:
            return "ran"
        self.health["pendingTasks"] = self.health.get("pendingTasks", 0) + 1
        return "stalled"

    def devbench_quit(self, port):
        self.quits.append(self.clock.now)
        self.events.append((self.clock.now + 3, self.game_exits))
        return {"ok": True}

    def process_alive(self, pid, start):
        return any(p["Id"] == pid and p["StartTime"] == start for p in self.procs)

    def terminate_verified(self, pid, start):
        assert self.process_alive(pid, start), "terminated a process that is not the recorded generation"
        self.terminated.append(pid)
        self.procs = [p for p in self.procs if p["Id"] != pid]
        if self.health and self.health.get("pid") == pid:
            self.health = None            # DevBench runs inside the game: it ends with it

    def make_desktop(self, kind, name=None):
        world = self

        class Desktop:
            def __init__(self):
                self.name = "Default" if kind == "current" else "SkyrimVRHeadless_fixture"

            def start(self, command, cwd):
                exe = Path(command[0]).name
                world.started.append(exe)
                root_id = 90 if exe in ("vrstartup.exe", "steam.exe") else 91
                root = proc(root_id, Path(exe).stem, str(command[0]))
                world.roots.append(root)
                child = {"pid": root_id, "executable": root["Path"], "start_time": root["StartTime"]}
                if exe in ("vrstartup.exe", "steam.exe"):
                    world.procs.append(proc(11, "vrserver", str(world.t["vr"] / "bin" / "win64" / "vrserver.exe"),
                                            "2026-10-25T10:00:01Z" if world.steam_handoff else "2026-10-25T10:00:00Z"))
                    if world.room:
                        world.procs.append(world.room)
                    return root_id, child
                world.procs.append(proc(12, "SkyrimVR", str(world.t["game"] / "SkyrimVR.exe")))
                world.health = {"ok": True, "pid": 12, "frame": 0}
                return root_id, child

            def launch_lifetime(self, pid):
                root = next(p for p in world.roots if p["Id"] == pid)
                return {"pid": pid, "executable": root["Path"], "start_time": root["StartTime"],
                        "exit_time": world.launch_exit, "observed_until": "2026-10-25T10:01:00Z"}

            def process_on_desktop(self, pid, *, allow_ancestry_only=False):
                return True       # independent thread and window observations: neither proves the other

            def boundary(self, pids):
                visible = [] if world.isolated else [p for p in pids if p == 11]
                private = list(pids) if world.private_windows else [p for p in pids if p != 14]
                return {"isolated": not visible, "private_window_pids": private, "shared_desktop_window_pids": visible}

            def close(self):
                world.desktop_closed += 1
        return Desktop()


@pytest.fixture
def world(tree, monkeypatch):
    w = World(tree)
    mod = tree["mod"]
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "time", w.clock)
    for name in ("devbench_health", "devbench_quit", "devbench_probe", "process_alive", "terminate_verified", "make_desktop"):
        monkeypatch.setattr(mod, name, getattr(w, name))
    monkeypatch.setattr(mod, "read_processes", w.read)
    def census():
        roots = w.roots if w.roots_visible else []
        return [dict(p, ParentId=(0 if p in roots or p["ProcessName"] in mod.STEAM_NAMES else
                                  91 if p["ProcessName"] == "SkyrimVR" else
                                  10 if w.steam_handoff else 90)) for p in w.procs + roots]
    monkeypatch.setattr(mod, "read_process_tree", census)
    return w


GAME = proc(12, "SkyrimVR", "C:/game/SkyrimVR.exe")


def watch_reads(world, mod, present, alive=None):
    """Script the process list read by read (True = the game is listed). `alive` stubs both second opinions;
    None keeps the real ones (DevBench and the process handle, both faked by the world)."""
    script = iter(present)

    def read():
        world.reads += 1
        try:
            listed = next(script)
        except StopIteration:
            raise AssertionError("the watcher kept reading past its script")
        if listed == "fail":
            raise mod.ProcessReadError("fixture")
        return [dict(GAME)] if listed else []
    mod.read_processes = read
    if alive is not None:
        mod.still_alive = lambda game, port: alive


def test_one_missed_process_read_is_never_an_exit(tree, world):
    """The recorded defect: one incomplete snapshot ended `run` and quit a still-loading game. Twin
    vr-headless-exit-on-one-miss."""
    mod = tree["mod"]
    watch_reads(world, mod, [False, True, True, False, True] + [True] * 10, alive=False)
    assert mod.wait_until_exited([GAME], 8921, deadline=8) is False


def test_seeing_the_game_resets_the_miss_count(tree, world):
    """Twin vr-headless-exit-no-reset-on-sight: alternating snapshots are a running game, not an exit."""
    mod = tree["mod"]
    watch_reads(world, mod, [False, True] * 10, alive=False)
    assert mod.wait_until_exited([GAME], 8921, deadline=15) is False


def test_three_quick_misses_still_need_the_time_window(tree, world):
    """Twin vr-headless-exit-no-window: three misses one second apart are not five seconds of absence."""
    mod = tree["mod"]
    watch_reads(world, mod, [False] * 6, alive=False)
    assert mod.wait_until_exited([GAME], 8921) is True
    assert world.reads == 6 and world.clock.now >= mod.EXIT_WINDOW


def test_a_long_window_with_too_few_misses_is_not_an_exit(tree, world):
    """Twin vr-headless-exit-no-miss-count: two misses ten seconds apart are two reads, not three."""
    mod = tree["mod"]
    watch_reads(world, mod, [False, False, False], alive=False)
    watch = mod.ExitWatch([GAME], 8921)
    assert watch.gone() is False
    world.clock.now = 10
    assert watch.gone() is False
    assert watch.gone() is True


def test_devbench_naming_the_pid_overrules_the_process_list(tree, world, monkeypatch):
    """Twin vr-headless-exit-ignores-devbench."""
    mod = tree["mod"]
    watch_reads(world, mod, [False] * 40)
    world.health = {"ok": True, "pid": 12, "frame": 5}
    monkeypatch.setattr(mod, "process_alive", lambda pid, start: False)
    assert mod.wait_until_exited([GAME], 8921, deadline=20) is False


def test_the_live_process_handle_overrules_the_process_list(tree, world, monkeypatch):
    """Twin vr-headless-exit-ignores-handle: DevBench silent (loading), but the PID's generation still runs."""
    mod = tree["mod"]
    watch_reads(world, mod, [False] * 40)
    world.health = None
    monkeypatch.setattr(mod, "process_alive", lambda pid, start: (pid, start) == (12, GAME["StartTime"]))
    assert mod.wait_until_exited([GAME], 8921, deadline=20) is False


def test_an_unreadable_process_list_is_not_a_miss(tree, world):
    """Twin vr-headless-exit-unknown-is-absent: a failed enumeration is unknown, never 'gone'."""
    mod = tree["mod"]
    watch_reads(world, mod, ["fail"] * 20, alive=False)
    assert mod.wait_until_exited([GAME], 8921, deadline=15) is False


def test_a_reappearing_game_restarts_the_count(tree, world):
    mod = tree["mod"]
    watch_reads(world, mod, [False, False, False, False, False, True] + [False] * 6, alive=False)
    assert mod.wait_until_exited([GAME], 8921) is True
    assert world.reads == 12


def launch_session(tree, world, desktop="background"):
    mod = tree["mod"]
    assert mod.main(["on", "--park"]) == 0
    return mod.cmd_launch(desktop)


def test_background_launch_uses_the_open_steam_client_and_owns_only_vr_processes(tree, world):
    result = launch_session(tree, world)
    st = tree["mod"].load_state()
    assert result["started"] and st["session"]["desktop_mode"] == "background"
    assert world.started == ["vrstartup.exe", "sksevr_loader.exe"]
    assert sorted(p["ProcessName"] for p in st["session"]["processes"]) == ["SkyrimVR", "vrserver"]
    assert len(st["session"]["preexisting_steam"]) == 2 and world.desktop_closed == 1


def test_current_desktop_launch_asks_steam_for_steamvr(tree, world):
    launch_session(tree, world, desktop="current")
    assert world.started == ["steam.exe", "sksevr_loader.exe"]


def test_background_launch_needs_the_users_steam_client_open(tree, world, capsys):
    """Twin vr-headless-background-without-steam: the private desktop never gets a Steam client of its own."""
    world.procs = []
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    assert mod.main(["launch", "--desktop", "background"]) == 2
    assert "open Steam normally" in capsys.readouterr().err and world.started == []


def test_launch_refuses_while_a_game_or_steamvr_runs(tree, world, capsys):
    """Twin vr-headless-launch-over-running-vr."""
    world.procs.append(proc(40, "vrserver"))
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    assert mod.main(["launch", "--desktop", "current"]) == 2
    assert "close the game and SteamVR" in capsys.readouterr().err and world.started == []


def test_a_window_on_the_users_desktop_stops_the_launch_before_the_game(tree, world):
    """Twin vr-headless-escape-ignored."""
    world.isolated = False
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    with pytest.raises(mod.Refused, match="escaped onto your desktop"):
        mod.cmd_launch("background")
    assert "sksevr_loader.exe" not in world.started and world.desktop_closed == 1


def room(tree):
    return proc(14, "steamvr_room_setup", str(tree["vr"] / "tools" / "steamvr_room_setup" / "win64" /
                                             "steamvr_room_setup.exe"))


def test_room_setup_with_an_unproved_window_never_launches_the_game(tree, world):
    """Twin vr-headless-room-setup-unproved: no private-window proof within 25 s = no game, nothing terminated."""
    world.room, world.private_windows = room(tree), False
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    with pytest.raises(mod.Refused, match="not proved within 25 s"):
        mod.cmd_launch("background")
    assert "sksevr_loader.exe" not in world.started and world.terminated == []


def test_room_setup_at_the_wrong_path_is_refused(tree, world):
    world.room = proc(14, "steamvr_room_setup", "C:/elsewhere/steamvr_room_setup.exe")
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    with pytest.raises(mod.Refused, match="unproved"):
        mod.cmd_launch("background")
    assert world.terminated == [] and "sksevr_loader.exe" not in world.started


def test_proved_room_setup_is_stopped_then_the_game_launches(tree, world):
    world.room = room(tree)
    launch_session(tree, world)
    assert world.terminated == [14] and world.started[-1] == "sksevr_loader.exe"


def test_stop_quits_a_ready_game_stops_owned_helpers_leaves_steam_and_restores(tree, world):
    before = snapshot(tree)
    launch_session(tree, world)
    mod = tree["mod"]
    assert mod.main(["stop"]) == 0
    assert len(world.quits) == 1 and world.terminated == [11]
    assert sorted(p["ProcessName"] for p in world.procs) == ["steam", "steamwebhelper"]
    assert snapshot(tree) == before and mod.load_state() is None


def test_stop_never_quits_a_game_whose_frame_counter_is_frozen(tree, world, capsys):
    """Twin vr-headless-quit-while-frozen: a frozen counter is loading, paused or a console (DevBench semantics)."""
    launch_session(tree, world)
    world.frame_advances = False
    mod = tree["mod"]
    assert mod.main(["stop"]) == 2
    assert "not ready for an orderly exit" in capsys.readouterr().err
    assert world.quits == [] and mod.load_state()["session"], "the session must be kept, nothing restored"
    assert tree["dll"].read_bytes() == VALVE_BYTES


def test_stop_never_quits_a_game_that_is_loading_a_save(tree, world, capsys):
    """Twin vr-headless-quit-while-loading: frames may tick, but preLoadGame is a load in progress."""
    launch_session(tree, world)
    world.lifecycle = "preLoadGame"
    mod = tree["mod"]
    assert mod.main(["stop"]) == 2 and world.quits == []


def test_stop_needs_devbench_to_name_the_owned_pid(tree, world):
    """Twin vr-headless-quit-any-pid: DevBench answering for some other process is not this game."""
    launch_session(tree, world)
    world.health["pid"] = 999
    mod = tree["mod"]
    assert mod.main(["stop"]) == 2 and world.quits == []


def test_stop_refuses_an_unowned_game_and_sends_nothing(tree, world, capsys):
    """Twin vr-headless-stop-unowned-game."""
    launch_session(tree, world)
    world.procs = [p for p in world.procs if p["ProcessName"] != "SkyrimVR"] + [
        proc(12, "SkyrimVR", "C:/other/SkyrimVR.exe", start="2026-10-25T11:00:00.0000000Z")]
    mod = tree["mod"]
    assert mod.main(["stop"]) == 2
    assert "did not start" in capsys.readouterr().err and world.quits == [] and world.terminated == []


def test_stop_waits_for_a_game_that_exits_by_itself(tree, world):
    launch_session(tree, world)
    world.frame_advances = False
    world.events.append((world.clock.now + 10, world.game_exits))
    mod = tree["mod"]
    assert mod.main(["stop"]) == 0 and world.quits == [] and mod.load_state() is None


def hang(world, last_task=4000):
    """The recorded case: the game deadlocked (on a loading screen); its frame and task counters stop."""
    world.frame_advances = False
    world.main_thread_runs = False
    world.health.update(frame=4012, lastTaskFrame=last_task, pendingTasks=0)


def closed_state(tree):
    closed = sorted((tree["tmp"] / "state").glob("state-closed-*.json"))
    return json.loads(closed[-1].read_text(encoding="utf-8"))


def test_force_hung_ends_a_provably_hung_owned_game_then_restores(tree, world):
    before = snapshot(tree)
    launch_session(tree, world)
    hang(world)
    mod = tree["mod"]
    assert mod.main(["stop", "--force-hung"]) == 0
    assert world.quits == [], "a hung game cannot take the quit command; none may be sent"
    assert world.terminated[0] == 12 and 11 in world.terminated, "the game first, then its owned helpers"
    assert snapshot(tree) == before and mod.load_state() is None
    forced = closed_state(tree)["session"]["forced_stop"]
    assert forced["game"]["Id"] == 12 and set(forced["probes"]) == {"stalled"}
    assert len(forced["samples"]) >= 2 and all(x["pid"] == 12 for x in forced["samples"])
    assert len(world.probes) == len(forced["samples"]), "a fresh main-thread task on every reading"


def test_force_hung_records_the_evidence_before_ending_the_game(tree, world):
    """Twin vr-headless-force-evidence-after-kill: the readings must survive even if ending the game goes wrong."""
    launch_session(tree, world)
    hang(world)
    mod = tree["mod"]
    real = world.terminate_verified

    def terminate(pid, start):
        if pid == 12:
            assert (mod.load_state()["session"].get("forced_stop") or {}).get("samples"), "evidence not recorded first"
        return real(pid, start)
    mod.terminate_verified = terminate
    assert mod.main(["stop", "--force-hung"]) == 0


def without_devbench(world, mod):
    real_start = world.make_desktop

    def no_devbench(kind, name=None):
        d = real_start(kind, name)
        start = d.start

        def start_without_health(command, cwd):
            r = start(command, cwd)
            world.health = None                         # the game never answers DevBench
            return r
        d.start = start_without_health
        return d
    mod.make_desktop = no_devbench


def _menu_after(world, mod, monkeypatch, seconds):
    """DevBench answers only once the game has been starting for SECONDS."""
    health, first = mod.devbench_health, []

    def late(port):
        first.append(world.clock.now)
        return health(port) if world.clock.now - first[0] >= seconds else None
    monkeypatch.setattr(mod, "devbench_health", late)


@pytest.mark.parametrize("setting, menu_at, reached", [(None, 250, True), (None, 320, False), ("600", 375, True), ("60", 90, False)])
def test_the_wait_for_the_main_menu_fits_a_slow_start(tree, world, monkeypatch, capsys, setting, menu_at, reached):
    """A large load order needed 375 s on 2026-12-28; the wait was a fixed 180 s."""
    mod = tree["mod"]
    if setting:
        monkeypatch.setenv("VR_HEADLESS_MENU_TIMEOUT_S", setting)
    assert mod.main(["on"]) == 0
    _menu_after(world, mod, monkeypatch, menu_at)
    if reached:
        assert mod.cmd_launch("background")["started"]
    else:
        with pytest.raises(mod.Refused, match="within {} s.*VR_HEADLESS_MENU_TIMEOUT_S".format(setting or 300)):
            mod.cmd_launch("background")
        assert mod.load_state()["session"]["startup_wait"] == int(setting or 300)   # `stop --force-hung` goes by it


@pytest.mark.parametrize("setting", ["59", "3601", "5 min", "-300"])
def test_a_wait_for_the_main_menu_that_makes_no_sense_is_refused_before_the_queue_and_any_change(monkeypatch, capsys, setting):
    mod, reached = load(), []
    for step in ("wait_for_turn", "cmd_run", "cmd_launch"):
        monkeypatch.setattr(mod, step, lambda *a, _step=step, **k: reached.append(_step) or 0)
    monkeypatch.setenv("VR_HEADLESS_MENU_TIMEOUT_S", setting)
    for command in (["run", "--desktop", "background", "--owner", "t", "--queue"], ["run", "--desktop", "background"],
                    ["launch", "--desktop", "background"]):
        assert mod.main(command) == 2
        assert "VR_HEADLESS_MENU_TIMEOUT_S must be whole seconds from 60 to 3600" in capsys.readouterr().err
    assert reached == []


def test_putting_things_back_never_depends_on_the_menu_wait_setting(tree, world, monkeypatch):
    before, mod = snapshot(tree), tree["mod"]
    assert mod.main(["on"]) == 0
    monkeypatch.setenv("VR_HEADLESS_MENU_TIMEOUT_S", "soon")
    assert mod.main(["status"]) == 0 and mod.main(["off"]) == 0
    assert snapshot(tree) == before


def test_force_hung_ends_an_owned_game_whose_devbench_never_started(tree, world):
    """Issue #87: the launch timed out before DevBench answered, so no orderly quit is possible."""
    before = snapshot(tree)
    mod = tree["mod"]
    without_devbench(world, mod)
    assert mod.main(["run", "--desktop", "background"]) == 2     # startup timeout; plain stop keeps the session
    assert world.game() and mod.load_state()["session"]
    assert mod.main(["stop", "--force-hung"]) == 0
    assert world.quits == [] and world.terminated[0] == 12
    assert snapshot(tree) == before
    assert set(closed_state(tree)["session"]["forced_stop"]["probes"]) == {"absent"}


def test_force_hung_refuses_a_game_whose_devbench_went_silent_after_a_normal_start(tree, world, capsys):
    """Review I1: DevBench answered at startup and is gone now; the game may be fine and the port wrong."""
    launch_session(tree, world)
    world.health = None
    refused_force(tree, world, capsys, "answered at startup")


def test_force_hung_ends_a_game_whose_devbench_died_after_the_quit_command(tree, world):
    """It took `qqq`, DevBench went with the shutdown, and the process stays: hung on the way out."""
    before = snapshot(tree)
    launch_session(tree, world)
    mod = tree["mod"]

    def quit_then_silent(port):
        world.quits.append(world.clock.now)
        world.events.append((world.clock.now + 2, lambda: setattr(world, "health", None)))
        return {"ok": True}
    mod.devbench_quit = quit_then_silent
    assert mod.main(["stop", "--force-hung"]) == 0
    assert world.terminated[0] == 12 and snapshot(tree) == before


def test_force_hung_refuses_when_the_game_process_cannot_be_read(tree, world, capsys):
    """Review M4: an unreadable process is unknown, never evidence."""
    launch_session(tree, world)
    hang(world)
    mod = tree["mod"]
    real = world.process_alive
    calls = []

    def flaky(pid, start):
        calls.append(pid)
        if world.clock.now > mod.QUIT_WAIT + 5:
            raise mod.ProcessReadError("fixture")
        return real(pid, start)
    mod.process_alive = flaky
    refused_force(tree, world, capsys, "could not be read")


def test_force_hung_records_when_the_game_was_last_seen(tree, world):
    """Review M1: SkyrimNet writes during the hang are the test's, not late user changes."""
    launch_session(tree, world)
    hang(world)
    mod = tree["mod"]
    seen = []
    real = mod.note_game_seen
    mod.note_game_seen = lambda since: (seen.append(world.clock.now), real(since))
    assert mod.main(["stop", "--force-hung"]) == 0
    assert seen and seen[-1] > mod.QUIT_WAIT + mod.HUNG_WINDOW


def test_stop_without_force_hung_still_keeps_a_hung_game_and_names_the_option(tree, world, capsys):
    launch_session(tree, world)
    hang(world)
    mod = tree["mod"]
    assert mod.main(["stop"]) == 2
    assert "--force-hung" in capsys.readouterr().err
    assert world.terminated == [] and mod.load_state()["session"]


def refused_force(tree, world, capsys, why):
    mod = tree["mod"]
    assert mod.main(["stop", "--force-hung"]) == 2
    err = capsys.readouterr().err
    assert why in err, err
    assert 12 not in world.terminated and world.game(), "the game must be left running"
    assert mod.load_state()["session"], "the session must be kept, nothing restored"
    assert tree["dll"].read_bytes() == VALVE_BYTES


def test_force_hung_refuses_a_frozen_game_whose_main_thread_still_runs_tasks(tree, world, capsys):
    """Twin vr-headless-force-paused: a frozen frame with tasks still running is a pause or a menu, not a hang."""
    launch_session(tree, world)
    hang(world)
    world.main_thread_runs = True
    refused_force(tree, world, capsys, "main thread still runs")


def test_force_hung_refuses_when_the_frame_counter_moves_during_the_check(tree, world, capsys):
    """Twin vr-headless-force-frame-moved: a long load that finishes during the check is not a hang."""
    launch_session(tree, world)
    hang(world)
    world.events.append((world.clock.now + mod_quit_wait(tree) + 12, lambda: world.health.update(frame=4100)))
    refused_force(tree, world, capsys, "kept changing")


def test_force_hung_refuses_when_the_main_thread_takes_a_task_during_the_check(tree, world, capsys):
    """Twin vr-headless-force-task-moved: lastTaskFrame moving means the main thread is still working."""
    launch_session(tree, world)
    hang(world)
    world.events.append((world.clock.now + mod_quit_wait(tree) + 12, lambda: world.health.update(lastTaskFrame=4011)))
    refused_force(tree, world, capsys, "kept changing")


def test_force_hung_refuses_when_no_task_is_waiting(tree, world, capsys):
    """Twin vr-headless-force-no-pending: a stalled thread shows the probe's task still waiting."""
    launch_session(tree, world)
    hang(world)
    real = world.devbench_probe

    def probe(port):
        r = real(port)
        world.health["pendingTasks"] = 0
        return r
    tree["mod"].devbench_probe = probe
    refused_force(tree, world, capsys, "no task is waiting")


def test_force_hung_refuses_when_devbench_names_another_process(tree, world, capsys):
    """Twin vr-headless-force-any-pid: DevBench answering for another game is no evidence about this one."""
    launch_session(tree, world)
    hang(world)
    world.events.append((world.clock.now + mod_quit_wait(tree) + 12, lambda: world.health.update(pid=999)))
    refused_force(tree, world, capsys, "another process")


def test_force_hung_refuses_when_devbench_answers_only_part_of_the_check(tree, world, capsys):
    """Twin vr-headless-force-mixed-answers: a server that comes and goes proves neither state."""
    launch_session(tree, world)
    hang(world)
    saved = {}

    def drop():
        saved.update(world.health)
        world.health = None

    world.events.append((world.clock.now + mod_quit_wait(tree) + 12, drop))
    refused_force(tree, world, capsys, "answered only part")


def test_force_hung_refuses_when_the_probe_fails_for_another_reason(tree, world, capsys):
    """Twin vr-headless-force-probe-error: an unexpected DevBench error proves nothing."""
    launch_session(tree, world)
    hang(world)
    world.health["pendingTasks"] = 1                   # the other clauses would pass: only this one may refuse
    tree["mod"].devbench_probe = lambda port: "error"
    refused_force(tree, world, capsys, "did not show a stalled main thread")


def test_force_hung_refuses_a_silent_devbench_unless_the_probe_found_nothing_listening(tree, world, capsys):
    """Twin vr-headless-force-silence-alone: no health answer, but a probe that hit an error, proves nothing."""
    mod = tree["mod"]
    without_devbench(world, mod)
    assert mod.main(["run", "--desktop", "background"]) == 2
    capsys.readouterr()
    mod.devbench_probe = lambda port: "error"
    refused_force(tree, world, capsys, "did not show it absent")


# The probe itself, against a real local socket: the World above replaces it.
import http.server  # noqa: E402
import socket as _socket  # noqa: E402
import threading  # noqa: E402
import urllib.error  # noqa: E402


def serve(code, body=b"{}", hang=False):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if hang:
                threading.Event().wait(3)
                return
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("code, body, expected", [
    (200, b'{"plugin": "devbench"}', "ran"),
    (504, b'{"code": 504}', "stalled"),
    (500, b'{"code": 500}', "error"),
    (200, b"not json", "error"),
])
def test_the_probe_reads_devbench_answers(tree, code, body, expected):
    mod = tree["mod"]
    server = serve(code, body)
    try:
        assert mod.devbench_probe(server.server_address[1]) == expected
    finally:
        server.shutdown()


def test_the_probe_calls_no_answer_in_time_stalled(tree, monkeypatch):
    mod = tree["mod"]
    monkeypatch.setattr(mod, "PROBE_TIMEOUT", 0.5)
    server = serve(200, hang=True)
    try:
        assert mod.devbench_probe(server.server_address[1]) == "stalled"
    finally:
        server.shutdown()


def test_the_probe_calls_a_closed_port_absent(tree):
    s = _socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert tree["mod"].devbench_probe(port) == "absent"


def test_the_probe_calls_any_other_connection_failure_an_error(tree, monkeypatch):
    """Twin vr-headless-probe-any-failure-absent: only a refused connection means nothing is listening."""
    mod = tree["mod"]

    def fail(*a, **k):
        raise urllib.error.URLError(OSError("network unreachable"))
    monkeypatch.setattr(mod.urllib.request, "urlopen", fail)
    assert mod.devbench_probe(8921) == "error"


def test_force_hung_lets_a_game_that_exits_by_itself_during_the_check_restore_normally(tree, world):
    """Twin vr-headless-force-ignores-exit: a game gone during the check is an ordinary exit; nothing is ended."""
    before = snapshot(tree)
    launch_session(tree, world)
    hang(world)
    world.events.append((world.clock.now + mod_quit_wait(tree) + 12, world.game_exits))
    mod = tree["mod"]
    assert mod.main(["stop", "--force-hung"]) == 0
    assert 12 not in world.terminated and snapshot(tree) == before


def test_force_hung_ends_a_game_that_hangs_after_taking_the_quit_command(tree, world):
    """The game was quit-safe and took `qqq`, then hung on the way out."""
    before = snapshot(tree)
    launch_session(tree, world)
    mod = tree["mod"]

    def quit_then_hang(port):
        world.quits.append(world.clock.now)
        world.events.append((world.clock.now + 2, lambda: hang(world)))
        return {"ok": True}
    mod.devbench_quit = quit_then_hang
    assert mod.main(["stop", "--force-hung"]) == 0
    assert len(world.quits) == 1 and world.terminated[0] == 12
    assert snapshot(tree) == before


def test_force_hung_needs_three_readings_across_the_whole_window_even_when_readings_are_slow(tree, world):
    """Review I1 (install port): one slow reading must not cover the window alone."""
    launch_session(tree, world)
    hang(world)
    mod = tree["mod"]
    real = world.devbench_probe

    def slow(port):
        world.clock.now += mod.HUNG_WINDOW + 20         # a probe that takes longer than the whole window
        return real(port)
    mod.devbench_probe = slow
    assert mod.main(["stop", "--force-hung"]) == 0
    forced = closed_state(tree)["session"]["forced_stop"]
    assert len(forced["samples"]) >= mod.HUNG_MIN_SAMPLES and forced["span_s"] >= mod.HUNG_WINDOW


def test_force_hung_waits_the_longer_window_while_the_game_reports_a_load(tree, world, capsys):
    """Review I2: a load may block the main thread for a while; one that recovers within three minutes is no hang."""
    launch_session(tree, world)
    hang(world)
    world.lifecycle = "preLoadGame"
    world.events.append((world.clock.now + mod_quit_wait(tree) + 90, lambda: world.health.update(frame=4100)))
    refused_force(tree, world, capsys, "kept changing")


def test_force_hung_waits_the_long_window_for_a_door_load_that_reports_no_lifecycle(tree, world, capsys):
    """Re-review: a door or cell load sends no lifecycle event; one that recovers within three minutes is no hang."""
    launch_session(tree, world)
    hang(world)                                         # lifecycle stays dataLoaded, as through a door
    world.events.append((world.clock.now + mod_quit_wait(tree) + 90, lambda: world.health.update(frame=4100)))
    refused_force(tree, world, capsys, "kept changing")


def test_force_hung_ends_a_game_stuck_loading_for_the_whole_long_window(tree, world):
    launch_session(tree, world)
    hang(world)
    world.lifecycle = "preLoadGame"
    mod = tree["mod"]
    assert mod.main(["stop", "--force-hung"]) == 0
    assert closed_state(tree)["session"]["forced_stop"]["span_s"] >= mod.HUNG_WINDOW


def test_force_hung_does_not_end_a_game_still_inside_its_startup_window_on_silence(tree, world, capsys):
    """Review M1 (install port): no startup health yet may just mean the game is still starting."""
    mod = tree["mod"]
    without_devbench(world, mod)
    assert mod.main(["run", "--desktop", "background"]) == 2
    capsys.readouterr()
    mod.game_age_s = lambda game: 30.0
    refused_force(tree, world, capsys, "answered at startup")


@pytest.mark.parametrize("setting, age", [("600", 400.0), ("60", 200.0)])
def test_force_hung_gives_a_starting_game_the_whole_wait_it_was_set(tree, world, monkeypatch, capsys, setting, age):
    """The session remembers its wait. A short one ends the waiting early; it does not make a slow start a hung game."""
    mod = tree["mod"]
    without_devbench(world, mod)
    monkeypatch.setenv("VR_HEADLESS_MENU_TIMEOUT_S", setting)
    assert mod.main(["run", "--desktop", "background"]) == 2
    capsys.readouterr()
    monkeypatch.delenv("VR_HEADLESS_MENU_TIMEOUT_S")
    mod.game_age_s = lambda game: age
    refused_force(tree, world, capsys, "answered at startup")


def mod_quit_wait(tree):
    return tree["mod"].QUIT_WAIT


def test_off_refuses_while_a_recorded_process_still_runs(tree, world, capsys):
    """Twin vr-headless-off-under-running-game."""
    launch_session(tree, world)
    mod = tree["mod"]
    assert mod.main(["off"]) == 2 and "Use `stop`" in capsys.readouterr().err
    assert tree["dll"].read_bytes() == VALVE_BYTES


def test_run_survives_a_dropped_snapshot_and_restores_only_after_the_real_exit(tree, world):
    """The recorded defect, end to end: a snapshot without the game while it runs must not end the session."""
    before = snapshot(tree)
    mod = tree["mod"]
    world.drop_window = (100, 104)                     # five reads in a row miss the still-running game
    world.events.append((240, world.game_exits))       # the user's real exit, much later
    assert mod.main(["run", "--desktop", "background", "--park"]) == 0
    assert world.quits == [], "the game exited by itself; nothing may have been sent to it"
    assert world.clock.now >= 240 + mod.EXIT_WINDOW
    assert snapshot(tree) == before and mod.load_state() is None


def test_run_restores_when_the_launch_fails(tree, world, capsys):
    """Twin vr-headless-run-no-restore: restoration is part of failure too, not a caller step."""
    before = snapshot(tree)
    world.procs = []                                    # background, but Steam is not open
    mod = tree["mod"]
    assert mod.main(["run", "--desktop", "background", "--park"]) == 2
    assert "open Steam normally" in capsys.readouterr().err
    assert snapshot(tree) == before and mod.load_state() is None


def test_run_restores_through_stop_when_startup_times_out(tree, world):
    before = snapshot(tree)
    mod = tree["mod"]
    real_start = world.make_desktop

    def no_devbench(kind, name=None):
        d = real_start(kind, name)
        start = d.start

        def start_without_health(command, cwd):
            r = start(command, cwd)
            world.health = None                         # the game never answers DevBench
            return r
        d.start = start_without_health
        return d
    mod.make_desktop = no_devbench
    world.events.append((370, world.game_exits))       # the stuck game is closed by hand, during stop's wait
    assert mod.main(["run", "--desktop", "background"]) == 2
    assert world.quits == [], "DevBench never named the game: no quit may be sent"
    assert snapshot(tree) == before and mod.load_state() is None


def test_run_adopts_a_session_prepared_with_the_emulator(tree, world):
    """Background needs Steam open, swapping the driver needs it closed: prepare first, then run adopts it."""
    before = snapshot(tree)
    mod = tree["mod"]
    fetch_package(tree)
    procs, world.procs = world.procs, []
    assert mod.main(["on"]) == 0 and mod.main(["emu", "on"]) == 0
    world.procs = procs
    world.events.append((60, world.game_exits))
    assert mod.main(["run", "--desktop", "background", "--emu"]) == 0
    assert snapshot(tree) == before and mod.load_state() is None


def test_run_refuses_to_clean_up_another_runs_session(tree, world, capsys):
    launch_session(tree, world)
    mod = tree["mod"]
    st = mod.load_state()
    st["session"]["creator_pid"] = -1
    mod.save_state(st)
    assert mod.main(["run", "--desktop", "current"]) == 2
    assert world.quits == [] and mod.load_state()["session"]


def test_on_refuses_settings_that_already_force_the_null_driver(tree, capsys):
    """Twin vr-headless-on-over-headless: `off` would restore headless, and call it restored."""
    s = dict(SETTINGS, steamvr={"forcedDriver": "null"})
    tree["settings"].write_text(json.dumps(s), encoding="utf-8")
    before = snapshot(tree)
    assert tree["mod"].main(["on"]) == 2 and "already forces" in capsys.readouterr().err
    assert snapshot(tree) == before and tree["mod"].load_state() is None


def test_park_sets_oc_plugins_aside_and_off_puts_them_back(tree):
    """Twin vr-headless-park-deletes: a parked plugin is moved into the run's folder, never deleted."""
    before = snapshot(tree)
    mod = tree["mod"]
    assert mod.main(["on", "--park"]) == 0
    assert not tree["oc_plugin"].exists() and tree["other_plugin"].exists()
    aside = list((tree["tmp"] / "state").glob("test-context-runs/*/*.parked"))
    assert len(aside) == 1 and aside[0].read_bytes() == b"oc input plugin"
    assert mod.main(["off"]) == 0 and snapshot(tree) == before


def test_mouse_look_off_keeps_every_other_line():
    mod = load()
    assert mod.mouse_look_off(b"a 1\r\nmouse_enabled 1\r\nb 2\n") == b"a 1\r\nmouse_enabled 0\r\nb 2\n"
    assert mod.mouse_look_off(b"a 1") == b"a 1\nmouse_enabled 0\n"
    # A longer key that only starts with the name is another setting: kept as it is, and the real key added.
    assert mod.mouse_look_off(b"mouse_enabled_x 1\n") == b"mouse_enabled_x 1\nmouse_enabled 0\n"


def test_a_failed_process_read_is_retried_then_reported_as_unknown(monkeypatch):
    mod = load()
    calls = []
    state = {"ok": False}

    def run(*args, **kwargs):
        calls.append(kwargs.get("timeout"))
        if len(calls) == 2 and state["ok"]:
            return subprocess.CompletedProcess(args, 0, '{"Id": 4, "ProcessName": "SkyrimVR"}', "")
        raise subprocess.CalledProcessError(1, "powershell")
    monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=run, CalledProcessError=subprocess.CalledProcessError,
                                                            TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(mod, "time", SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    with pytest.raises(mod.ProcessReadError):
        mod.read_processes()
    assert calls == [8, 8, 8]
    calls.clear()
    state["ok"] = True
    assert mod.read_processes() == [{"Id": 4, "ProcessName": "SkyrimVR"}]


def test_on_refuses_settings_that_already_enable_the_null_driver(tree, capsys):
    """Twin vr-headless-on-over-enabled-null: the second clause of already_headless."""
    tree["settings"].write_text(json.dumps(dict(SETTINGS, driver_null={"enable": True})), encoding="utf-8")
    assert tree["mod"].main(["on"]) == 2 and "already forces" in capsys.readouterr().err
    assert tree["mod"].load_state() is None


@pytest.mark.parametrize("bad", ["path", "no-path", "no-start"])
def test_room_setup_with_unproved_identity_is_refused(tree, world, bad):
    """Twins vr-headless-room-setup-{path,no-path,no-start}: one per clause of the identity check."""
    r = room(tree)
    if bad == "path":
        r["Path"] = "C:/elsewhere/steamvr_room_setup.exe"
    elif bad == "no-path":
        r["Path"] = None
    else:
        r["StartTime"] = None
    mod = tree["mod"]
    session = {"boundary": {"private_window_pids": [14]}}
    with pytest.raises(mod.Refused, match="unproved"):
        mod.wait_for_room_setup(mod.paths(), "background", session, lambda: [r], {})
    assert world.terminated == [] and "sksevr_loader.exe" not in world.started


def unreadable(mod):
    def read():
        raise mod.ProcessReadError("fixture: enumeration failed")
    mod.read_processes = read


def test_off_refuses_when_it_cannot_tell_whether_the_session_still_runs(tree, world, capsys):
    """Twin vr-headless-off-unknown-is-idle."""
    launch_session(tree, world)
    mod = tree["mod"]
    unreadable(mod)
    assert mod.main(["off"]) == 2 and "cannot tell" in capsys.readouterr().err
    assert tree["dll"].read_bytes() == VALVE_BYTES


def test_launch_and_emu_refuse_when_the_process_list_is_unreadable(tree, world, capsys):
    """Twins vr-headless-launch-unknown-is-idle and vr-headless-emu-unknown-is-idle."""
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    fetch_package(tree)
    unreadable(mod)
    assert mod.main(["launch", "--desktop", "current"]) == 2 and world.started == []
    assert not mod.load_state().get("session"), "refused before any desktop or session existed"
    assert mod.main(["emu", "on"]) == 2 and tree["null"].read_bytes() == b"stock null driver"


def test_stop_after_a_missed_game_listing_still_quits_it_before_any_helper(tree, world):
    """Issue #24: the first process list at `stop` omits the still-running owned game. Its own second opinion
    (DevBench naming the PID, or the process handle) keeps it present, so it gets the orderly quit and no
    SteamVR helper is terminated under a live game."""
    launch_session(tree, world)
    mod = tree["mod"]
    order = []
    real_quit, real_terminate = mod.devbench_quit, mod.terminate_verified
    mod.devbench_quit = lambda port: (order.append("quit"), real_quit(port))[1]
    mod.terminate_verified = lambda pid, start: (order.append(("game alive" if world.game() else "game gone", pid)),
                                                 real_terminate(pid, start))[1]
    world.drop_window = (world.clock.now, world.clock.now + 0.2)     # only stop's first read misses the game
    assert mod.main(["stop"]) == 0
    assert order and order[0] == "quit", order
    assert all(step[0] == "game gone" for step in order[1:]), "a helper was terminated under the live game"
    assert mod.load_state() is None


@pytest.mark.parametrize("body", [b"mouse_enabled 1\n", b"mouse_enabled nope\n", b"turn_speed 216\n", b"mouse_enabled 0\nmouse_enabled 1\n"])
def test_launch_refuses_unsafe_devkit_mouse_controls_before_any_spawn(tree, world, body):
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    tree["controls"].write_bytes(body)
    with pytest.raises(mod.Refused, match="mouse_enabled"):
        mod.cmd_launch("background")
    assert world.started == []
    assert not mod.load_state().get("session")


def test_default_on_controls_failure_restores_every_file(tree, monkeypatch):
    mod = tree["mod"]
    before = snapshot(tree)
    from modding_harness.test_context import Journal
    real = Journal.publish
    def fail_after_write(journal, dst, data, backend, baseline):
        result = real(journal, dst, data, backend, baseline)
        if dst == tree["controls"]:
            raise OSError("fixture controls failure")
        return result
    monkeypatch.setattr(Journal, "publish", fail_after_write)
    assert mod.main(["on"]) == 2
    assert snapshot(tree) == before
    assert mod.load_state() is None


def test_controls_changed_after_on_are_kept_before_exact_restore(tree):
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    changed = b"mouse_enabled 1\nturn_speed 999\n"
    tree["controls"].write_bytes(changed)
    assert mod.main(["off"]) == 3
    assert tree["controls"].read_bytes() == changed
    assert mod.load_state()["test_context"]


def test_valve_install_without_devkit_controls_can_launch(tree, world):
    tree["controls"].unlink()
    tree["dll"].write_bytes(VALVE_BYTES)
    launch_session(tree, world)
    assert world.started == ["vrstartup.exe", "sksevr_loader.exe"]
    assert not tree["controls"].exists()


def test_launch_refuses_missing_recorded_controls_before_any_spawn(tree, world):
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    tree["controls"].unlink()
    with pytest.raises(mod.Refused, match="controls.*missing"):
        mod.cmd_launch("background")
    assert world.started == [] and not mod.load_state().get("session")


def test_launch_refuses_a_legacy_state_without_the_prepared_context(tree, world):
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    state = mod.load_state()
    state.pop("test_context")
    mod.save_state(state)
    with pytest.raises(mod.Refused, match="prepared shared context"):
        mod.cmd_launch("background")
    assert world.started == []


def test_launch_refuses_configuration_drift_after_steamvr_start(tree, world, monkeypatch):
    """Drift in a file SteamVR does not own (the game's loader DLL) still stops the launch after SteamVR starts."""
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    edited = b"MZ a different loader dropped in during startup"
    monkeypatch.setattr(mod, "wait_for_room_setup", lambda *_: tree["dll"].write_bytes(edited))
    with pytest.raises(ValueError, match="prepared test input changed"):
        mod.cmd_launch("background")
    assert world.started == ["vrstartup.exe"]
    assert tree["dll"].read_bytes() == edited


def test_launch_accepts_steamvr_rewriting_its_own_settings_after_start(tree, world, monkeypatch):
    """Review B3: SteamVR rewrites steamvr.vrsettings when it starts (reformatting the JSON); that is the run's own
    change, so the launch goes on to the loader instead of refusing."""
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    rewritten = json.dumps(json.loads(tree["settings"].read_text(encoding="utf-8")), indent=3).encode() + b"\n"
    monkeypatch.setattr(mod, "wait_for_room_setup", lambda *_: tree["settings"].write_bytes(rewritten))
    try:
        mod.cmd_launch("background")
    except Exception:             # what happens after the loader starts is other tests' business
        pass
    assert "sksevr_loader.exe" in world.started


def test_launch_after_hold_accepts_the_same_turn_rebound_to_the_run(tree, world, monkeypatch):
    """Round-2 re-review: `on` recorded the turn under the --hold waiter; the reconfirmed run rebinds the turn's pid to
    itself. The fence still sees the same turn and starts SteamVR (the only route for background --emu)."""
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    import shared_claims
    turn = shared_claims.Ledger(tree["tmp"] / "test-queue.json").details(shared_claims.SLOTS[0])
    turn.update(pid=4242, pid_start="the reconfirmed run")
    try:
        mod.cmd_launch("background")
    except Exception:             # what happens after SteamVR starts is other tests' business
        pass
    assert world.started[:1] == ["vrstartup.exe"]


def test_launch_refuses_a_new_turn_with_the_same_owner_name(tree, world, monkeypatch):
    mod = tree["mod"]
    assert mod.main(["on"]) == 0
    monkeypatch.setattr(mod, "require_context_turn", lambda owner: {"owner": owner, "claimed_at": "later turn"})
    with pytest.raises(ValueError, match="queue turn changed"):
        mod.cmd_launch("background")
    assert world.started == []


@pytest.mark.parametrize("case", ["exited", "live", "unknown", "owned-unknown", "unreadable", "reused", "parent", "ghost-server", "exiting"])
def test_launch_missing_census_candidate_requires_exact_exit(tree, world, monkeypatch, case):
    """Independent snapshots cannot excuse a candidate without native generation proof."""
    mod = tree["mod"]
    original_read, original_census = mod.read_processes, mod.read_process_tree
    ghost = proc(14, "vrserver" if case == "ghost-server" else "vrdashboard",
                 str(tree["vr"] / "bin" / "win64" / "vrdashboard.exe"))
    checks = []
    census_reads = []

    def read():
        rows = original_read()
        if world.started and "sksevr_loader.exe" not in world.started:
            if case == "ghost-server":
                rows = [p for p in rows if p["ProcessName"] != "vrserver"]
            rows.append(dict(ghost))
        return rows

    def census():
        rows = original_census()
        census_reads.append(1)
        if case == "owned-unknown" and len(census_reads) == 1:
            return [dict(ghost, ParentId=90)] + rows
        if case == "parent":
            return [dict(ghost, ParentId=999)] + rows
        if case == "ghost-server":
            rows = [p for p in rows if p["ProcessName"] != "vrserver"]
        return rows

    def alive(pid, start):
        if pid != 14:
            return world.process_alive(pid, start)
        checks.append((pid, start))
        if case == "unreadable":
            raise mod.ProcessReadError("fixture native identity unreadable")
        if case == "reused":
            # The PID exists, but the old generation is gone. Never adopt its replacement.
            replacement = dict(ghost, StartTime="2026-10-25T10:00:09Z")
            from vr_background_desktop import parse_start
            return pid == replacement["Id"] and parse_start(start) == parse_start(replacement["StartTime"])
        if case in ("unknown", "owned-unknown"):
            return None
        if case == "exiting":                    # still winding down at the first looks
            return len(checks) < 4
        return case in ("live", "parent")

    monkeypatch.setattr(mod, "read_processes", read)
    monkeypatch.setattr(mod, "read_process_tree", census)
    monkeypatch.setattr(mod, "process_alive", alive)
    if case in ("exited", "reused", "exiting"):
        assert launch_session(tree, world)["started"]
        assert checks and all(x == (14, ghost["StartTime"]) for x in checks)
    else:
        expected = mod.ProcessReadError if case == "unreadable" else mod.Refused
        with pytest.raises(expected):
            launch_session(tree, world)
        assert "sksevr_loader.exe" not in world.started
        if case != "ghost-server":
            assert mod.load_state()["session"]["ownership_refused"]
        else:
            assert world.clock.now > 90, "an exited vrserver must not satisfy runtime readiness"
    assert any(p["Id"] == 14 for p in mod.load_state()["session"]["processes"]) == (case == "owned-unknown")
    assert world.terminated == []


def test_off_does_not_depend_on_finding_steamvr_when_no_build_was_recorded(tree, monkeypatch):
    """Review F7: steamvr_updated must not let a paths() failure stop `off` before the VR files go back."""
    mod = tree["mod"]
    monkeypatch.setattr(mod, "paths", lambda: (_ for _ in ()).throw(KeyError("fixture: paths must not be called")))
    assert mod.steamvr_updated({}) == frozenset()                  # no build recorded: paths() is never asked
    monkeypatch.setattr(mod, "paths", lambda: (_ for _ in ()).throw(ValueError("fixture: no game root")))
    assert mod.steamvr_updated({"emu_steamvr_build": "1", "emu": []}) == frozenset()


def test_a_changed_controls_file_goes_back_even_after_a_steamvr_update(tree):
    """Review F10: only the null-driver files are SteamVR's; the Devkit controls file is restored as before."""
    mod = tree["mod"]
    before = tree["controls"].read_bytes()
    tree["controls"].unlink()                                       # absent at `on`: `emu on` records it itself
    mod.main(["on"])
    tree["controls"].write_bytes(before)
    fetch_package(tree)
    _steamvr_build(tree, "1")
    assert mod.main(["emu", "on"]) == 0
    assert any(e["path"] == str(tree["controls"]) for e in mod.load_state()["emu"])
    tree["controls"].write_bytes(b"turn_speed 1\r\nmouse_enabled 1\r\n")
    _steamvr_build(tree, "2")
    assert mod.main(["off"]) == 3
    assert tree["controls"].read_bytes() == b"turn_speed 1\r\nmouse_enabled 1\r\n"



def test_emu_controls_go_back_after_a_steamvr_update(tree):
    """Review F10, with no independent edit: `emu on` changed the Devkit controls file, SteamVR updated meanwhile,
    and `off` still puts the controls file back (only the null-driver files are SteamVR's to keep)."""
    mod = tree["mod"]
    before = tree["controls"].read_bytes()
    tree["controls"].unlink()                                       # absent at `on`: `emu on` records it itself
    mod.main(["on"])
    tree["controls"].write_bytes(before)
    fetch_package(tree)
    _steamvr_build(tree, "1")
    assert mod.main(["emu", "on"]) == 0
    assert tree["controls"].read_bytes() != before, "emu on did not change the controls file; the test proves nothing"
    _steamvr_build(tree, "2")
    assert mod.main(["off"]) == 0
    assert tree["controls"].read_bytes() == before


def test_a_pre_journal_session_keeps_only_steamvrs_own_files_after_an_update(tree, monkeypatch):
    """A session recorded before the rollback journal (4.4.x state: no test_context) restores through
    steamvr_updated: after a SteamVR update only the null-driver files are SteamVR's to keep, never the Devkit
    controls file (review F10)."""
    mod = tree["mod"]
    st = {"emu_steamvr_build": "1", "emu": [{"path": "driver_null.dll"}, {"path": "controls.txt", "controls": True}]}
    monkeypatch.setattr(mod, "steamvr_build", lambda _steamvr: "2")
    assert mod.steamvr_updated(st) == frozenset({"driver_null.dll"})

# --------------------------------------------------------------------------- shared claims (tools/shared_claims.py)

@pytest.fixture(autouse=True)
def _no_machine_pin(tmp_path, monkeypatch):
    """Never read this machine's real launch-ledger pin: a test that needs one writes its own (_pin)."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-pin-localappdata"))


def _claims_ledger(tmp_path, monkeypatch, shared=None, live=None):
    path = tmp_path / "claims.json"
    path.write_text(json.dumps({"active_shared_config_owner": shared, "active_live_test_owner": live}, indent=1))
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(path))
    return path


def test_run_refuses_a_foreign_claim_before_changing_anything(tmp_path, monkeypatch):
    mod = load()
    _claims_ledger(tmp_path, monkeypatch, shared="gateway-uat-cutover")
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "load_state", lambda: None)

    def on_must_not_run(**_):
        raise AssertionError("`on` ran despite a foreign claim")
    monkeypatch.setattr(mod, "cmd_on", on_must_not_run)
    with pytest.raises(mod.Refused, match="held by another session"):
        mod.cmd_run("background")


def test_the_claims_check_passes_its_own_owner_and_a_free_ledger(tmp_path, monkeypatch):
    mod = load()
    _claims_ledger(tmp_path, monkeypatch, live="souls")
    mod.refuse_foreign_claims("souls")                    # own claim: allowed
    with pytest.raises(mod.Refused, match="active_live_test_owner = 'souls'"):
        mod.refuse_foreign_claims(None)                  # no --owner: any held slot refuses
    _claims_ledger(tmp_path, monkeypatch)
    mod.refuse_foreign_claims(None)                      # both free
    import shared_claims
    monkeypatch.delenv("SHARED_CLAIMS_LEDGER")
    monkeypatch.setattr(shared_claims, "CONF", tmp_path / "no.conf")
    monkeypatch.setattr(shared_claims, "OWN_LEDGER", tmp_path / "absent.json")
    mod.refuse_foreign_claims(None)                      # nobody on this PC has claimed anything yet
    shared_claims.claim(shared_claims.SLOTS[1], "x4", "a test", session="s", pid=None)
    assert shared_claims.machine_ledger().is_file()
    with pytest.raises(mod.Refused, match="'x4'"):       # nothing configured, and an X4 session's claim still counts
        mod.refuse_foreign_claims("souls")


def _fresh_pc(tmp_path, monkeypatch):
    """No pin, no conf, no ledger anywhere: a PC on which nobody has set anything up."""
    import shared_claims
    monkeypatch.delenv("SHARED_CLAIMS_LEDGER", raising=False)
    monkeypatch.setattr(shared_claims, "CONF", tmp_path / "no.conf")
    monkeypatch.setattr(shared_claims, "OWN_LEDGER", tmp_path / "own" / "shared-claims.json")
    return shared_claims


def test_a_start_without_a_queue_turn_is_seen_by_other_toolkits_on_a_fresh_pc(tmp_path, monkeypatch):
    sc = _fresh_pc(tmp_path, monkeypatch)
    mod = load()
    assert mod.claim_live_test("souls") == "souls"
    assert sc.Ledger(sc.machine_ledger()).value[sc.SLOTS[1]] == "souls"
    mod.release_live_test("souls")
    assert sc.Ledger(sc.machine_ledger()).value[sc.SLOTS[1]] is None


@pytest.mark.parametrize("private", [False, True], ids=["pc-ledger", "named-ledger"])
def test_a_launch_says_when_other_toolkits_may_not_see_its_queue_file(tmp_path, monkeypatch, capsys, private):
    """Both ways to start: waiting for a turn (the flat launcher uses the same function) and without the queue."""
    sc = _fresh_pc(tmp_path, monkeypatch)
    monkeypatch.setattr(sc, "running_games", lambda: [])
    mod = load()
    if private:
        monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "named.json"))
    mod.wait_for_turn("souls", "background", "a test", None, 1, sleep=lambda s: None)
    assert ("named by $SHARED_CLAIMS_LEDGER" in capsys.readouterr().err) is private
    mod.release_queued_claims("souls")
    assert mod.claim_live_test("souls") == "souls"
    assert ("named by $SHARED_CLAIMS_LEDGER" in capsys.readouterr().err) is private


def test_a_run_from_before_the_update_is_ended_in_its_own_ledger_by_the_launcher(tmp_path, monkeypatch):
    """Its turn and its listed files are only in the toolkit's older ledger: looking in the PC's one would report
    "nothing listed", leave the test's edit in place and call the run a success."""
    sc = _fresh_pc(tmp_path, monkeypatch)
    mod = load()
    listed, own = tmp_path / "test.ini", sc.OWN_LEDGER
    listed.write_text("original", encoding="utf-8")
    sc.enqueue("old", "test", os.getpid(), "background", files=[str(listed)], path=str(own))
    assert sc.take_turn("old", path=str(own), games=lambda: [])["turn"]
    listed.write_text("changed", encoding="utf-8")
    with pytest.raises(mod.Refused, match="older ledger"):
        mod.refuse_foreign_claims("new")
    for start in (mod.refuse_foreign_claims, mod.claim_live_test):       # a turn kept with --hold: X4 cannot see it there
        with pytest.raises(mod.Refused, match="older ledger"):
            start("old")
    monkeypatch.setattr(sc, "running_games", lambda: [])
    mod.seal_test_files("old")
    assert mod.restore_test_files("old") is True and listed.read_text(encoding="utf-8") == "original"
    mod.release_queued_claims("old")
    assert sc.older_claims() == []
    mod.refuse_foreign_claims("new")


def test_an_unreadable_claims_ledger_refuses(tmp_path, monkeypatch):
    mod = load()
    path = _claims_ledger(tmp_path, monkeypatch)
    path.write_text("{ not json")
    with pytest.raises(mod.Refused, match="cannot be read"):
        mod.refuse_foreign_claims("anyone")


def test_owner_flag_reaches_the_run(monkeypatch):
    mod = load()
    seen = {}

    def fake_run(desktop, park=False, emu=False, force=False):
        seen.update(desktop=desktop, park=park, owner=mod.CLAIM_OWNER)
        return 0
    monkeypatch.setattr(mod, "cmd_run", fake_run)
    monkeypatch.setattr(mod, "refuse_without_skse", lambda: None)
    assert mod.main(["run", "--owner", "souls-run04", "--desktop", "background", "--park"]) == 0
    assert seen == {"desktop": "background", "park": True, "owner": "souls-run04"}
    assert mod.main(["run", "--desktop", "background", "--owner"]) == 2


def test_a_configured_but_missing_ledger_refuses(tmp_path, monkeypatch):
    mod = load()
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "gone.json"))
    with pytest.raises(mod.Refused, match="does not exist"):
        mod.refuse_foreign_claims("anyone")


def test_run_holds_the_live_test_slot_and_releases_it_after_a_refusal(tmp_path, monkeypatch):
    mod = load()
    path = _claims_ledger(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    seen = {}

    def session(desktop, **_):
        seen["live"] = json.loads(path.read_text())["active_live_test_owner"]
        seen["owner_for_launch"] = mod.CLAIM_OWNER
        raise mod.Refused("later refusal")
    monkeypatch.setattr(mod, "_run_session", session)
    with pytest.raises(mod.Refused, match="later refusal"):
        mod.cmd_run("background")
    assert seen == {"live": "vr-headless", "owner_for_launch": "vr-headless"}
    assert json.loads(path.read_text())["active_live_test_owner"] is None
    assert mod.CLAIM_OWNER is None


def test_run_never_releases_a_claim_its_owner_already_held(tmp_path, monkeypatch):
    mod = load()
    path = _claims_ledger(tmp_path, monkeypatch, live="souls")
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "_run_session", lambda desktop, **_: 0)
    monkeypatch.setattr(mod, "CLAIM_OWNER", "souls")
    assert mod.cmd_run("background") == 0
    assert json.loads(path.read_text())["active_live_test_owner"] == "souls"


# --------------------------------------------------------------------------- machine pin: a launch needs a held turn

def _pin(tmp_path, monkeypatch, config=None, live=None, body=None):
    import shared_claims
    ledger, pin = tmp_path / "real.json", tmp_path / "pin" / "machine-ledger.json"
    ledger.write_text(json.dumps({"active_shared_config_owner": config, "active_live_test_owner": live}))
    pin.parent.mkdir(parents=True, exist_ok=True)
    pin.write_text(body if body is not None else json.dumps({"ledger": str(ledger)}))
    monkeypatch.setattr(shared_claims, "machine_pin_path", lambda: pin)


def test_no_machine_pin_changes_nothing(tmp_path, monkeypatch):
    mod = load()
    import shared_claims
    monkeypatch.setattr(shared_claims, "machine_pin_path", lambda: tmp_path / "absent.json")
    mod.require_held_turn(None)


def test_under_a_pin_no_owner_refuses(tmp_path, monkeypatch):
    mod = load()
    _pin(tmp_path, monkeypatch)
    with pytest.raises(mod.Refused, match="--queue --owner"):
        mod.require_held_turn(None)


def test_under_a_pin_free_slots_are_not_a_turn(tmp_path, monkeypatch):
    mod = load()
    _pin(tmp_path, monkeypatch)
    with pytest.raises(mod.Refused, match="does not hold"):
        mod.require_held_turn("x4run")


def test_under_a_pin_one_slot_is_not_enough(tmp_path, monkeypatch):
    mod = load()
    _pin(tmp_path, monkeypatch, config="x4run")
    with pytest.raises(mod.Refused, match="active_live_test_owner"):
        mod.require_held_turn("x4run")


def test_under_a_pin_both_slots_held_may_launch(tmp_path, monkeypatch):
    mod = load()
    _pin(tmp_path, monkeypatch, config="bench", live="bench")
    mod.require_held_turn("bench")


def test_an_unreadable_pin_refuses(tmp_path, monkeypatch):
    mod = load()
    _pin(tmp_path, monkeypatch, body="{nope")
    with pytest.raises(mod.Refused, match="unreadable"):
        mod.require_held_turn("a")


def test_run_without_a_turn_refuses_before_changing_anything_under_a_pin(tmp_path, monkeypatch):
    mod = load()
    _pin(tmp_path, monkeypatch)
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "private.json"))   # a private ledger looks free
    (tmp_path / "private.json").write_text(json.dumps({"active_shared_config_owner": None,
                                                       "active_live_test_owner": None}))
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod, "_run_session", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    with pytest.raises(mod.Refused, match="--queue --owner"):
        mod.cmd_run("background")



# --------------------------------------------------------------------------- a way out when `off` can never finish

def damaged_backup(tree):
    """`off` fails every time from here on: the original it would put back is no longer what was saved."""
    assert tree["mod"].main(["on"]) == 0
    st = json.loads((tree["tmp"] / "state" / "state.json").read_text(encoding="utf-8"))
    Path(next(e["backup"] for e in st["files"] if e["path"] == str(tree["dll"]))).write_bytes(b"tampered")


def test_give_up_closes_a_session_whose_restore_keeps_failing_and_says_what_is_left(tree, capsys):
    mod, state = tree["mod"], tree["tmp"] / "state"
    damaged_backup(tree)
    assert mod.main(["off"]) == 3
    assert "--give-up" in capsys.readouterr().err
    assert mod.main(["off", "--give-up"]) == 0
    said = capsys.readouterr().out
    assert str(tree["dll"]) in said and "test-context-runs" in said and "parked OpenComposite plugins" in said
    assert not (state / "state.json").exists() and tree["dll"].read_bytes() == VALVE_BYTES, "nothing more was changed"
    closed, = state.glob("state-closed-*.json")
    assert json.loads(closed.read_text(encoding="utf-8"))["given_up"]["problems"]


def test_give_up_changes_nothing_when_the_restore_works(tree, capsys):
    before = snapshot(tree)
    assert tree["mod"].main(["on"]) == 0
    assert tree["mod"].main(["off", "--give-up"]) == 0
    assert snapshot(tree) == before and "GIVEN UP" not in capsys.readouterr().out


def test_give_up_still_refuses_while_the_owned_game_runs(tree, monkeypatch, capsys):
    mod = tree["mod"]
    damaged_backup(tree)
    monkeypatch.setattr(mod, "owned_running", lambda st: [{"Id": 5, "ProcessName": "SkyrimVR", "Path": "x", "StartTime": "y"}])
    assert mod.main(["off", "--give-up"]) == 2
    assert (tree["tmp"] / "state" / "state.json").exists()


def test_give_up_still_refuses_while_another_owner_holds_a_slot(tree, monkeypatch, capsys):
    mod = tree["mod"]
    damaged_backup(tree)
    monkeypatch.setattr(mod, "require_context_turn", lambda owner, cold=False: (_ for _ in ()).throw(mod.Refused("lost")))
    import shared_claims
    monkeypatch.setattr(shared_claims, "Ledger", lambda path: SimpleNamespace(
        value={slot: "another-session" for slot in shared_claims.SLOTS}, details=lambda _s: {}, trusted=lambda: True))
    assert mod.main(["off", "--give-up"]) == 2
    assert "another owner" in capsys.readouterr().err and (tree["tmp"] / "state" / "state.json").exists()


def claims_held(monkeypatch, tree, owner, pid=None):
    import shared_claims
    (tree["tmp"] / "test-queue.json").touch()
    monkeypatch.setattr(shared_claims, "Ledger", lambda path: SimpleNamespace(value={slot: owner for slot in shared_claims.SLOTS}, trusted=lambda: True,
                                                                              details=lambda _slot: {"owner": owner, "pid": pid, "pid_start": "x"}))


@pytest.mark.parametrize("record", ["{", "{}", "null", "[]", '{"files": []}', '{"mode": "on", "since": "20270101"}',
                                    '{"mode": "bad", "since": "bad", "files": [{"path": "x", "backup": "y"}]}',
                                    '{"mode": "on", "since": "20270101", "files": [{}]}',
                                    '{"mode": "on", "since": "20270101", "files": [{"path": "x", "backup": "y"}]}',
                                    '{"mode": "on", "since": "20270101", "files": [{"path": 1, "backup": 2, "sha256": "z"}]}'])
def test_give_up_sets_a_record_that_cannot_be_used_aside(tree, monkeypatch, capsys, record):
    """An empty record used to count as no session: `off` said all was well, and the slots could still not be released."""
    mod, state = tree["mod"], tree["tmp"] / "state"
    assert mod.main(["on"]) == 0
    (state / "state.json").write_text(record, encoding="utf-8")
    assert mod.main(["off"]) == 2 and "--give-up" in capsys.readouterr().err
    claims_held(monkeypatch, tree, None)
    assert mod.main(["off", "--give-up"]) == 0
    said = capsys.readouterr().out
    assert "SkyrimNet's database was NOT put back" in said and "test-context-runs" in said
    assert [p.read_text(encoding="utf-8") for p in state.glob("state-closed-*.json")] == [record]


@pytest.mark.parametrize("who", ["a game", "another owner", "its own owner", "unknown", "a queue file that is gone"])
def test_without_a_usable_record_nothing_is_set_aside_while_somebody_works(tree, monkeypatch, capsys, who):
    """It could be the record of a run that prepares or restores this moment."""
    mod, state = tree["mod"], tree["tmp"] / "state" / "state.json"
    assert mod.main(["on"]) == 0
    state.write_text("{", encoding="utf-8")
    mod.CLAIM_OWNER = "me"
    import shared_claims
    claims_held(monkeypatch, tree, {"another owner": "somebody", "its own owner": "me"}.get(who))
    if who == "a game":
        monkeypatch.setattr(mod, "read_processes", lambda: [{"Id": 5, "ProcessName": "SkyrimVR"}])
    elif who == "unknown":
        monkeypatch.setattr(shared_claims, "Ledger", lambda path: (_ for _ in ()).throw(OSError("unreadable")))
    elif who == "a queue file that is gone":
        monkeypatch.setattr(mod, "launch_ledger", lambda *_: (tree["tmp"] / "gone.json", True))
    assert mod.main(["off", "--give-up"]) == 2
    assert state.read_text(encoding="utf-8") == "{"
    assert {"a game": "SkyrimVR", "another owner": "somebody", "its own owner": "release SLOT", "unknown": "unreadable",
            "a queue file that is gone": "gone.json"}[who] in capsys.readouterr().err


def test_without_a_usable_record_a_waiting_decision_about_skyrimnet_is_still_told(tree, monkeypatch, capsys):
    mod, state = tree["mod"], tree["tmp"] / "state" / "state.json"
    assert mod.main(["on"]) == 0
    state.write_text("{", encoding="utf-8")
    claims_held(monkeypatch, tree, None)
    monkeypatch.setattr(mod, "launch_ledger", lambda *_: (tree["tmp"], True))
    monkeypatch.setattr(mod, "decide_pending_db", lambda choice: {"held": True, "reason": "your own play may be in it"})
    assert mod.main(["off", "--give-up"]) == 4
    said = capsys.readouterr()
    assert "--skyrimnet-db restore" in said.err and "VR is back to normal" not in said.err + said.out


def test_giving_up_leaves_the_decision_about_skyrimnet_to_the_user(tree, monkeypatch, capsys):
    mod = tree["mod"]
    damaged_backup(tree)
    monkeypatch.setattr(mod, "skyrimnet_db_step", lambda st, choice=None: {"held": True, "reason": "your own play may be in it"})
    assert mod.main(["off", "--give-up"]) == 4
    said = capsys.readouterr()
    assert "--skyrimnet-db restore" in said.err and "VR is back to normal" not in said.err + said.out and "GIVEN UP" in said.out


def test_a_new_session_can_start_after_giving_up(tree):
    damaged_backup(tree)
    assert tree["mod"].main(["off", "--give-up"]) == 0
    tree["dll"].write_bytes(OC_BYTES)
    tree["settings"].write_text(json.dumps(SETTINGS, indent=3) + "\n", encoding="utf-8")
    tree["oc_plugin"].write_bytes(b"oc input plugin")
    assert tree["mod"].main(["on"]) == 0


def test_a_game_started_under_another_spelling_is_still_the_game(monkeypatch):
    """Windows runs `skyrimvr.exe` as well, and names the process like that."""
    mod = load()
    row = {"Id": 5, "ProcessName": "skyrimvr", "Path": "x", "StartTime": "y"}
    monkeypatch.setattr(mod, "IS_WINDOWS", True)
    monkeypatch.setattr(mod.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(row)))
    assert mod.read_processes() == [dict(row, ProcessName="SkyrimVR")]
    with pytest.raises(mod.Refused, match="SkyrimVR is running"):
        mod.game_idle()
