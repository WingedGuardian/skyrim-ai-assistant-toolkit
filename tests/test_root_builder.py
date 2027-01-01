"""MO2's Root Builder plugin moves the toolkit out of the game folder when the game closes, unless its exclusions name it."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import root_builder as rb  # noqa: E402
from conftest import run_setup  # noqa: E402
from skyguard import doctor  # noqa: E402

OURS = ",".join(rb.SHIPPED + rb.MADE_HERE)


@pytest.fixture
def mo2(tmp_path, monkeypatch):
    """A portable MO2 beside the game folder: mo2(plugin lines, more settings) writes its settings file."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.delenv("MO2_INSTANCE_INI", raising=False)
    game = tmp_path / "Stock Game"
    game.mkdir()

    def write(plugins="", more="", game_path=None, folder="MO2"):
        ini = tmp_path / folder / "ModOrganizer.ini"
        ini.parent.mkdir(parents=True, exist_ok=True)
        path = str(game_path or game).replace("\\", "\\\\")
        ini.write_text("[General]\ngamePath=@ByteArray({})\n\n[Plugins]\n{}\n\n[Settings]\n{}\n".format(path, plugins, more),
                       encoding="utf-8")
        return ini
    write.game = game
    return write


def test_the_list_names_everything_the_repository_puts_in_the_game_folder():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
    if tracked.returncode:
        pytest.skip("not a git checkout")
    top = {line.split("/")[0] for line in tracked.stdout.splitlines()}
    visible = {name for name in top if not name.startswith(".")} - {"tests"}             # tests/ is not in the download
    assert visible | {"BUILD-INFO"} == set(rb.SHIPPED)                                   # the release build writes BUILD-INFO


def test_with_root_builders_own_exclusions_the_whole_toolkit_is_named(mo2):
    mo2("RootBuilder\\enabled=true")
    assert rb.look(mo2.game)["missing"] == list(rb.SHIPPED + rb.MADE_HERE)


@pytest.mark.parametrize("value", ['"Saves,Data,{}"', "Saves, Data, {}", "Saves,Data,{}"], ids=["quoted", "spaces", "plain"])
def test_nothing_is_said_once_the_exclusions_name_the_toolkit(mo2, value):
    mo2("RootBuilder\\exclusions=" + value.format(OURS))
    assert rb.look(mo2.game)["missing"] == [] == rb.advice(rb.look(mo2.game))


def test_only_the_names_still_missing_are_given(mo2):
    mo2("RootBuilder\\exclusions=Data," + OURS.replace("tools,", "").replace("LICENSE,", ""))
    assert rb.look(mo2.game)["missing"] == ["tools", "LICENSE"]


def test_patterns_in_the_exclusions_count(mo2):
    mo2("RootBuilder\\exclusions=*.md,r:^(tools|docs)$,r:setup\\\\.sh$")                # MO2 writes a backslash twice
    missing = rb.look(mo2.game)["missing"]
    assert not {"README.md", "CLAUDE.local.md", "tools", "docs", "setup.sh"} & set(missing) and "agent" in missing


def test_a_name_in_other_letters_does_not_count_because_root_builder_compares_exactly(mo2):
    mo2("RootBuilder\\exclusions=" + OURS.replace("LICENSE", "License"))
    assert rb.look(mo2.game)["missing"] == ["LICENSE"]


@pytest.mark.parametrize("plugins", ["", "OtherPlugin\\enabled=true", "RootBuilder\\enabled=false"])
def test_without_root_builder_nothing_is_said(mo2, plugins):
    mo2(plugins)
    assert rb.look(mo2.game) is None and rb.advice(None) == []


def test_an_mo2_that_was_not_found_is_not_called_not_in_use(mo2, capsys):
    """A portable MO2 on another drive: the toolkit would be moved out after "not in use"."""
    ini = mo2("RootBuilder\\enabled=true", folder="elsewhere/deep/MO2")
    assert rb.main(["--root", str(mo2.game)]) == 0
    said = capsys.readouterr().out
    assert "--ini" in said and "not in use" not in said
    assert rb.main(["--root", str(mo2.game), "--ini", str(ini)]) == 1
    for wrong in (ini.parent, ini.with_name("typo.ini")):
        capsys.readouterr()
        assert rb.main(["--root", str(mo2.game), "--ini", str(wrong)]) == 2
        assert "is not a file" in capsys.readouterr().out
    mo2()
    assert rb.main(["--root", str(mo2.game)]) == 0 and "not in use" in capsys.readouterr().out


def test_a_game_path_with_an_accent_is_recognised(mo2):
    """Qt writes the bytes of a path outside ASCII as \\xNN."""
    game = mo2.game.with_name("Skyrim Édition")
    game.mkdir()
    path = "".join("\\x%x" % byte if byte > 127 else chr(byte) for byte in str(game).replace("\\", "\\\\").encode("utf-8"))
    ini = mo2("RootBuilder\\enabled=true")
    ini.write_text("[General]\ngamePath=@ByteArray({})\n[Plugins]\nRootBuilder\\enabled=true\n".format(path), encoding="utf-8")
    assert rb.find_ini(game) == ini


def test_a_freshly_added_plugin_without_settings_is_found_by_its_folder(mo2):
    ini = mo2()
    (ini.parent / "plugins/rootbuilder").mkdir(parents=True)
    assert rb.look(mo2.game)["missing"]


def test_an_instance_of_another_game_is_not_asked(mo2, tmp_path):
    mo2("RootBuilder\\enabled=true", game_path=tmp_path / "Other Game")
    assert rb.look(mo2.game) is None


def test_a_global_instance_is_found(mo2):
    mo2("RootBuilder\\enabled=true", folder="local/ModOrganizer/Skyrim")
    assert rb.look(mo2.game)["missing"]


@pytest.mark.parametrize("more, folder", [("", "MO2/overwrite"), ("base_directory={}/base", "base/overwrite"),
                                          ("base_directory={}/base\noverwrite_directory=%BASE_DIR%/over", "base/over")])
def test_files_it_already_moved_are_named_with_their_folder(mo2, tmp_path, more, folder):
    mo2("RootBuilder\\exclusions=" + OURS, more.format(tmp_path.as_posix()))
    (tmp_path / folder / "Root/tools").mkdir(parents=True)
    found = rb.look(mo2.game)
    assert found["moved"] == ["tools"] and Path(found["overwrite"]) == tmp_path / folder / "Root"
    assert "exclusions added" not in rb.advice(found)[-1]


def test_the_command_says_it_and_exits_1_only_when_there_is_something_to_do(mo2, capsys):
    ini = mo2("RootBuilder\\enabled=true")
    assert rb.main(["--root", str(mo2.game)]) == 1
    said = capsys.readouterr().out
    assert "    " + OURS in said.splitlines()
    mo2("RootBuilder\\exclusions=" + OURS)
    assert rb.main(["--ini", str(ini)]) == 0 and "leaves the toolkit alone" in capsys.readouterr().out
    mo2("OtherPlugin\\enabled=true")
    assert rb.main(["--root", str(mo2.game)]) == 0 and "not in use" in capsys.readouterr().out


def test_the_readme_gives_the_same_list():
    assert "`" + OURS + "`" in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("line, warned", [("RootBuilder\\enabled=true", True), ("RootBuilder\\exclusions=Data," + OURS, False),
                                          ("OtherPlugin\\enabled=true", False)])
def test_setup_warns_only_while_the_toolkit_would_be_moved(portable_mo2, line, warned):
    game, inst, _ = portable_mo2
    with open(inst / "MO2/ModOrganizer.ini", "a", encoding="utf-8", newline="\n") as ini:
        ini.write("\n[Plugins]\n" + line + "\n")
    done = run_setup(game)
    assert done.returncode == 0, done.stdout + done.stderr
    assert ("WARNING: Mod Organizer 2's Root Builder will move" in done.stdout) is warned
    assert ("      " + OURS in done.stdout) is warned


@pytest.mark.parametrize("line, status", [("RootBuilder\\enabled=true", "not live"), ("RootBuilder\\exclusions=" + OURS, "live"),
                                          ("", None)])
def test_the_health_check_has_a_line_about_it_where_it_is_in_use(mo2, line, status):
    mo2(line)
    rows = doctor._root_builder(str(mo2.game))
    assert [row.status for row in rows] == ([status] if status else [])
