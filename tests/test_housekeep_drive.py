"""What a whole drive holds, told in a list somebody can read. It only looks."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import housekeep_drive as hr  # noqa: E402


@pytest.fixture
def drive(tmp_path):
    top = Path(os.path.realpath(tmp_path)) / "drive"

    def file(rel, size):
        path = top / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as out:
            out.truncate(size)
        return path
    top.mkdir()
    return top, file


def told(top, **kw):
    seen = hr.look(top)
    return {Path(row["path"]).relative_to(top).as_posix(): row for row in hr.rows(seen, least=100, **kw)}


def test_every_large_folder_is_named_where_its_bytes_are(drive):
    top, file = drive
    file("work/projects/one/build/a.obj", 500)
    file("work/projects/two/b.bin", 300)
    file("work/notes.txt", 10)
    found = told(top)
    assert {path: row["bytes"] for path, row in found.items()} == {
        "work/projects/one/build": 500, "work/projects/two": 300, ".": 10}


def test_what_is_too_small_to_name_is_still_counted(drive):
    top, file = drive
    for n in range(5):
        file("small/{}/x".format(n), 40)
    file("big/x", 500)
    found = told(top)
    assert found["small"]["bytes"] == 200 and sum(row["bytes"] for row in found.values()) == hr.look(top)["bytes"] == 700


def test_it_says_what_a_folder_is(drive):
    top, file = drive
    file("Windows/System32/x.dll", 200)
    file("Program Files/Tool/tool.exe", 200)
    file("Games/steamapps/common/Some Game/data.pak", 900)
    file("GOG Games/Other/goggame-1.info", 1)
    file("GOG Games/Other/data.pak", 400)
    file("Users/me/old-backups/a.zip", 300)
    file("Users/me/Things/a.bin", 300)
    file("Users/me/Projects/mine/a.bin", 300)
    found = told(top, work=[top / "Users/me/Projects"])
    assert {path: row["what"] for path, row in found.items()} == {
        "Windows": "Windows", "Program Files/Tool": "program", "Games/steamapps/common/Some Game": "game", "GOG Games/Other": "game",
        "Users/me/old-backups": "backup", "Users/me/Things": "unknown", "Users/me/Projects/mine": "work folder"}


def test_a_link_is_not_counted_twice(drive):
    top, file = drive
    file("real/x", 500)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(top / "again"), str(top / "real")], check=True, capture_output=True, creationflags=0x08000000)
    else:
        (top / "again").symlink_to(top / "real", target_is_directory=True)
    assert set(told(top)) == {"real"}


def test_what_it_could_not_read_is_said(drive, monkeypatch):
    top, file = drive
    file("open/x", 500)
    file("closed/x", 500)
    real = os.scandir
    monkeypatch.setattr(hr.os, "scandir", lambda path: (_ for _ in ()).throw(PermissionError()) if str(path).endswith("closed") else real(path))
    seen = hr.look(top)
    text = hr.tell(seen, hr.rows(seen, least=100), used=1200, total=2000)
    assert seen["closed"] == [str(top / "closed")]
    assert "1 folder(s) could not be read" in text and "700" in text.replace(",", ""), "what no folder explains"


def test_a_reason_to_stop_ends_the_look(drive):
    top, file = drive
    file("a/x", 5)

    def check():
        raise RuntimeError("a game is running")
    with pytest.raises(RuntimeError, match="a game"):
        hr.look(top, check)


def test_the_command_writes_the_list_and_gives_way_to_a_game(drive, tmp_path, monkeypatch, capsys):
    from test_housekeep_rules import h, hd
    top, file = drive
    file("Things/x", 500)
    cfg = dict(h.DEFAULTS, root=tmp_path / "game")
    module = hd.housekeep_builds._beside("housekeep_drive")
    look = module.look
    monkeypatch.setattr(module, "look", lambda drive, check: look(top, check))
    monkeypatch.setattr(module, "rows", lambda seen, work, rows=module.rows: rows(seen, work, least=100))
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    before = sorted(top.rglob("*"))
    assert hd.drive(cfg, str(top)) == 0
    listed, = (tmp_path / "game/.claude/diag/housekeep").glob("DRIVE-*.md")
    assert "Things" in listed.read_text(encoding="utf-8") and str(listed) in capsys.readouterr().out
    assert sorted(top.rglob("*")) == before
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: ["SkyrimVR.exe"])
    assert hd.drive(cfg, str(top)) == 1 and "SkyrimVR.exe" in capsys.readouterr().out
