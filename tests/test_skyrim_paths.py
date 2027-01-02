"""Path discovery shared by the triage tools.

Both tools shipped with this machine's own Documents path baked into them, the
same defect skyrim-winner.js had. Worse, the folder they need has the same
multiple-candidate hazard as plugins.txt: a machine can carry a "Skyrim VR"
and a "Skyrim Special Edition" folder at once, and this install does. Picking
one silently means triaging the wrong game's logs and reporting a clean bill of
health for a log nobody was asking about.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from conftest import REPO

sys.path.insert(0, str(REPO / "tools"))
import skyrim_paths  # noqa: E402


@pytest.fixture(autouse=True)
def _unknown_runtime(tmp_path, monkeypatch):
    """The folder order depends on the runtime of the configured game folder; pin it to one with no exe (unknown)
    so these tests never read the machine's own install. Tests that need a runtime set their own."""
    (tmp_path / "no-exe").mkdir()
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(tmp_path / "no-exe"))


def game_with(tmp_path: Path, monkeypatch, *exes: str) -> Path:
    root = tmp_path / "game"
    root.mkdir()
    for exe in exes:
        (root / exe).write_bytes(b"")
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(root))
    return root


def make_games(tmp_path: Path, *games: str) -> Path:
    base = tmp_path / "My Games"
    for g in games:
        (base / g / "Logs" / "Script").mkdir(parents=True)
    base.mkdir(parents=True, exist_ok=True)
    return base


def test_single_candidate_wins_with_no_rivals(tmp_path):
    base = make_games(tmp_path, "Skyrim VR")
    chosen, others = skyrim_paths.find_game_dir("Logs/Script", base=base)
    assert chosen == base / "Skyrim VR" / "Logs" / "Script"
    assert others == []


def test_every_rival_candidate_is_reported(tmp_path):
    base = make_games(tmp_path, "Skyrim VR", "Skyrim Special Edition")
    chosen, others = skyrim_paths.find_game_dir("Logs/Script", base=base)
    assert chosen == base / "Skyrim VR" / "Logs" / "Script"
    assert others == [base / "Skyrim Special Edition" / "Logs" / "Script"]


def test_the_runtime_decides_and_vr_wins_only_when_it_is_unknown(tmp_path):
    # The toolkit serves SE, AE and VR alike: with the runtime unknown (no exe in the game folder, or both) the
    # fallback order puts VR first; the next tests show the game folder's exe deciding.
    base = make_games(tmp_path, "Skyrim Special Edition", "Skyrim VR")
    chosen, _ = skyrim_paths.find_game_dir("Logs/Script", base=base)
    assert chosen == base / "Skyrim VR" / "Logs" / "Script"


def test_an_se_game_folder_puts_the_se_folders_first(tmp_path, monkeypatch):
    game_with(tmp_path, monkeypatch, "SkyrimSE.exe")
    base = make_games(tmp_path, "Skyrim VR", "Skyrim Special Edition GOG")
    chosen, others = skyrim_paths.find_game_dir("Logs/Script", base=base)
    assert chosen == base / "Skyrim Special Edition GOG" / "Logs" / "Script"
    assert others == []                                    # VR's folder is another game's (4.5.0 review S2)


def test_a_vr_game_folder_puts_the_vr_folder_first(tmp_path, monkeypatch):
    game_with(tmp_path, monkeypatch, "SkyrimVR.exe")
    base = make_games(tmp_path, "Skyrim Special Edition", "Skyrim VR")
    chosen, _ = skyrim_paths.find_game_dir("Logs/Script", base=base)
    assert chosen == base / "Skyrim VR" / "Logs" / "Script"


def test_a_folder_with_both_exes_is_an_unknown_runtime(tmp_path, monkeypatch):
    game_with(tmp_path, monkeypatch, "SkyrimVR.exe", "SkyrimSE.exe")
    assert skyrim_paths.runtime_folders()[0] == "Skyrim VR"


def test_an_se_game_folder_with_nothing_found_names_the_se_path(tmp_path, monkeypatch):
    game_with(tmp_path, monkeypatch, "SkyrimSE.exe")
    base = tmp_path / "My Games"
    base.mkdir()
    chosen, _ = skyrim_paths.find_game_dir("SKSE", base=base)
    assert chosen == base / "Skyrim Special Edition" / "SKSE"


def test_an_unreadable_game_root_falls_back_to_the_unknown_order(tmp_path, monkeypatch):
    def broken(environ=None, toolkit=None):
        raise ValueError("bad paths file")
    monkeypatch.setattr(skyrim_paths, "game_root", broken)
    assert skyrim_paths.runtime_folders() == skyrim_paths.GAME_FOLDERS


def test_no_candidate_still_names_a_real_location(tmp_path):
    base = tmp_path / "My Games"
    base.mkdir()
    chosen, others = skyrim_paths.find_game_dir("Logs/Script", base=base)
    assert chosen == base / "Skyrim VR" / "Logs" / "Script"
    assert others == []


def test_env_override_beats_discovery(tmp_path, monkeypatch):
    base = make_games(tmp_path, "Skyrim VR")
    monkeypatch.setenv("PAPYRUS_LOG_DIR", "X:/explicit/logs")
    chosen, others = skyrim_paths.resolve_dir("PAPYRUS_LOG_DIR", "Logs/Script", base=base)
    assert chosen == Path("X:/explicit/logs")
    assert others == []


def test_ambiguity_warns_naming_winner_loser_and_the_override(tmp_path, capsys):
    base = make_games(tmp_path, "Skyrim VR", "Skyrim Special Edition")
    skyrim_paths.resolve_dir("PAPYRUS_LOG_DIR", "Logs/Script", base=base)
    err = capsys.readouterr().err
    assert "Skyrim VR" in err, "the warning must name the folder actually used"
    assert "Skyrim Special Edition" in err, "the warning must name the ignored folder"
    assert "PAPYRUS_LOG_DIR" in err, "the warning must say how to override the choice"


def test_an_unambiguous_choice_stays_silent(tmp_path, capsys):
    # A warning printed on every ordinary run is a warning nobody reads.
    base = make_games(tmp_path, "Skyrim VR")
    skyrim_paths.resolve_dir("PAPYRUS_LOG_DIR", "Logs/Script", base=base)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("source", ["environment", "paths file"])
def test_a_configured_vr_runtime_resolves_cross_runtime_ambiguity(tmp_path, monkeypatch, capsys, source):
    root = game_with(tmp_path, monkeypatch, "SkyrimVR.exe")
    if source == "paths file":
        toolkit = toolkit_with_env(tmp_path, f"SKYRIM_GAME_ROOT='{root.as_posix()}'\n")
        monkeypatch.setattr(skyrim_paths, "TOOLKIT_ROOT", toolkit)
        monkeypatch.delenv("SKYRIM_GAME_ROOT")
    base = make_games(tmp_path, "Skyrim VR", "Skyrim Special Edition")
    chosen, others = skyrim_paths.resolve_dir("PAPYRUS_LOG_DIR", "Logs/Script", base=base)
    assert chosen == base / "Skyrim VR" / "Logs" / "Script"
    assert others == [base / "Skyrim Special Edition" / "Logs" / "Script"]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("exe,games", [
    ("SkyrimVR.exe", ("Skyrim Special Edition", "Skyrim")),
    ("SkyrimSE.exe", ("Skyrim Special Edition", "Skyrim Special Edition GOG")),
])
def test_known_runtime_still_warns_when_discovery_has_rivals(tmp_path, monkeypatch, capsys, exe, games):
    game_with(tmp_path, monkeypatch, exe)
    base = make_games(tmp_path, *games)
    skyrim_paths.resolve_dir("PAPYRUS_LOG_DIR", "Logs/Script", base=base)
    err = capsys.readouterr().err
    assert "PAPYRUS_LOG_DIR" in err
    assert "SKYRIM_GAME_ROOT" not in err


# --------------------------------------------------------------------------
# game_root(): the guard's tool-lookup precedence, reusing its paths-file reader
# --------------------------------------------------------------------------

def toolkit_with_env(tmp_path, text=None, legacy=None):
    tk = tmp_path / "toolkit"
    (tk / ".claude").mkdir(parents=True)
    if text is not None:
        (tk / "skyrim-paths.env").write_text(text, encoding="utf-8")
    if legacy is not None:
        (tk / ".claude" / "skyrim-paths.env").write_text(legacy, encoding="utf-8")
    return tk


def test_game_root_defaults_to_the_toolkit_folder(tmp_path):
    tk = toolkit_with_env(tmp_path)
    assert skyrim_paths.game_root({}, toolkit=tk) == (tk, "the toolkit folder")


def test_game_root_reads_the_paths_file(tmp_path):
    tk = toolkit_with_env(tmp_path, "SKYRIM_GAME_ROOT='D:/Games/Skyrim Special Edition'\n")
    assert skyrim_paths.game_root({}, toolkit=tk) == (Path("D:/Games/Skyrim Special Edition"), "skyrim-paths.env")


def test_game_root_reads_the_legacy_paths_file_when_the_root_one_is_absent(tmp_path):
    tk = toolkit_with_env(tmp_path, legacy="SKYRIM_GAME_ROOT='E:/SkyrimVR'\n")
    assert skyrim_paths.game_root({}, toolkit=tk) == (Path("E:/SkyrimVR"), ".claude/skyrim-paths.env")


def test_game_root_environment_beats_the_paths_file(tmp_path):
    tk = toolkit_with_env(tmp_path, "SKYRIM_GAME_ROOT='D:/Games/SSE'\n")
    got = skyrim_paths.game_root({"SKYRIM_GAME_ROOT": "F:/Elsewhere"}, toolkit=tk)
    assert got == (Path("F:/Elsewhere"), "SKYRIM_GAME_ROOT")


def test_game_root_refuses_a_malformed_value_instead_of_falling_back(tmp_path):
    """A value the guard's reader refuses ($HOME expansion) must not quietly become 'the toolkit folder'."""
    tk = toolkit_with_env(tmp_path, "SKYRIM_GAME_ROOT=$HOME/Skyrim\n")
    with pytest.raises(ValueError, match="SKYRIM_GAME_ROOT"):
        skyrim_paths.game_root({}, toolkit=tk)


# --------------------------------------------------------------------------
# find_7zip(): SEVENZIP, then PATH (7z, 7zz, 7za), then Program Files
# --------------------------------------------------------------------------

def fake_exe(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / (name + (".exe" if sys.platform == "win32" else ""))
    p.write_text("", encoding="utf-8")
    p.chmod(0o755)
    return p


def test_sevenzip_override_wins(tmp_path):
    exe = fake_exe(tmp_path / "custom", "my7z")
    onpath = fake_exe(tmp_path / "bin", "7z")
    env = {"SEVENZIP": str(exe), "PATH": str(onpath.parent), "PATHEXT": ".EXE"}
    assert skyrim_paths.find_7zip(env) == (str(exe), "SEVENZIP")


def test_a_wrong_sevenzip_override_is_reported_not_replaced(tmp_path):
    """The user named one 7-Zip; quietly using another would test a binary nobody chose."""
    onpath = fake_exe(tmp_path / "bin", "7z")
    path, why = skyrim_paths.find_7zip({"SEVENZIP": str(tmp_path / "nope.exe"), "PATH": str(onpath.parent),
                                        "PATHEXT": ".EXE"})
    assert path is None and "SEVENZIP" in why and "nope.exe" in why


@pytest.mark.parametrize("names,expected", [(("7z", "7zz", "7za"), "7z"), (("7zz", "7za"), "7zz"), (("7za",), "7za")])
def test_path_lookup_takes_the_names_in_order(tmp_path, names, expected):
    for n in names:
        fake_exe(tmp_path / "bin", n)
    path, why = skyrim_paths.find_7zip({"PATH": str(tmp_path / "bin"), "PATHEXT": ".EXE",
                                        "ProgramFiles": str(tmp_path / "none")})
    assert path is not None and Path(path).stem.lower() == expected and why == "PATH ({})".format(expected)


def test_program_files_is_the_last_resort(tmp_path):
    pf = tmp_path / "Program Files"
    exe = fake_exe(pf / "7-Zip", "7z")
    if sys.platform != "win32":                       # the Program Files default is a Windows layout
        exe = exe.rename(exe.with_name("7z.exe"))
    env = {"PATH": str(tmp_path / "empty"), "PATHEXT": ".EXE", "ProgramFiles": str(pf)}
    assert skyrim_paths.find_7zip(env) == (str(exe), "Program Files")


def test_nothing_found_says_what_to_do(tmp_path):
    path, why = skyrim_paths.find_7zip({"PATH": str(tmp_path / "empty"), "PATHEXT": ".EXE",
                                        "ProgramFiles": str(tmp_path / "none")})
    assert path is None
    assert "SEVENZIP" in why and "installing-tools.md" in why and "26.00" in why


# --------------------------------------------------------------------------
# describe(): edition, exact version, store and mod manager, read from the game folder each time
# --------------------------------------------------------------------------

def program(version=""):
    """An executable that reports VERSION the way the game's own does, or nothing readable."""
    if not version:
        return b"MZ"
    return b"MZ" + "ProductVersion".encode("utf-16-le") + b"\0\0" * 2 + version.encode("utf-16-le") + b"\0" * 8


@pytest.fixture
def described(tmp_path, monkeypatch):
    """Describe a game folder holding FILES ({name: bytes}), with PATHS_FILE as the toolkit's recorded paths."""
    def run(files, paths_file=""):
        root = tmp_path / "game"
        for name, data in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        monkeypatch.setattr(skyrim_paths, "TOOLKIT_ROOT", toolkit_with_env(tmp_path, paths_file))
        return skyrim_paths.describe({"SKYRIM_GAME_ROOT": str(root)})
    return run


@pytest.mark.parametrize("files,edition,version", [
    ({"SkyrimSE.exe": program("1.5.97.0")}, "SE", "1.5.97"),
    ({"SkyrimSE.exe": program("1.6.318.0")}, "AE", "1.6.318"),
    ({"SkyrimSE.exe": program("1.7.104.0")}, "AE", "1.7.104"),
    ({"SkyrimVR.exe": program("1.4.15.0")}, "VR", "1.4.15"),
    ({"SkyrimSE.exe": program()}, "SE or AE", ""),
    ({"SkyrimVR.exe": program()}, "VR", ""),
    ({"SkyrimSE.exe": program("1.6.1170.0"), "SkyrimVR.exe": program("1.4.15.0")}, "", ""),
    ({"TESV.exe": program("1.9.32.0")}, "", ""),
])
def test_describe_reads_the_edition_and_version_from_the_program(described, files, edition, version):
    found = described(files)
    assert (found["edition"], found["version"]) == (edition, version)


@pytest.mark.parametrize("files,store", [
    (["steam_api64.dll"], "Steam"),
    (["steam_api64.dll", "Galaxy64.dll"], "Steam"),
    (["goggame-1711230643.info"], "GOG"),
    (["Galaxy64.dll"], "GOG"),
    (["EOSSDK-Win64-Shipping.dll"], "Epic"),
    (["appxmanifest.xml"], "Microsoft Store"),
    ([], ""),
])
def test_describe_names_the_store(described, files, store):
    assert described({"SkyrimSE.exe": program(), **{name: b"" for name in files}})["store"] == store


VORTEX = {"Data/vortex.deployment.json": b"{}"}


@pytest.mark.parametrize("files,mods,manager", [
    ({}, "mods", "Mod Organizer 2"),
    (VORTEX, "", "Vortex"),
    (VORTEX, "mods", "Mod Organizer 2"),
    ({}, "", "none detected"),
    # Mod Organizer 2 was removed after setup recorded it.
    (VORTEX, "gone", "Vortex"),
    ({}, "gone", "none detected"),
])
def test_describe_names_the_mod_manager(described, tmp_path, files, mods, manager):
    (tmp_path / "mods").mkdir()
    recorded = "SKYRIM_MO2_MODS='{}'\n".format((tmp_path / mods).as_posix() if mods else "")
    assert described({"SkyrimSE.exe": program(), **files}, recorded)["manager"] == manager


def test_the_command_prints_one_line_or_says_the_edition_is_unknown(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(skyrim_paths, "TOOLKIT_ROOT", toolkit_with_env(
        tmp_path, "SKYRIM_MO2_MODS='{}'\n".format(tmp_path.as_posix())))
    root = game_with(tmp_path, monkeypatch, "steam_api64.dll")
    assert skyrim_paths.main([]) == 2
    out, err = capsys.readouterr()
    assert out == "" and err.strip() == "the edition could not be read from the game folder"
    (root / "SkyrimSE.exe").write_bytes(program("1.6.1170.0"))
    assert skyrim_paths.main([]) == 0
    assert capsys.readouterr().out == "Skyrim AE 1.6.1170 (Steam), Mod Organizer 2\n"
    assert skyrim_paths.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"edition": "AE", "version": "1.6.1170", "store": "Steam",
                                                   "manager": "Mod Organizer 2"}


def test_a_paths_file_that_cannot_be_read_describes_nothing(described):
    assert described({"SkyrimSE.exe": program("1.5.97.0")}, "SKYRIM_MO2_MODS='C:/MO2/mods'\n")["edition"] == "SE"
    (skyrim_paths.TOOLKIT_ROOT / "skyrim-paths.env").write_bytes(b"# \xff\n")
    assert set(skyrim_paths.describe({}).values()) == {""}


# --------------------------------------------------------------------------
# runtime_file(): what a plugin of the running game wrote, wherever the mod manager put it
# --------------------------------------------------------------------------

@pytest.fixture
def mo2_game(tmp_path, monkeypatch):
    """A game with an MO2 instance: the mod `On` enabled, `Off` not. Returns write(folder, age in seconds)."""
    instance = tmp_path / "MO2"
    (instance / "profile").mkdir(parents=True)
    (instance / "profile" / "modlist.txt").write_text("+On\n-Off\n", encoding="utf-8")
    monkeypatch.setattr(skyrim_paths, "TOOLKIT_ROOT", toolkit_with_env(
        tmp_path, "SKYRIM_MO2_MODS='{0}/mods'\nSKYRIM_MO2_OVERWRITE='{0}/overwrite'\n"
                  "SKYRIM_LOADORDER_DIR='{0}/profile'\n".format(instance.as_posix())))
    root = game_with(tmp_path, monkeypatch, "SkyrimSE.exe")
    places = {"Data": root / "Data", "overwrite": instance / "overwrite",
              "On": instance / "mods" / "On", "Off": instance / "mods" / "Off"}

    def write(place, age):
        path = places[place] / "SKSE" / "port.json"
        path.parent.mkdir(parents=True)
        path.write_text(place, encoding="utf-8")
        os.utime(path, (1_800_000_000 - age,) * 2)
        return path
    write.profile = instance / "profile"
    return write


@pytest.mark.parametrize("newest", ["Data", "overwrite", "On"])
def test_runtime_file_takes_the_newest_copy_the_game_can_have_written(mo2_game, newest):
    assert skyrim_paths.runtime_file("SKSE/port.json") is None
    mo2_game("Off", 0)                                     # a mod that is switched off wrote nothing in this game
    copies = {place: mo2_game(place, 5 if place == newest else 50) for place in ("Data", "overwrite", "On")}
    assert skyrim_paths.runtime_file("SKSE/port.json") == copies[newest]


def test_runtime_file_still_reads_overwrite_when_the_enabled_mods_are_unknown(mo2_game):
    (mo2_game.profile / "modlist.txt").unlink()
    mo2_game("Data", 50)
    written = mo2_game("overwrite", 5)
    assert skyrim_paths.runtime_file("SKSE/port.json") == written


def test_runtime_file_without_mod_organizer_is_the_one_in_data(tmp_path, monkeypatch):
    monkeypatch.setattr(skyrim_paths, "TOOLKIT_ROOT", toolkit_with_env(tmp_path, ""))
    root = game_with(tmp_path, monkeypatch, "SkyrimVR.exe")
    assert skyrim_paths.runtime_file("SKSE/port.json") is None
    (root / "Data" / "SKSE").mkdir(parents=True)
    (root / "Data" / "SKSE" / "port.json").write_text("{}", encoding="utf-8")
    assert skyrim_paths.runtime_file("SKSE/port.json") == root / "Data" / "SKSE" / "port.json"
