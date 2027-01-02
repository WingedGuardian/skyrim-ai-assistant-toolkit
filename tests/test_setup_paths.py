"""Behavioral tests for the paths setup.sh writes into CLAUDE.md.

Every test here is anchored to a bug this toolkit actually shipped. The
structural CI added in v3.6 cannot catch any of them: `setup.sh` is valid bash
in every case, and `setup-smoke` only checks that settings.json parses
afterwards -- it never looks at a single path setup.sh wrote.
"""

from __future__ import annotations

import re
import sys

import pytest

from conftest import REPO, claude_md, game_root_win, hook_python_lines, key_path, run_setup, write_mo2_ini


# ---------------------------------------------------------------- stock/Vortex

def test_stock_install_is_not_reported_as_mo2(game_dir):
    """The null case must stay null -- widening MO2 detection must not make a
    plain Vortex/stock install start claiming an instance."""
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    # Assert on the emitted "Mod manager" line, not the whole document: CLAUDE.md
    # documents MO2 in prose regardless of what was detected, so a naive
    # substring search over the file matches the docs and proves nothing.
    line = key_path(game_dir, "Mod manager")
    assert "stock layout" in line, f"expected the stock branch, got: {line!r}"
    assert "Mod Organizer 2" not in line


def test_game_root_is_a_windows_path_not_an_msys_path(game_dir):
    """Regression, v3.2.1: CLAUDE.md got `/c/Games/Skyrim` from bare `pwd`, a
    form Claude's file tools and PowerShell cannot open. It must be the
    `C:/Games/Skyrim` form.

    On Linux `pwd -W` does not exist and a POSIX path is correct, so this
    asserts only that the written root matches what setup.sh should have
    resolved -- which on Windows is the drive-letter form.
    """
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    expected = game_root_win(game_dir)
    line = key_path(game_dir, "Game root")
    assert expected in line, f"expected {expected!r} in: {line!r}"
    assert "{{GAME_ROOT}}" not in line


def test_no_placeholders_survive(game_dir):
    """Any `{{...}}` left in CLAUDE.md is a substitution that silently did
    nothing."""
    run_setup(game_dir)
    text = claude_md(game_dir)
    leftovers = [ln for ln in text.splitlines() if "{{" in ln and "}}" in ln]
    assert not leftovers, f"unsubstituted placeholders: {leftovers}"


def test_paths_are_not_backslash_corrupted(game_dir):
    """Regression, v3.2.1: `$LOCALAPPDATA` went into sed's replacement text
    unescaped, so `C:\\Users\\You\\AppData\\Local` came out `C:SERSYOUAPPDATAocal`.
    The corruption signature is a run of capitals with the separators eaten.
    """
    r = run_setup(game_dir, env_overrides={
        "LOCALAPPDATA": r"C:\Users\testuser\AppData\Local",
    })
    assert r.returncode == 0, r.stdout + r.stderr
    line = key_path(game_dir, "Load order")
    assert "SERS" not in line and "APPDATA" not in line, f"sed corruption: {line}"
    assert "Users/testuser/AppData/Local" in line, f"got: {line}"


# ---------------------------------------------------------------- portable MO2

def test_portable_mo2_instance_is_detected(portable_mo2):
    """Regression, v3.5.4: a Nolvus/Wabbajack portable instance was never
    found, so setup fell through to the stock branch and wrote Documents /
    %LOCALAPPDATA% paths that exist but that no MO2 profile uses."""
    game, inst, mods = portable_mo2
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    line = key_path(game, "Mod manager")
    assert "Mod Organizer 2" in line, f"portable instance not detected: {line!r}"
    text = claude_md(game)
    assert "Nolvus Awakening" in text, "profile not resolved"
    assert "MODS/mods" in text.replace("\\", "/"), "mods path not written"


def test_wabbajack_instance_one_folder_above_the_game_is_detected(tmp_path):
    """Issue #23: a Wabbajack list keeps its portable MO2 at the list root, with the game in `Stock Game` below it.
    Setup probed only %LOCALAPPDATA% and the game's siblings, reported no mod manager, and left mods/ and overwrite/
    (outside the game folder) out of the install-delete rule."""
    from conftest import make_game, make_mo2_tree

    lst = tmp_path / "MyList"
    game = make_game(lst, name="Stock Game", exe="SkyrimSE.exe")
    make_mo2_tree(lst, "Main")
    root = game_root_win(game)
    write_mo2_ini(lst / "ModOrganizer.ini", root, "Main", root.rsplit("/", 1)[0], byte_array=True)
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    line = key_path(game, "Mod manager")
    assert "Mod Organizer 2" in line, f"Wabbajack instance not detected: {line!r}"
    text = claude_md(game).replace("\\", "/")
    assert "MyList/mods" in text and "profiles/Main" in text, text


def test_every_profile_with_local_saves_is_declared(tmp_path):
    """Issue #23, second half: with LocalSaves=true MO2 keeps each profile's saves in <profile>/saves, and setup
    declared only the SELECTED profile (and only when it had its own INIs), so the list's other profiles' saves got
    no backup. Each such profile is now one SKYRIM_PROFILE_SAVES line; a profile without local saves is not."""
    from conftest import make_game, make_mo2_tree

    lst = tmp_path / "MyList"
    game = make_game(lst, name="Stock Game", exe="SkyrimSE.exe")
    make_mo2_tree(lst, "Main")
    profiles = lst / "profiles"
    (profiles / "Main" / "saves").mkdir()
    (profiles / "Other").mkdir()
    (profiles / "Other" / "settings.ini").write_text("[General]\nLocalSaves=true\n", encoding="utf-8")
    (profiles / "Plain").mkdir()
    (profiles / "Plain" / "settings.ini").write_text("[General]\nLocalSaves=false\n", encoding="utf-8")
    root = game_root_win(game)
    write_mo2_ini(lst / "ModOrganizer.ini", root, "Main", root.rsplit("/", 1)[0], byte_array=True)
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [l for l in (game / "skyrim-paths.env").read_text(encoding="utf-8").splitlines()
             if l.startswith("SKYRIM_PROFILE_SAVES=")]
    named = sorted(l.rstrip("'").replace("\\", "/").rsplit("/", 1)[-1] for l in lines)
    assert named == ["Main", "Other"], lines
    # The guard reads the same file: Other's saves folder is a save location now.
    sys.path.insert(0, str(REPO / "tools"))
    from skyguard import paths, writes
    env = paths.read_install(game.as_posix(), {})
    roots = paths.roots(game.as_posix(), game.as_posix(), env)
    assert writes.is_save((profiles / "Other" / "saves" / "a.ess").as_posix().lower(), roots)
    assert not writes.is_save((profiles / "Plain" / "saves" / "a.ess").as_posix().lower(), roots)


def test_portable_mo2_instance_path_is_normalized(portable_mo2):
    """Regression, v3.5.4: the sibling probe resolves through `..`, which wrote
    a correct-but-unreadable `STOCK GAME/../MO2` into CLAUDE.md."""
    game, inst, mods = portable_mo2
    run_setup(game)
    text = claude_md(game).replace("\\", "/")
    assert "/../" not in text, "unnormalized `..` left in an emitted path"


def test_profile_local_inis_win_over_documents(portable_mo2):
    """When the MO2 profile carries its own INIs and load order, CLAUDE.md must
    point at the profile -- not at Documents/My Games."""
    game, inst, mods = portable_mo2
    run_setup(game)
    cfg = key_path(game, "User INI configs").replace("\\", "/")
    assert "profiles/Nolvus Awakening" in cfg, f"got: {cfg}"
    assert "My Games" not in cfg, f"still pointing at Documents: {cfg}"


@pytest.mark.parametrize("value,used", [("false", False), ("False", False), ("true", True)])
def test_profile_inis_switched_off_in_mo2_are_not_used(portable_mo2, tmp_path, value, used):
    """MO2 can leave a profile's INI files behind when "profile-specific INI files" is switched off. The game then reads
    the ones in Documents, so an edit to the leftover files changes nothing."""
    game, _, mods = portable_mo2
    profile = mods / "profiles" / "Nolvus Awakening"
    (profile / "settings.ini").write_text("[General]\nLocalSettings={}\n".format(value), encoding="utf-8")
    r = run_setup(game, env_overrides=_windows_folders(tmp_path, "Skyrim Special Edition"))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_LOADORDER_DIR").endswith("/profiles/Nolvus Awakening")
    want = "/profiles/Nolvus Awakening" if used else "/Documents/My Games/Skyrim Special Edition"
    assert _recorded(game, "SKYRIM_CONFIG_DIR").endswith(want)
    assert want + "/" in key_path(game, "User INI configs")
    assert "INIs" not in key_path(game, "MO2 profile")


def test_an_update_that_moves_the_settings_folder_says_so_in_its_report(portable_mo2, tmp_path):
    """An update fills in CLAUDE.md before setup looks for the folders, and its report keeps the end of setup's output
    only. Setup must not correct CLAUDE.md itself: a rollback refuses a file that changed after the update wrote it."""
    from modding_harness import guarded_update
    game, _, mods = portable_mo2
    settings = mods / "profiles" / "Nolvus Awakening" / "settings.ini"
    settings.write_text("[General]\nLocalSettings=true\n", encoding="utf-8")
    env = _windows_folders(tmp_path, "Skyrim Special Edition")
    assert run_setup(game, env_overrides=env).returncode == 0
    filled_in = (game / "CLAUDE.md").read_bytes()
    settings.write_text("[General]\nLocalSettings=false\n", encoding="utf-8")
    r = run_setup(game, env_overrides=env, args=GUARDED)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    report = "\n".join(guarded_update._tail(r.stdout))
    assert "CLAUDE.md still names an older" in report
    assert _recorded(game, "SKYRIM_CONFIG_DIR").endswith("/My Games/Skyrim Special Edition")
    assert "settings {},".format(_recorded(game, "SKYRIM_CONFIG_DIR")) in report
    assert (game / "CLAUDE.md").read_bytes() == filled_in


@pytest.mark.parametrize("label,old,new,said", [
    ("User INI configs", "Skyrim VR/", "Skyrim VR/", False),
    ("User INI configs", "Skyrim VR/", "Skyrim VR MS/", True),           # a longer name that holds the current one
    ("Load order", "Skyrim VR/", "Skyrim Special Edition/", True),
], ids=["current", "other-settings-folder", "other-load-order-folder"])
def test_setup_says_when_the_filled_in_instructions_name_another_folder(tmp_path, label, old, new, said):
    from conftest import make_game
    game = make_game(tmp_path)
    env = _windows_folders(tmp_path, "Skyrim VR")
    assert run_setup(game, env_overrides=env, args=("--agent", "claude")).returncode == 0
    line = key_path(game, label)
    assert old in line
    doc = game / "CLAUDE.md"
    doc.write_bytes(doc.read_bytes().replace(line.encode("utf-8"), line.replace(old, new).encode("utf-8")))
    r = run_setup(game, env_overrides=env, args=("--agent", "claude"))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert ("CLAUDE.md still names an older" in r.stdout) is said


def test_byte_array_wrapping_is_unwrapped(portable_mo2):
    """Regression, v3.5.4: MO2 writes gamePath and selected_profile as
    `@ByteArray(...)`. Not unwrapping it meant the comparison could never match
    -- which also silently broke the documented MO2_INSTANCE_INI escape hatch."""
    game, inst, mods = portable_mo2
    run_setup(game)
    line = key_path(game, "Mod manager")
    # Assert the MO2 branch was actually taken AND that the profile -- which is
    # only readable by unwrapping @ByteArray(...) -- landed on that line.
    #
    # An earlier version of this test checked `"@ByteArray" not in claude_md()`
    # and `"Nolvus Awakening" in claude_md()`. The mutation gate proved both
    # pass vacuously when the unwrap is removed: detection then fails, so no MO2
    # block is written at all (hence no @ByteArray anywhere), and the profile
    # name still appears because it is part of the game directory path.
    assert "Mod Organizer 2" in line, f"@ByteArray broke detection: {line!r}"
    assert "Nolvus Awakening" in line, f"profile not unwrapped: {line!r}"
    assert "@ByteArray" not in claude_md(game), "QSettings wrapper leaked through"


def test_mo2_instance_ini_escape_hatch_works(portable_mo2, tmp_path):
    """The documented override must actually work -- it was broken by the same
    @ByteArray bug for as long as it was documented."""
    game, inst, mods = portable_mo2
    ini = inst / "MO2" / "ModOrganizer.ini"
    moved = inst / "Elsewhere" / "ModOrganizer.ini"
    moved.parent.mkdir(parents=True, exist_ok=True)
    moved.write_text(ini.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    ini.unlink()  # only reachable via the env override now
    r = run_setup(game, env_overrides={"MO2_INSTANCE_INI": str(moved).replace("\\", "/")})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Mod Organizer 2" in key_path(game, "Mod manager"), "escape hatch did not resolve"


# ---------------------------------------------------------------- global MO2

def test_global_mo2_with_plain_values_still_detected(global_mo2):
    """Guards the ini_get change: unwrapping @ByteArray must not regress the
    older plain-value format."""
    game, localapp, mods = global_mo2
    r = run_setup(game, env_overrides={"LOCALAPPDATA": str(localapp).replace("\\", "/")})
    assert r.returncode == 0, r.stdout + r.stderr
    line = key_path(game, "Mod manager")
    assert "Mod Organizer 2" in line, f"global instance with plain values missed: {line!r}"
    text = claude_md(game)
    assert "Default" in text


# ---------------------------------------------------------------- decoy

def test_sibling_instance_for_a_different_game_is_ignored(tmp_path):
    """Guards the widened sibling glob: an MO2 instance sitting beside the game
    but pointing at a *different* gamePath must not be adopted."""
    from conftest import make_game, make_mo2_tree

    game = make_game(tmp_path, name="SomeGame", exe="SkyrimSE.exe")
    make_mo2_tree(tmp_path / "MODS", "Decoy")
    write_mo2_ini(tmp_path / "MO2" / "ModOrganizer.ini",
                  "D:/Totally/Other/Game", "Decoy",
                  str(tmp_path / "MODS").replace("\\", "/"), byte_array=True)
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    line = key_path(game, "Mod manager")
    assert "stock layout" in line, f"adopted a decoy instance: {line!r}"


# ---------------------------------------------------- the hook paths file

def test_the_paths_file_survives_a_dollar_sign_in_the_install_path(tmp_path):
    """`$` and backtick are legal NTFS filename characters, and protect-bash.sh
    SOURCES this file on every Bash tool call. Written double-quoted, MEASURED: a real
    folder `C:/Games/My$Stuff/Skyrim VR` reached the guard as `C:/Games/My/Skyrim VR`
    -- matching nothing, so the install was silently UNGUARDED -- and a backtick in the
    path EXECUTED on every call. setup.sh's own validation could not catch either,
    because sourcing cleanly proves the file PARSES, not that it still says what was
    written.
    """
    from conftest import make_game
    game = make_game(tmp_path, name="My$Game")
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    env = (game / "skyrim-paths.env").read_text(encoding="utf-8")
    root_line = next(l for l in env.splitlines() if l.startswith("SKYRIM_GAME_ROOT="))
    assert "My$Game" in root_line, (
        f"the dollar sign was lost on the way to disk: {root_line!r}")

    # ...and it must still be there after the hook SOURCES it, which is the step that
    # actually mangled it.
    import subprocess as _sp
    from conftest import BASH as _BASH
    # SINGLE quotes around the path being sourced: this test's own install directory
    # contains a `$`, so a double-quoted path would have `$Game` expanded away by the
    # test's shell before `.` ever ran -- the test reproducing, on itself, the exact
    # defect it exists to catch.
    env_path = (game / "skyrim-paths.env").as_posix()
    got = _sp.run(
        [_BASH, "-c", ". '" + env_path + "'; printf '%s' \"$SKYRIM_GAME_ROOT\""],
        capture_output=True, text=True, timeout=60).stdout
    assert "My$Game" in got, f"sourcing mangled the path: {got!r}"


def test_setup_writes_a_usable_paths_file_for_the_hooks(game_dir):
    """`protect-bash.sh` guards a RESOLVED install root, not any path containing
    the word Skyrim -- which used to match the session scratchpad, this repo's own
    checkout and a downloaded zip. It derives one root from its own location and
    reads the rest from `skyrim-paths.env` at the toolkit root (v4; `.claude/` held it in 3.x).

    Asserting the FILE, not the log line: setup.sh printing "Wrote" proves nothing,
    and this suite exists because a CI job once ran setup.sh and then only checked
    that settings.json parsed.
    """
    import subprocess
    from conftest import BASH

    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr

    # v4: the file lives at the toolkit root (Plan 8 T7/T8).
    env = game_dir / "skyrim-paths.env"
    assert env.exists(), "setup.sh did not record the resolved paths for the hooks"
    body = env.read_text(encoding="utf-8")

    # It must SOURCE. A config bash cannot read leaves the hooks with only their
    # self-derived root -- the config directory would silently stop being guarded.
    sourced = subprocess.run([BASH, "-c", f'set -a; . "{env.as_posix()}"'],
                             capture_output=True, text=True, timeout=60)
    assert sourced.returncode == 0, f"paths file does not source: {sourced.stderr[:300]}"

    # And it must name THIS install, not a placeholder left unsubstituted.
    root = game_root_win(game_dir)
    # Single-quoted since v3.9: the file is SOURCED, and `$`/backtick are legal in a
    # Windows folder name. Assert the VALUE reaches the file, not one spelling of it.
    assert f"SKYRIM_GAME_ROOT='{root}'" in body, f"wrong or missing game root in:\n{body}"
    for key in ("SKYRIM_CONFIG_DIR", "SKYRIM_LOADORDER_DIR"):
        assert key in body, f"{key} missing from the paths file"
    assert "{{" not in body, f"an unsubstituted placeholder reached the paths file:\n{body}"


# ---------------------------------------------------------------- which Python the hooks get

# The Store alias starts ~135 ms slower than a regular install (MEASURED 2026-10-02), on every hook call.
STORE = "C:" + "\\".join(["", "Users", "testuser", "AppData", "Local", "Microsoft", "WindowsApps",
                         "PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0", "python.exe"])
REGULAR = "C:" + "\\".join(["", "Users", "testuser", "AppData", "Local", "Programs", "Python", "Python310",
                           "python.exe"])
OTHER = "C:/Python313/python.exe"


def _fwd(p):
    return p.replace(chr(92), "/")


@pytest.mark.parametrize("py,python,python3,expected,why", [
    (STORE, REGULAR, STORE, REGULAR, "`py -3` resolves to the Store alias; a regular `python` exists"),
    ("NONE", STORE, REGULAR, REGULAR, "no launcher; the regular install is only `python3`"),
    (REGULAR, OTHER, STORE, REGULAR, "first regular candidate wins when there are several"),
    (STORE, STORE, "NONE", STORE, "only the Store alias exists: it is still used, not refused"),
])
def test_hooks_prefer_a_regular_python_over_the_store_alias(game_dir, py, python, python3, expected, why):
    r = run_setup(game_dir, shim_path=True, env_overrides={
        "FAKE_PYTHON_EXE_py": py, "FAKE_PYTHON_EXE_python": python, "FAKE_PYTHON_EXE_python3": python3})
    assert r.returncode == 0, r.stdout + r.stderr
    lines = hook_python_lines(game_dir)
    assert len(lines) == 7, sorted(lines)
    for hook, line in lines.items():
        assert line == f"PY='{_fwd(expected)}'", f"{why}: {hook}: {line}"


# ---------------------------------------------------------------- MO2 roots for the guard (Plan 5 Task 6)

def _read_paths_config(game):
    import sys
    from conftest import REPO
    sys.path.insert(0, str(REPO / "tools"))
    from skyguard import paths
    return paths, paths.read_config(game / "skyrim-paths.env", {})


def test_setup_writes_the_mo2_roots_the_guard_reads(portable_mo2):
    """MO2 keeps every mod's real files in mods/ and overwrite/, OUTSIDE the install, so the delete guard can
    protect them only if setup records them. Read back the way the guard reads it (as data), not by grepping."""
    game, inst, mods = portable_mo2
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    paths, cfg = _read_paths_config(game)
    assert cfg.malformed == ()
    got_mods = [v.replace("\\", "/") for v in cfg.values("SKYRIM_MO2_MODS")]
    got_ow = [v.replace("\\", "/") for v in cfg.values("SKYRIM_MO2_OVERWRITE")]
    assert len(got_mods) == 1 and got_mods[0].endswith("MODS/mods"), got_mods
    assert len(got_ow) == 1 and got_ow[0].endswith("MODS/overwrite"), got_ow
    roots = paths.roots("", "", cfg)
    assert len(roots.mo2_dirs) == 2


def test_setup_writes_empty_mo2_roots_on_a_stock_install(game_dir):
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    body = (game_dir / "skyrim-paths.env").read_text(encoding="utf-8")
    assert "SKYRIM_MO2_MODS=''" in body and "SKYRIM_MO2_OVERWRITE=''" in body
    _, cfg = _read_paths_config(game_dir)
    assert cfg.malformed == () and cfg.values("SKYRIM_MO2_MODS") == []


def test_setup_without_node_prints_instructions_and_never_runs_a_package_manager(game_dir, tmp_path):
    """setup.sh used to `winget install` Node when it was missing: a package install nobody asked
    for, from a script whose job is to write config. A tripwire `winget` on PATH logs any call."""
    import os
    from conftest import BIN
    trip = tmp_path / "tripbin"
    trip.mkdir()
    log = tmp_path / "winget.log"
    stub = trip / "winget"
    stub.write_text('#!/bin/bash\necho "winget $*" >> "' + log.as_posix() + '"\nexit 97\n',
                    newline="\n")
    stub.chmod(0o755)
    path = os.pathsep.join([str(trip), str(BIN), os.environ["PATH"]])
    # The launcher's earlier PATH tripwire also writes here. An intentional
    # mutation must fail this assertion without contaminating other workers.
    r = run_setup(game_dir, env_overrides={"PATH": path, "FAKE_WHICH_MISSING": "node",
                                          "HARNESS_TRIPWIRE_LOG": log.as_posix()})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Node.js not found" in r.stdout, r.stdout
    # printed as instructions, in the authorization-aware form (tests/test_install_hints.py)
    assert "winget install --id OpenJS.NodeJS.LTS --exact --version 24.19.0 --no-upgrade" in r.stdout
    attempts = log.read_text().splitlines() if log.exists() else []
    attempts = [line for line in attempts if line not in ("dotnet --version", "dotnet --list-sdks")]
    assert not attempts, "setup.sh ran a package manager: " + repr(attempts)


# ---------------------------------------------------------------- Codex (Plan 4 Task 11)

import json
import shutil
import subprocess
import sys

from conftest import BASH, REPO, make_game

WIN = sys.platform == "win32"
windows_only = pytest.mark.skipif(not WIN, reason="the toolkit's Codex hooks are rendered on Windows only")
BS = chr(92)
ENTRY_PS1 = (".codex", "hooks", "skyguard-entry.ps1")
ENTRY_SH = (".codex", "hooks", "skyguard-entry.sh")
RENDERER = REPO / "tools" / "skyguard" / "codex_definitions.py"
TEMPLATE = REPO / "agent" / "targets" / "codex" / "hooks.json"
# A quote in the interpreter's folder: PowerShell must get it as '' and bash as '\''.
QUOTED_PY = "C:" + BS.join(["", "Users", "o'neil", "Python312", "python.exe"])


def _posix_root(game):
    return subprocess.run([BASH, "-c", "pwd"], cwd=str(game), capture_output=True, text=True,
                          check=True).stdout.strip()


def _ps_exe():
    return shutil.which("pwsh") or shutil.which("powershell")


def _ps_string_value(path, var):
    """The value PowerShell's own parser gives `$<var> = '...'` in the file (parsed, never executed)."""
    ps = _ps_exe()
    if not ps:
        pytest.skip("no PowerShell to parse the entry with")
    script = ("$t=$null;$e=$null;$a=[System.Management.Automation.Language.Parser]::ParseFile('"
              + str(path).replace("'", "''") + "',[ref]$t,[ref]$e); if ($e.Count) { exit 3 }; "
              "$n=$a.FindAll({param($x) $x -is [System.Management.Automation.Language.AssignmentStatementAst]"
              " -and $x.Left.VariablePath.UserPath -eq '" + var + "'}, $true)[0]; "
              "[Console]::Out.Write($n.Right.Expression.Value)")
    r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"PowerShell cannot parse {path}: {r.stdout}{r.stderr}"
    return r.stdout


def _sh_value(path, var):
    """What bash makes of the file's `<var>='...'` line."""
    line = next(l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith(var + "="))
    return subprocess.run([BASH, "-c", line + '\nprintf "%s" "$' + var + '"'],
                          capture_output=True, text=True, timeout=60).stdout


def test_setup_configures_the_codex_entry_scripts(game_dir):
    r = run_setup(game_dir, shim_path=True, env_overrides={"FAKE_PYTHON_EXE": QUOTED_PY})
    assert r.returncode == 0, r.stdout + r.stderr
    want = _fwd(QUOTED_PY)
    ps1, sh = game_dir.joinpath(*ENTRY_PS1), game_dir.joinpath(*ENTRY_SH)
    for f in (ps1, sh):
        text = f.read_text(encoding="utf-8")
        assert "{{PYTHON_PATH}}" not in text and "{{BASH_PATH}}" not in text, f"placeholder left in {f.name}"
    assert _sh_value(sh, "PY") == want
    bash_sh = _sh_value(sh, "BASH_EXE")
    assert bash_sh and not bash_sh.startswith("{{")
    if WIN:
        assert ":/" in bash_sh, f"the PowerShell side cannot use an MSYS bash path: {bash_sh!r}"
    assert _ps_string_value(ps1, "PY") == want, "PowerShell reads a different interpreter path"
    assert _ps_string_value(ps1, "BASHEXE") == bash_sh


def test_rerunning_setup_repairs_the_codex_entries_interpreter(game_dir):
    """Python moved after setup: a re-run must rewrite the entries' $PY / PY lines, as it does the Claude
    hooks', or the Codex hooks deny everything while setup says "Already configured"."""
    assert run_setup(game_dir, shim_path=True, env_overrides={"FAKE_PYTHON_EXE": OTHER}).returncode == 0
    r = run_setup(game_dir, shim_path=True, env_overrides={"FAKE_PYTHON_EXE": QUOTED_PY})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Updated interpreter: .codex/hooks/skyguard-entry.ps1" in r.stdout, r.stdout
    assert _sh_value(game_dir.joinpath(*ENTRY_SH), "PY") == _fwd(QUOTED_PY)
    assert _ps_string_value(game_dir.joinpath(*ENTRY_PS1), "PY") == _fwd(QUOTED_PY)


@windows_only
def test_setup_fills_the_codex_definitions_with_the_install_root(game_dir):
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    raw = game_dir.joinpath(".codex", "hooks.json").read_text(encoding="utf-8")
    assert "{{" not in raw
    root, posix = game_root_win(game_dir), _posix_root(game_dir)
    handlers = [h for groups in json.loads(raw)["hooks"].values() for g in groups for h in g["hooks"]]
    assert len(handlers) == 2
    for h in handlers:
        assert f'"{root}/.codex/hooks/skyguard-entry.ps1"' in h["commandWindows"], h["commandWindows"]
        assert f'"{posix}/.codex/hooks/skyguard-entry.sh"' in h["command"], h["command"]
    # Byte for byte what the frozen renderer gives for this root: a re-implementation that differs by a
    # slash or a space is a different hash in Codex, and every approval silently stops applying.
    out = game_dir.parent / "direct.json"
    d = subprocess.run([sys.executable, str(RENDERER), "render", "--template", str(TEMPLATE),
                        "--root-win", root, "--root-posix", posix, "--out", str(out)],
                       capture_output=True, text=True, timeout=60)
    assert d.returncode == 0, d.stderr
    assert game_dir.joinpath(".codex", "hooks.json").read_bytes() == out.read_bytes()


@windows_only
def test_setup_renders_definitions_deterministically(tmp_path):
    game = make_game(tmp_path, name="Skyrim VR")
    assert run_setup(game).returncode == 0
    first = game.joinpath(".codex", "hooks.json").read_bytes()
    again = run_setup(game)
    assert "Already configured: .codex/hooks.json" in again.stdout, again.stdout
    assert game.joinpath(".codex", "hooks.json").read_bytes() == first
    # A second install at the SAME path from a different shell environment (the PATH shims first).
    shutil.rmtree(game)
    game = make_game(tmp_path, name="Skyrim VR")
    assert run_setup(game, shim_path=True).returncode == 0
    assert game.joinpath(".codex", "hooks.json").read_bytes() == first


def test_setup_warns_when_codex_definitions_point_elsewhere(game_dir):
    defs = game_dir / ".codex" / "hooks.json"
    elsewhere = TEMPLATE.read_text(encoding="utf-8").replace(
        "{{CODEX_ROOT_POSIX}}", "/d/Elsewhere/Skyrim VR").replace("{{CODEX_ROOT}}", "D:/Elsewhere/Skyrim VR")
    defs.write_bytes(elsewhere.encode("utf-8"))
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WARNING: .codex/hooks.json points at D:/Elsewhere/Skyrim VR" in r.stdout, r.stdout
    assert "Re-extract the toolkit zip" in r.stdout and "/hooks" in r.stdout
    assert defs.read_bytes() == elsewhere.encode("utf-8"), "setup rewrote definitions it was told not to"


@pytest.mark.parametrize("ch", [
    "$", "%", "!", "`",
    pytest.param('"', marks=pytest.mark.skipif(WIN, reason="not a legal Windows file name character")),
    pytest.param(BS, marks=[pytest.mark.skipif(WIN, reason="a separator on Windows"), pytest.mark.xfail(
        strict=True, reason="KNOWN LIMITATION, fails CLOSED (Linux CI run 38187755448): the guard's path model reads "
        "every backslash as a separator, so a POSIX install folder named with one cannot be represented; setup "
        "exits 1 and says the guard refuses every command. strict: a fix turns this red until the mark goes")]),
], ids=["dollar", "percent", "bang", "backtick", "quote", "backslash"])
def test_setup_refuses_a_root_it_cannot_put_in_json(tmp_path, ch):
    """cmd.exe expands %X% / !X! and bash $X / `X` inside the hook's quoted path; a hook that cannot start
    lets the command RUN. The Codex side stays unconfigured, loudly; Claude's side still configures."""
    game = make_game(tmp_path, name="Sky" + ch + "rim")
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "{{CODEX_ROOT}}" in game.joinpath(".codex", "hooks.json").read_text(encoding="utf-8")
    assert not game.joinpath(".codex", "hooks.json.new").exists()
    assert "NOT CONFIGURED" in r.stdout, r.stdout
    if WIN:
        assert "CODEX HOOKS NOT CONFIGURED" in r.stdout and "the install root contains" in r.stdout, r.stdout
    assert "Codex users: Codex runs these hooks only after you approve them" not in r.stdout
    assert "{{GAME_ROOT}}" not in claude_md(game), "the Claude side must still configure"


def _key_lines(text):
    return [l for l in text.splitlines() if l.startswith(
        ("- **Game root", "- **User INI configs", "- **Load order", "- **Mod manager", "- **MO2"))]


@pytest.mark.parametrize("layout", ["stock", "mo2"])
def test_agents_md_gets_the_same_paths_as_claude_md(request, layout):
    game = (request.getfixturevalue("game_dir") if layout == "stock"
            else request.getfixturevalue("portable_mo2")[0])
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    agents = (game / "AGENTS.md").read_text(encoding="utf-8")
    assert "{{" not in agents, [l for l in agents.splitlines() if "{{" in l]
    want = _key_lines(claude_md(game))
    assert len(want) >= 4, want
    assert _key_lines(agents) == want


@windows_only
def test_setup_prints_the_codex_approval_step(game_dir):
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    for part in ("Codex users: Codex runs these hooks only after you approve them.",
                 "/hooks, and approve the 2 Skyrim toolkit hooks. Until then NOTHING is checked",
                 "Check any time with: bash tools/hook-canary.sh"):
        assert part in r.stdout, part


SUBFOLDER_LINE = ("Start Codex in the game folder. Subfolder loading is version-dependent: it worked in an isolated "
                  "0.162.1 probe. Verify the live banner and canary before relying on hooks.")
HISTORICAL_SUBFOLDER_LINE = ("Start Codex in the game folder itself, never a subfolder: from a subfolder no hook runs, "
                             "and Codex does not tell you.")


@windows_only   # the line is printed only once Codex is configured, which is Windows-only (Linux CI 38187755448)
def test_setup_tells_the_user_to_start_codex_in_the_game_folder(game_dir):
    r = run_setup(game_dir)
    assert r.returncode == 0, r.stdout + r.stderr
    assert SUBFOLDER_LINE in " ".join(r.stdout.split()), r.stdout
    assert HISTORICAL_SUBFOLDER_LINE not in " ".join(r.stdout.split()), r.stdout


@pytest.mark.parametrize("rel", ["README.md", "CHANGELOG.md", "agent/instructions/codex.md"])
def test_the_codex_subfolder_warning_is_in_the_docs(rel):
    text = " ".join((REPO / rel).read_text(encoding="utf-8").split())
    if rel == "CHANGELOG.md":
        # v4.0.0's notes carry the current, version-dependent guidance, never the old absolute "no hook runs" claim.
        assert "start Codex in the game folder" in text and "it depends on the version" in text, rel
        assert HISTORICAL_SUBFOLDER_LINE not in text, rel
    else:
        assert SUBFOLDER_LINE in text, rel
        assert HISTORICAL_SUBFOLDER_LINE not in text, rel


@windows_only
def test_a_rerun_from_a_differently_cased_folder_is_not_a_moved_install(tmp_path):
    """Windows paths are case-insensitive: re-running setup from a cwd typed in another case must not warn
    that the install moved. The comparison is case-folded; the rendered path keeps its case."""
    game = make_game(tmp_path, name="Skyrim VR")
    assert run_setup(game).returncode == 0
    first = game.joinpath(".codex", "hooks.json").read_bytes()
    r = run_setup(type(game)(str(game).swapcase()))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "points at" not in r.stdout, r.stdout
    assert "Already configured: .codex/hooks.json" in r.stdout, r.stdout
    assert game.joinpath(".codex", "hooks.json").read_bytes() == first


def test_a_hand_set_path_survives_a_rerun_and_can_be_reset(tmp_path):
    """Review round 2: a hand-set SKYRIM_MO2_MODS reset to '' on any re-run, and that folder stopped being guarded."""
    from conftest import make_game
    game = make_game(tmp_path)
    assert run_setup(game).returncode == 0
    env = game / "skyrim-paths.env"
    mods = tmp_path / "hand-set-mods"
    mods.mkdir()
    text = env.read_text(encoding="utf-8")
    env.write_text(re.sub(r"(?m)^SKYRIM_MO2_MODS=.*$", "SKYRIM_MO2_MODS='{}'".format(mods.as_posix()), text),
                   encoding="utf-8")
    r = run_setup(game)
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"(?m)^SKYRIM_MO2_MODS='{}'$".format(re.escape(mods.as_posix())), env.read_text(encoding="utf-8"))
    assert "keeping the path you set by hand" in r.stdout + r.stderr
    r = run_setup(game, env_overrides={"SKYRIM_PREFER_DETECTED": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"(?m)^SKYRIM_MO2_MODS=''$", env.read_text(encoding="utf-8"))


def test_a_path_setup_wrote_itself_follows_what_it_detects_now(tmp_path):
    """A profile switch or a moved Documents, with the old folder still there: keeping it leaves the new one unguarded."""
    from conftest import make_game
    game = make_game(tmp_path)
    assert run_setup(game).returncode == 0
    env = game / "skyrim-paths.env"
    old = tmp_path / "old-profile"
    old.mkdir()
    text = env.read_text(encoding="utf-8")
    for pattern in (r"(?m)^SKYRIM_MO2_MODS=.*$", r"(?m)^# detected SKYRIM_MO2_MODS=.*$"):
        assert re.search(pattern, text), pattern
    text = re.sub(r"(?m)^(# detected )?SKYRIM_MO2_MODS=.*$",
                  lambda m: "{}SKYRIM_MO2_MODS='{}'".format(m.group(1) or "", old.as_posix()), text)
    env.write_text(text, encoding="utf-8")
    assert run_setup(game).returncode == 0
    assert re.search(r"(?m)^SKYRIM_MO2_MODS=''$", env.read_text(encoding="utf-8"))


def test_a_file_from_before_the_detected_lines_follows_detection(tmp_path):
    from conftest import make_game
    game = make_game(tmp_path)
    assert run_setup(game).returncode == 0
    env = game / "skyrim-paths.env"
    old = tmp_path / "old-profile"
    old.mkdir()
    text = re.sub(r"(?m)^# detected .*\n", "", env.read_text(encoding="utf-8"))
    env.write_text(re.sub(r"(?m)^SKYRIM_MO2_MODS=.*$", "SKYRIM_MO2_MODS='{}'".format(old.as_posix()), text),
                   encoding="utf-8")
    assert run_setup(game).returncode == 0
    assert re.search(r"(?m)^SKYRIM_MO2_MODS=''$", env.read_text(encoding="utf-8"))


def test_a_hand_set_path_that_is_not_a_folder_is_not_kept(tmp_path):
    from conftest import make_game
    game = make_game(tmp_path)
    assert run_setup(game).returncode == 0
    env = game / "skyrim-paths.env"
    text = env.read_text(encoding="utf-8")
    env.write_text(re.sub(r"(?m)^SKYRIM_MO2_MODS=.*$", "SKYRIM_MO2_MODS='{}/gone'".format(tmp_path.as_posix()), text),
                   encoding="utf-8")
    assert run_setup(game).returncode == 0
    assert re.search(r"(?m)^SKYRIM_MO2_MODS=''$", env.read_text(encoding="utf-8"))


@pytest.mark.parametrize("legacy", [False, True])
def test_setup_preserves_extra_save_folders(tmp_path, legacy):
    from conftest import make_game
    game = make_game(tmp_path)
    config = game / (".claude/skyrim-paths.env" if legacy else "skyrim-paths.env")
    config.parent.mkdir(parents=True, exist_ok=True)
    extra = [
        (tmp_path / "Extra $Saves").as_posix(),
        (tmp_path / "Player's Saves \u0141\u00f3d\u017a").as_posix(),
    ]
    quote = lambda value: "'" + value.replace("'", "'\\''") + "'"
    config.write_text("".join(f"SKYRIM_SAVE_DIRS={quote(path)}\n" for path in extra), encoding="utf-8")

    for _ in range(2):
        r = run_setup(game)
        assert r.returncode == 0, r.stdout + r.stderr
        _, recorded = _read_paths_config(game)
        assert recorded.file["SKYRIM_SAVE_DIRS"] == tuple(extra)


@pytest.mark.parametrize("original", [b'SKYRIM_SAVE_DIRS="$UNRESOLVED_SAVE_FOLDER"\n', b"# \xff\n"],
                         ids=["invalid-value", "not-utf8"])
def test_setup_keeps_paths_file_when_extra_save_folders_cannot_be_read(tmp_path, original):
    from conftest import make_game
    game = make_game(tmp_path)
    config = game / "skyrim-paths.env"
    config.write_bytes(original)

    r = run_setup(game)
    assert r.returncode != 0, r.stdout + r.stderr
    assert "Could not read the configured SKYRIM_SAVE_DIRS" in r.stdout + r.stderr
    assert config.read_bytes() == original


# ---------------------------------------------------------------- SE/AE store builds (parity audit 2026-12-09)

def _loadorder_dir(game):
    line = next(l for l in (game / "skyrim-paths.env").read_text(encoding="utf-8").splitlines()
                if l.startswith("SKYRIM_LOADORDER_DIR="))
    return line.split("=", 1)[1].strip("'\"").replace("\\", "/")


@pytest.mark.parametrize("marker,folder", [
    ("goggame-1711230643.info", "Skyrim Special Edition GOG"),
    ("Galaxy64.dll", "Skyrim Special Edition GOG"),
    ("EOSSDK-Win64-Shipping.dll", "Skyrim Special Edition EPIC"),
    ("appxmanifest.xml", "Skyrim Special Edition MS"),
    (None, "Skyrim Special Edition"),
])
def test_se_store_builds_get_their_own_folder(tmp_path, marker, folder):
    """The GOG, Epic and Game Pass builds of SE/AE write under 'Skyrim Special Edition GOG' / '... EPIC' / '... MS' (SKSE64
    SAVE_FOLDER_NAME); setup wrote the Steam name, so plugins.txt was looked for where it does not exist."""
    from conftest import make_game
    game = make_game(tmp_path, exe="SkyrimSE.exe")
    if marker:
        (game / marker).write_bytes(b"")
    local = tmp_path / "Local"
    local.mkdir()
    r = run_setup(game, env_overrides={"LOCALAPPDATA": str(local)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert _loadorder_dir(game).endswith("/" + folder), _loadorder_dir(game)


def test_a_steam_build_with_a_stray_store_file_keeps_the_steam_folder(tmp_path):
    from conftest import make_game
    game = make_game(tmp_path, exe="SkyrimSE.exe")
    (game / "steam_api64.dll").write_bytes(b"")
    (game / "Galaxy64.dll").write_bytes(b"")
    local = tmp_path / "Local"
    local.mkdir()
    r = run_setup(game, env_overrides={"LOCALAPPDATA": str(local)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert _loadorder_dir(game).endswith("/Skyrim Special Edition"), _loadorder_dir(game)


def test_an_existing_store_folder_decides_when_no_store_file_is_present(tmp_path):
    from conftest import make_game
    game = make_game(tmp_path, exe="SkyrimSE.exe")
    local = tmp_path / "Local"
    (local / "Skyrim Special Edition EPIC").mkdir(parents=True)
    r = run_setup(game, env_overrides={"LOCALAPPDATA": str(local)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert _loadorder_dir(game).endswith("/Skyrim Special Edition EPIC"), _loadorder_dir(game)


def _recorded(game, key):
    """What setup wrote for KEY, read by the guard's own reader."""
    return _read_paths_config(game)[1].first(key).replace("\\", "/")


def _windows_folders(tmp_path, *my_games, local=()):
    """Environment for a setup run with its own Documents and %LOCALAPPDATA%: My Games holds the folders MY_GAMES."""
    from test_setup_agent import path_with, stub_bin
    documents = tmp_path / "Documents"
    for base, names in ((documents / "My Games", my_games), (tmp_path / "Local", local)):
        base.mkdir(parents=True, exist_ok=True)
        for name in names:
            (base / name).mkdir(exist_ok=True)
    stub = stub_bin(tmp_path, powershell="printf '%s\\r\\n' '{}'".format(documents.as_posix()))
    return {"LOCALAPPDATA": str(tmp_path / "Local"), "PATH": path_with(stub)}


@pytest.mark.parametrize("existing,folder", [
    ((), "Skyrim Special Edition MS"),
    (("Skyrim Special Edition",), "Skyrim Special Edition"),
    (("Skyrim Special Edition", "Skyrim Special Edition MS"), "Skyrim Special Edition MS"),
], ids=["never-started", "only-the-steam-name", "both"])
def test_game_pass_gets_its_own_folder(tmp_path, existing, folder):
    """Game Pass writes under 'Skyrim Special Edition MS'. An install that only has the Steam-named folders keeps them."""
    from conftest import make_game
    game = make_game(tmp_path, exe="SkyrimSE.exe")
    (game / "appxmanifest.xml").write_bytes(b"")
    r = run_setup(game, env_overrides=_windows_folders(tmp_path, *existing, local=existing))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Skyrim SE or AE (Microsoft Store), no mod manager detected" in r.stdout
    assert _recorded(game, "SKYRIM_LOADORDER_DIR").endswith("/Local/" + folder)
    for key in ("SKYRIM_DOCUMENTS_DIR", "SKYRIM_CONFIG_DIR"):
        assert _recorded(game, key).endswith("/Documents/My Games/" + folder), key


# ---------------------------------------------------------------- which edition, when the game folder does not show it

GUARDED = ("--agent", "claude", "--guarded-update-python", sys.executable)


def _both_exes(tmp_path, recorded=None):
    """A game folder holding both programs; RECORDED is the My Games folder an earlier setup wrote down."""
    from conftest import make_game
    game = make_game(tmp_path, exe="SkyrimVR.exe")
    (game / "SkyrimSE.exe").write_bytes(b"")
    if recorded:
        documents = (tmp_path / "Documents" / "My Games" / recorded).as_posix()
        (game / "skyrim-paths.env").write_text(
            "SKYRIM_DOCUMENTS_DIR='{0}'\n# detected SKYRIM_DOCUMENTS_DIR='{0}'\n".format(documents), encoding="utf-8")
    return game


def test_both_exes_without_a_terminal_stops_and_names_the_switch(tmp_path):
    """Setup took such a folder for Skyrim VR, and every tool then read the other game's logs and load order."""
    game = _both_exes(tmp_path)
    env = _windows_folders(tmp_path, "Skyrim VR", "Skyrim Special Edition")
    r = run_setup(game, env_overrides=env)
    assert r.returncode == 1, r.stdout[-1500:]
    assert "SKYRIM_EDITION=se bash setup.sh (or SKYRIM_EDITION=vr)" in r.stderr
    assert not (game / "skyrim-paths.env").exists()
    # The same folder when a toolkit update runs setup: stopping would mark the install broken.
    r = run_setup(game, env_overrides=env, args=GUARDED)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_DOCUMENTS_DIR").endswith("/Skyrim VR")


@pytest.mark.parametrize("edition,folder", [("se", "Skyrim Special Edition"), ("sse", "Skyrim Special Edition"), ("VR", "Skyrim VR")])
def test_the_edition_switch_beats_what_was_recorded(tmp_path, edition, folder):
    other = "Skyrim Special Edition" if folder == "Skyrim VR" else "Skyrim VR"
    game = _both_exes(tmp_path, recorded=other)
    env = _windows_folders(tmp_path, "Skyrim VR", "Skyrim Special Edition")
    r = run_setup(game, env_overrides={**env, "SKYRIM_EDITION": edition})
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_DOCUMENTS_DIR").endswith("/" + folder)
    assert _recorded(game, "SKYRIM_LOADORDER_DIR").endswith("/Local/" + folder)


@pytest.mark.parametrize("args", [(), GUARDED], ids=["setup", "toolkit-update"])
@pytest.mark.parametrize("recorded", ["Skyrim Special Edition", "Skyrim Special Edition GOG", "Skyrim VR"])
def test_both_exes_keep_the_edition_setup_chose_before(tmp_path, recorded, args):
    game = _both_exes(tmp_path, recorded=recorded)
    env = _windows_folders(tmp_path, "Skyrim VR", "Skyrim Special Edition", "Skyrim Special Edition GOG")
    r = run_setup(game, env_overrides=env, args=args)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_DOCUMENTS_DIR").endswith("/My Games/" + recorded)
    assert _recorded(game, "SKYRIM_LOADORDER_DIR").endswith("/Local/" + recorded)


@pytest.mark.parametrize("line", [
    "SKYRIM_DOCUMENTS_DIR='{}'  # the one I play",
    "export SKYRIM_DOCUMENTS_DIR=\"{}\" # it's the one I play",
    "SKYRIM_DOCUMENTS_DIR='{}/' ",
    "SKYRIM_DOCUMENTS_DIR={escaped} # the one I play",
], ids=["comment", "double-quoted", "trailing-space", "unquoted"])
def test_an_update_keeps_the_edition_of_a_line_edited_by_hand(tmp_path, line):
    """The guard reads each of these lines. Setup did not recognise the folder name in them, and the update turned the
    install into Skyrim VR."""
    from skyguard import paths
    game = _both_exes(tmp_path)
    env = _windows_folders(tmp_path, "Skyrim VR", "Skyrim Special Edition")
    folder = (tmp_path / "Documents" / "My Games" / "Skyrim Special Edition").as_posix()
    line = line.format(folder, escaped=folder.replace(" ", "\\ "))
    assert paths.parse_value(line.split("=", 1)[1]).rstrip("/") == folder
    (game / "skyrim-paths.env").write_text(
        line + "\n# detected SKYRIM_DOCUMENTS_DIR='{}'\n".format(folder.replace("Special Edition", "VR")), encoding="utf-8")
    r = run_setup(game, env_overrides=env, args=GUARDED)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    for key in ("SKYRIM_DOCUMENTS_DIR", "SKYRIM_CONFIG_DIR", "SKYRIM_LOADORDER_DIR"):
        assert _recorded(game, key).rstrip("/").endswith("/Skyrim Special Edition"), key


def test_an_update_keeps_the_edition_when_the_settings_folder_has_a_name_of_its_own(tmp_path):
    """Documents moved by hand to a folder that is not called after the game: the load-order folder still tells."""
    game = _both_exes(tmp_path)
    moved = tmp_path / "My settings"
    moved.mkdir()
    (game / "skyrim-paths.env").write_text(
        "SKYRIM_DOCUMENTS_DIR='{}'\n# detected SKYRIM_DOCUMENTS_DIR='C:/elsewhere'\n"
        "SKYRIM_LOADORDER_DIR='{}'\n".format(moved.as_posix(), (tmp_path / "Local/Skyrim Special Edition").as_posix()),
        encoding="utf-8")
    r = run_setup(game, env_overrides=_windows_folders(tmp_path, "Skyrim VR", "Skyrim Special Edition"), args=GUARDED)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_DOCUMENTS_DIR") == moved.as_posix()
    assert _recorded(game, "SKYRIM_LOADORDER_DIR").endswith("/Local/Skyrim Special Edition")


def test_an_edition_setup_does_not_know_is_refused_before_anything_changes(tmp_path):
    """A mistyped SKYRIM_EDITION was ignored without a word, and the wrong edition it should correct stayed."""
    game = _both_exes(tmp_path, recorded="Skyrim VR")
    before = (game / "skyrim-paths.env").read_bytes()
    env = {**_windows_folders(tmp_path, "Skyrim VR", "Skyrim Special Edition"), "SKYRIM_EDITION": "oldrim"}
    r = run_setup(game, env_overrides=env)
    assert r.returncode == 2, r.stdout[-1500:]
    assert "'oldrim'" in r.stderr and "se (also for AE) or vr" in r.stderr
    assert (game / "skyrim-paths.env").read_bytes() == before
    r = run_setup(game, env_overrides=env, args=GUARDED)                 # an update never stops over it
    assert r.returncode == 0 and "'oldrim'" in r.stderr, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_DOCUMENTS_DIR").endswith("/Skyrim VR")


@pytest.mark.parametrize("existing", ["Skyrim Special Edition", "Skyrim Special Edition GOG", "Skyrim VR"])
def test_both_exes_follow_the_only_settings_folder_there_is(tmp_path, existing):
    game = _both_exes(tmp_path)
    r = run_setup(game, env_overrides=_windows_folders(tmp_path, existing))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_DOCUMENTS_DIR").endswith("/My Games/" + existing)


@pytest.mark.parametrize("marker, store", [("appxmanifest.xml", "MS"), ("EOSSDK-Win64-Shipping.dll", "EPIC"), ("Galaxy64.dll", "GOG")])
def test_with_both_exes_the_stores_own_file_beats_settings_of_another_store(tmp_path, marker, store):
    """Somebody moved from one store to another, and the old settings are still there."""
    game = _both_exes(tmp_path)
    (game / marker).write_bytes(b"")
    there = ["Skyrim Special Edition " + name for name in ("GOG", "EPIC", "MS")]
    r = run_setup(game, env_overrides=_windows_folders(tmp_path, *there, local=there))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    for key in ("SKYRIM_DOCUMENTS_DIR", "SKYRIM_CONFIG_DIR", "SKYRIM_LOADORDER_DIR"):
        assert _recorded(game, key).endswith("/Skyrim Special Edition " + store), key
    assert "the only one" not in r.stdout


@pytest.mark.parametrize("args", [(), GUARDED], ids=["setup", "update"])
def test_a_store_chosen_wrongly_by_an_earlier_setup_is_put_right(tmp_path, args):
    """The first store's folder was taken without a look at the game folder, and the next setup read that as the answer."""
    game = _both_exes(tmp_path, recorded="Skyrim Special Edition GOG")
    (game / "appxmanifest.xml").write_bytes(b"")
    there = ["Skyrim Special Edition GOG", "Skyrim Special Edition MS"]
    r = run_setup(game, env_overrides=_windows_folders(tmp_path, *there, local=there), args=args)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    for key in ("SKYRIM_DOCUMENTS_DIR", "SKYRIM_CONFIG_DIR", "SKYRIM_LOADORDER_DIR"):
        assert _recorded(game, key).endswith("/Skyrim Special Edition MS"), key


@pytest.mark.parametrize("exe", ["one", "both"])
def test_settings_of_several_stores_and_no_store_file_are_named_not_guessed(tmp_path, exe):
    from conftest import make_game
    game = _both_exes(tmp_path) if exe == "both" else make_game(tmp_path, exe="SkyrimSE.exe")
    there = ["Skyrim Special Edition GOG", "Skyrim Special Edition EPIC"]
    env = _windows_folders(tmp_path, *there, local=there)
    r = run_setup(game, env_overrides=env)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    assert _recorded(game, "SKYRIM_LOADORDER_DIR").endswith("/Local/Skyrim Special Edition")
    assert all(name in r.stdout for name in there) and "skyrim-paths.env" in r.stdout[r.stdout.index(there[0]):]
    chosen = (tmp_path / "Local" / there[1]).as_posix()                  # the user names one; an update keeps it
    (game / "skyrim-paths.env").write_text("SKYRIM_LOADORDER_DIR='{0}'\n# detected SKYRIM_LOADORDER_DIR='{0}'\n".format(chosen), encoding="utf-8")
    r = run_setup(game, env_overrides=env, args=GUARDED)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr
    for key in ("SKYRIM_LOADORDER_DIR", "SKYRIM_DOCUMENTS_DIR"):
        assert _recorded(game, key).endswith("/" + there[1]), key


def test_legendary_edition_is_refused_but_never_fails_a_toolkit_update(tmp_path):
    from conftest import make_game
    game = make_game(tmp_path, exe="TESV.exe")
    env = _windows_folders(tmp_path)
    r = run_setup(game, env_overrides=env)
    assert r.returncode == 1 and "Legendary Edition" in r.stderr, r.stdout[-1500:] + r.stderr
    assert not (game / "skyrim-paths.env").exists()
    r = run_setup(game, env_overrides=env, args=GUARDED)
    assert r.returncode == 0 and "Legendary Edition" in r.stderr, r.stdout[-1500:] + r.stderr
