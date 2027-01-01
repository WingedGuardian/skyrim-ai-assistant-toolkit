"""A game started from its own folder has none of Mod Organizer 2's mods, so a launcher must not let that pass as a test."""
import importlib.util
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
    monkeypatch.setattr(skyrim_paths, "_recorded", lambda key: "")
    assert skyrim_paths.mo2_mods_missing() == ""
    monkeypatch.setenv("SKYRIM_MO2_MODS", str(tmp_path / "gone"))            # an instance removed since setup
    assert skyrim_paths.mo2_mods_missing() == ""


def test_what_setup_recorded_is_enough(mo2, monkeypatch):
    monkeypatch.delenv("SKYRIM_MO2_MODS")
    monkeypatch.setattr(skyrim_paths, "_recorded", lambda key: str(mo2) if key == "SKYRIM_MO2_MODS" else "")
    assert skyrim_paths.mo2_mods_missing()


def test_a_launcher_started_through_mod_organizer_sees_the_mods(mo2, monkeypatch):
    monkeypatch.setattr(skyrim_paths, "inside_mo2", lambda: True)
    assert skyrim_paths.mo2_mods_missing() == ""


@pytest.mark.parametrize("args, goes_on", [([], False), (["--without-mo2-mods"], True)])
def test_the_se_launcher_stops_before_it_joins_the_queue(mo2, monkeypatch, capsys, tmp_path, args, goes_on):
    launcher = load("skyrim_launch_mo2", "skyrim-launch.py")
    (tmp_path / "SkyrimSE.exe").write_bytes(b"")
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
