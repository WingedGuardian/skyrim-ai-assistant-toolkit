"""What a session is told about disk space at its start, and how the user settles it."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

DAY, NOW, GIB = 86400, 2_000_000_000.0, 1024 ** 3


@pytest.fixture
def install(tmp_path, monkeypatch):
    cfg = dict(h.DEFAULTS, root=tmp_path / "game", live_roots=["Data"], agent_output=["out"], limit_gib=10,
               builds={"roots": [str(tmp_path / "projects")]})
    (tmp_path / "game").mkdir()
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    monkeypatch.setattr(h, "rb_job_cwds", lambda: [])
    monkeypatch.setattr(hd.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    sizes = {}

    def folder(rel, gib, days=9, **files):
        path = tmp_path / rel
        path.mkdir(parents=True)
        for name, text in files.items():
            (path / name).write_text(text)
        sizes[str(path)] = {"path": str(path), "bytes": int(gib * GIB), "written": NOW - days * DAY}
        return path
    monkeypatch.setattr(hd.housekeep_space, "measure", lambda roots: list(sizes.values()))
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=100 * GIB))
    return SimpleNamespace(cfg=cfg, folder=folder, sizes=sizes, tmp=tmp_path)


def test_the_user_is_told_what_only_the_user_can_decide_and_why_it_stays(install):
    install.folder("game/out/busy", 40, days=0.5)
    install.folder("game/out/pinned", 30, **{".housekeep-keep": "why"})
    install.folder("game/out/saves", 20, **{"a.ess": "s"})
    install.folder("projects/repo", 15)
    text = hd.space_note(install.cfg)
    assert "busy" not in text and "40.0 GiB more is in use" in text
    assert "pinned (30.0 GiB, marked to be kept)" in text
    assert "saves (20.0 GiB, holds a save)" in text
    assert "repo (15.0 GiB, housekeep only cleans old builds there)" in text
    assert "housekeep.py accept" in text


@pytest.mark.parametrize("name, plain", [
    ("owned-session-1.json", "a test run in it never recorded that it had finished"),
    (".git", "a git repository")])
def test_a_reason_is_said_in_words_the_user_knows(install, name, plain):
    install.folder("game/out/task", 40, **{name: "{}"})
    assert "task (40.0 GiB, {})".format(plain) in hd.space_note(install.cfg)


def test_a_folder_a_job_works_in_is_in_use(install, monkeypatch):
    path = install.folder("game/out/task", 40)
    install.folder("game/out/pinned", 30, **{".housekeep-keep": "why"})
    monkeypatch.setattr(h, "rb_job_cwds", lambda: [h._key(path)])
    text = hd.space_note(install.cfg)
    assert "task" not in text.split("keep: ")[1].split(".")[0] and "40.0 GiB more is in use" in text


def test_every_plain_word_replaces_a_reason_that_exists():
    source = Path(h.__file__).read_text(encoding="utf-8")
    assert all('return "{}"'.format(reason) in source for reason in hd.PLAIN)


def test_finished_work_housekeep_will_archive_is_not_brought_up(install):
    install.folder("game/out/done", 40, **{"notes.txt": "a line\n" * 50_000})
    assert hd.space_note(install.cfg) == ""


def test_accepting_settles_it_until_it_grows(install):
    big = install.folder("projects/repo", 40)
    assert "repo" in hd.space_note(install.cfg)
    assert hd.accept(install.cfg, str(big)).startswith("Kept")
    assert hd.space_note(install.cfg) == ""
    install.sizes[str(big)]["bytes"] = 60 * GIB
    assert "repo" in hd.space_note(install.cfg)


def test_accepting_something_that_was_not_measured_is_refused(install):
    install.folder("projects/repo", 40)
    hd.space_note(install.cfg)
    with pytest.raises(ValueError, match="repo"):
        hd.accept(install.cfg, "elsewhere")


def test_fast_loss_is_said_also_below_the_limit(install, monkeypatch):
    install.folder("projects/repo", 2)
    hd.space_note(install.cfg)
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW + DAY, monotonic=lambda: 0))
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=40 * GIB))
    install.sizes[str(install.tmp / "projects/repo")]["bytes"] = 9 * GIB
    text = hd.space_note(install.cfg)
    assert "lost 60 GiB" in text and "repo +7" in text


def test_the_folders_looked_at_are_all_that_our_work_writes_to(install, monkeypatch):
    seen = []
    monkeypatch.setattr(hd.housekeep_space, "measure", lambda roots: seen.extend(map(str, roots)) or [])
    install.cfg.update(nested_task_roots=["out/deep"], watched=["C:/more"])
    hd.space_note(install.cfg)
    root, tmp = install.cfg["root"], install.tmp
    assert set(seen) == {str(root / "out"), str(root / "out/deep"), str(tmp / "projects"), str(tmp / "temp"),
                         str(h._abs(install.cfg, "C:/more"))}


def session(install, monkeypatch, tmp_path, run, builds=lambda cfg: ""):
    monkeypatch.setattr(h, "sweep_switched_off", lambda: False)
    monkeypatch.setattr(hd, "due", lambda cfg: "")
    monkeypatch.setattr(h, "_daily_module", lambda: hd)
    monkeypatch.setattr(h, "sweep_temp", lambda cfg: {"rows": {"recycled": 0, "failed": 0}, "failed": []})
    monkeypatch.setattr(h, "sweep_retired", lambda roots: {"rows": {"recycled": 0, "failed": 0, "waiting: no Recycle Bin here": 0},
                                                           "waiting_bytes": 0})
    monkeypatch.setattr(hd, "run", run)
    monkeypatch.setattr(hd, "clean_builds", builds)
    state = tmp_path / "session.txt"
    h.session(install.cfg, state)
    return state.read_text(encoding="utf-8")


def test_a_session_is_told_first_and_to_tell_the_user(install, monkeypatch, tmp_path):
    install.folder("projects/repo", 40)
    first, rest = session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine").split("\n", 1)
    assert first.startswith("DISK SPACE, TELL THE USER NOW") and "repo (40.0 GiB" in first
    assert rest.startswith("DISK: ") and "repo (40.0 GiB" not in rest


def test_failing_twice_in_a_row_is_told_to_the_user_and_a_good_run_ends_it(install, monkeypatch, tmp_path):
    def broken(cfg):
        raise h.ProtectionUnavailable("log too long")
    assert "TELL THE USER" not in session(install, monkeypatch, tmp_path, broken)
    second = session(install, monkeypatch, tmp_path, broken).splitlines()[0]
    assert "TELL THE USER" in second and "daily run has failed 2 times" in second and "log too long" in second
    assert "TELL THE USER" not in session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine")
    assert "TELL THE USER" not in session(install, monkeypatch, tmp_path, broken)              # counted from one again
    assert "TELL THE USER" not in session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine", broken)
    assert "build cleanup has failed 2 times" in session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine", broken)


def test_a_measurement_that_fails_costs_the_session_nothing(install, monkeypatch, tmp_path):
    monkeypatch.setattr(hd, "space_note", lambda cfg: (_ for _ in ()).throw(OSError("disk")))
    assert "housekeep: fine" in session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine")
