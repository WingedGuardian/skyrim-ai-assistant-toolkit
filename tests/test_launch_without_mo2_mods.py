"""A game started from its own folder has none of Mod Organizer 2's mods, so a launcher must not let that pass as a test."""
import importlib.util
import json
import os
import sys

import pytest

from conftest import REPO

sys.path.insert(0, str(REPO / "tools"))
import skyrim_paths  # noqa: E402


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, REPO / "tools" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mo2(tmp_path, monkeypatch):
    """An install whose setup found a Mod Organizer 2 instance."""
    mods = tmp_path / "MO2" / "mods"
    mods.mkdir(parents=True)
    monkeypatch.setenv("SKYRIM_MO2_MODS", str(mods))
    monkeypatch.setattr(skyrim_paths, "inside_mo2", lambda: False)
    return mods


def test_the_reason_names_the_mods_folder_what_is_missing_and_both_ways_on(mo2):
    why = skyrim_paths.mo2_mods_missing()
    for part in (str(mo2), "none of those mods", "--without-mo2-mods", "nexusmods.com/skyrimspecialedition/mods/194830"):
        assert part in why, part


def test_nothing_is_said_without_mod_organizer(monkeypatch, tmp_path):
    monkeypatch.delenv("SKYRIM_MO2_MODS", raising=False)
    monkeypatch.setattr(skyrim_paths, "_all_recorded", lambda key: [])
    assert skyrim_paths.mo2_mods_missing() == ""
    assert skyrim_paths.mo2_gone() == ""


def test_an_instance_that_is_not_there_any_more_is_said_but_stops_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("SKYRIM_MO2_MODS", str(tmp_path / "gone"))
    assert skyrim_paths.mo2_mods_missing() == "" and str(tmp_path / "gone") in skyrim_paths.mo2_gone()


@pytest.mark.parametrize("recorded", [True, False], ids=["by setup", "by the environment"])
def test_one_of_several_instances_is_enough(mo2, monkeypatch, tmp_path, recorded):
    folders = [str(tmp_path / "gone"), str(mo2)]
    monkeypatch.setattr(skyrim_paths, "_all_recorded", lambda key: folders if recorded else [])
    monkeypatch.delenv("SKYRIM_MO2_MODS")
    if not recorded:
        monkeypatch.setenv("SKYRIM_MO2_MODS", os.pathsep.join(folders))
    assert str(mo2) in skyrim_paths.mo2_mods_missing() and skyrim_paths.mo2_gone() == ""


def test_what_setup_recorded_is_enough(mo2, monkeypatch):
    monkeypatch.delenv("SKYRIM_MO2_MODS")
    monkeypatch.setattr(skyrim_paths, "_all_recorded", lambda key: [str(mo2)] if key == "SKYRIM_MO2_MODS" else [])
    assert skyrim_paths.mo2_mods_missing()


def test_a_launcher_started_through_mod_organizer_sees_the_mods(mo2, monkeypatch):
    monkeypatch.setattr(skyrim_paths, "inside_mo2", lambda: True)
    assert skyrim_paths.mo2_mods_missing() == ""


@pytest.mark.parametrize("args, goes_on", [([], False), (["--without-mo2-mods"], True)])
def test_the_se_launcher_stops_before_it_joins_the_queue(mo2, monkeypatch, capsys, tmp_path, args, goes_on):
    launcher = load("skyrim_launch_mo2", "skyrim-launch.py")
    for name in ("SkyrimSE.exe", "skse64_loader.exe"):
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(launcher, "game_dir", lambda: tmp_path)
    reached = []

    def next_step():
        reached.append(True)
        raise launcher.Refused("far enough")
    monkeypatch.setattr(launcher, "refuse_running_game", next_step)
    assert launcher.main(["run", "--owner", "me", "--queue", *args]) == 2
    assert bool(reached) == goes_on and ("none of those mods" in capsys.readouterr().err) == (not goes_on)


@pytest.mark.parametrize("command", [["run", "--desktop", "background", "--owner", "me", "--queue"],
                                     ["launch", "--desktop", "background", "--owner", "me"]])
@pytest.mark.parametrize("extra, goes_on", [([], False), (["--without-mo2-mods"], True)])
def test_the_vr_launcher_stops_before_it_joins_the_queue_or_changes_anything(mo2, monkeypatch, capsys, command, extra, goes_on):
    launcher = load("vr_headless_mo2", "vr-headless.py")
    reached = []

    def next_step(*args, **kwargs):
        reached.append(True)
        raise launcher.Refused("far enough")
    for name in ("startup_wait", "wait_for_turn", "cmd_run", "cmd_launch"):
        monkeypatch.setattr(launcher, name, next_step)
    assert launcher.main([*command, *extra]) != 0
    text = capsys.readouterr()
    assert bool(reached) == goes_on and ("none of those mods" in text.err + text.out) == (not goes_on)


@pytest.mark.parametrize("command", [["status"], ["off"], ["stop"]])
def test_ending_and_restoring_never_ask_about_mod_organizer(mo2, monkeypatch, command):
    launcher = load("vr_headless_mo2_off", "vr-headless.py")
    monkeypatch.setattr(launcher.skyrim_paths, "mo2_mods_missing", lambda: pytest.fail("asked"))
    for name in ("cmd_status", "cmd_off", "cmd_stop"):
        monkeypatch.setattr(launcher, name, lambda *args, **kwargs: 0)
    assert launcher.main(command) == 0


def test_mod_organizer_is_named_before_a_loader_that_only_it_shows(mo2, monkeypatch, capsys, tmp_path):
    """Root Builder puts SKSE into the game folder only while Mod Organizer runs the game."""
    launcher = load("skyrim_launch_mo2_loader", "skyrim-launch.py")
    (tmp_path / "SkyrimSE.exe").write_bytes(b"")
    monkeypatch.setattr(launcher, "game_dir", lambda: tmp_path)
    assert launcher.main(["run", "--owner", "me", "--queue"]) == 2
    assert "none of those mods" in capsys.readouterr().err


def test_a_held_vr_run_is_continued_with_the_same_option(mo2, monkeypatch, capsys):
    launcher = load("vr_headless_mo2_hold", "vr-headless.py")
    for name in ("startup_wait", "wait_for_turn", "refuse_without_skse"):
        monkeypatch.setattr(launcher, name, lambda *args, **kwargs: {"turn": True})
    assert launcher.main(["run", "--desktop", "background", "--owner", "me", "--queue", "--hold", "--without-mo2-mods"]) == 10
    assert "--without-mo2-mods" in json.loads(capsys.readouterr().out)["next"]


def test_vr_without_skse_stops_before_the_queue(monkeypatch, capsys, tmp_path):
    launcher = load("vr_headless_no_skse", "vr-headless.py")
    monkeypatch.setattr(launcher.skyrim_paths, "mo2_mods_missing", lambda: "")
    monkeypatch.setattr(launcher.skyrim_paths, "game_root", lambda: (str(tmp_path), "test"))
    monkeypatch.setattr(launcher, "startup_wait", lambda: None)
    monkeypatch.setattr(launcher, "wait_for_turn", lambda *args, **kwargs: pytest.fail("queued"))
    assert launcher.main(["run", "--desktop", "background", "--owner", "me", "--queue"]) == 2
    assert "sksevr_loader.exe" in capsys.readouterr().err
