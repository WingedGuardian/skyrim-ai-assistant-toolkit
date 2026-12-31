"""What a session is told about disk space at its start, and how the user settles it."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

DAY, NOW, GIB = 86400, 2_000_000_000.0, 1024 ** 3


@pytest.fixture
def install(tmp_path, monkeypatch):
    cfg = dict(h.DEFAULTS, root=tmp_path / "game", live_roots=["Data"], agent_output=["out"], limit_gib=10,
               approved_sha256=hd.code_sha256(),
               builds={"roots": [str(tmp_path / "projects")]})
    (tmp_path / "game").mkdir()
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    monkeypatch.setattr(h, "rb_job_cwds", lambda: [])
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])       # not the games of this machine
    monkeypatch.setattr(h, "reads_recorded", lambda folder: True)
    monkeypatch.setattr(hd.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    sizes = {}

    def folder(rel, gib, days=9, **files):
        path = tmp_path / rel
        path.mkdir(parents=True)
        for name, text in files.items():
            (path / name).write_text(text)
        sizes[str(path)] = {"path": str(path), "bytes": int(gib * GIB), "written": NOW - days * DAY}
        return path
    monkeypatch.setattr(hd.housekeep_space, "last_look", lambda folder: {"began": hd.time.time(), "items": list(sizes.values())})
    monkeypatch.setattr(hd.housekeep_space, "look", lambda *args: True)
    monkeypatch.setattr(hd.housekeep_space, "bytes_now", lambda look, path, check, over: sizes[path]["bytes"])
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=100 * GIB, total=200 * GIB))
    monkeypatch.setattr(hd.housekeep_space, "system_files", lambda drive: 0)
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
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=40 * GIB, total=200 * GIB))
    install.sizes[str(install.tmp / "projects/repo")]["bytes"] = 9 * GIB
    text = hd.space_note(install.cfg)
    assert "lost 60 GiB" in text and "repo +7" in text


def test_the_folders_looked_at_are_all_that_our_work_writes_to(install, monkeypatch):
    seen = []
    monkeypatch.setattr(hd.housekeep_space, "look", lambda folder, roots, *rest: seen.extend(map(str, roots)) or True)
    install.cfg.update(nested_task_roots=["out/deep"], watched=["C:/more"])
    hd.look(install.cfg)
    root, tmp = install.cfg["root"], install.tmp
    assert set(seen) == {str(root / "out"), str(root / "out/deep"), str(tmp / "projects"), str(tmp / "temp"),
                         str(h._abs(install.cfg, "C:/more"))}


def session(install, monkeypatch, tmp_path, run, builds=lambda cfg: ""):
    monkeypatch.setattr(h, "sweep_switched_off", lambda: False)
    monkeypatch.setattr(hd, "due", lambda cfg: "")
    monkeypatch.setattr(h, "_daily_module", lambda: hd)
    monkeypatch.setattr(h, "sweep_temp", lambda cfg, **kw: {"rows": {"recycled": 0, "failed": 0}, "failed": []})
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


def test_it_stays_first_when_the_bin_has_something_to_say(install, monkeypatch, tmp_path):
    install.folder("projects/repo", 40)
    before = session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine")
    monkeypatch.setattr(h.certainty, "recycle_bin_note", lambda cfg: "the Recycle Bin holds 40 GiB")
    monkeypatch.setattr(h.certainty, "storage_sense_note", lambda: "")
    h.add_bin_note(install.cfg, tmp_path / "session.txt")
    after = (tmp_path / "session.txt").read_text(encoding="utf-8")
    assert after.splitlines()[0] == before.splitlines()[0] and "holds 40 GiB" in after and "housekeep: fine" in after


def test_it_comes_back_with_a_session_between_two_daily_runs(install, monkeypatch, tmp_path):
    install.folder("projects/repo", 40)
    first = session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine").splitlines()[0]
    os.utime(tmp_path / "session.txt", (0, 0))
    monkeypatch.setattr(hd, "due", lambda cfg: "ran 3 h ago")
    h.session(install.cfg, tmp_path / "session.txt")
    assert (tmp_path / "session.txt").read_text(encoding="utf-8").splitlines()[0] == first


def test_it_ends_once_the_user_has_settled_it(install, monkeypatch, tmp_path):
    big = install.folder("projects/repo", 40)
    session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine")
    note = install.cfg["root"] / ".claude/diag/housekeep-session.txt"
    note.write_bytes((tmp_path / "session.txt").read_bytes())
    hd.accept(install.cfg, str(big))
    assert not note.read_text(encoding="utf-8").startswith("DISK SPACE") and "housekeep: fine" in note.read_text(encoding="utf-8")


def test_it_ends_when_the_daily_run_is_switched_off(install, monkeypatch, tmp_path):
    install.folder("projects/repo", 40)
    session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: fine")
    os.utime(tmp_path / "session.txt", (0, 0))
    install.cfg["daily_enabled"] = False
    monkeypatch.setattr(hd, "due", lambda cfg: "daily run disabled")
    h.session(install.cfg, tmp_path / "session.txt")
    assert not (tmp_path / "session.txt").read_text(encoding="utf-8").startswith("DISK SPACE")


def test_a_plan_that_never_finishes_is_a_failure_after_three_days(install, monkeypatch, tmp_path):
    for days, told in ((1, False), (4, True)):
        monkeypatch.setattr(hd, "last_stamp", lambda cfg, days=days: {"incomplete_since": NOW - days * DAY})
        monkeypatch.setattr(h.time, "time", lambda: NOW)
        text = session(install, monkeypatch, tmp_path, lambda cfg: "housekeep: planning deferred")
        assert ("has not finished a plan" in text.splitlines()[0]) == told


def test_below_the_goal_the_largest_things_in_the_way_are_named_also_without_a_limit(install, monkeypatch):
    install.cfg.update(limit_gib=0)
    install.folder("game/out/pinned", 30, **{".housekeep-keep": "why"})
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=90 * GIB, total=1000 * GIB))
    text = hd.space_note(install.cfg)
    assert "has 90 GiB free, and housekeep aims for 100 GiB there" in text and "pinned (30.0 GiB, marked to be kept)" in text
    assert "limit (soft" not in text


def test_a_drive_full_of_other_things_is_not_brought_up_at_every_start(install, monkeypatch):
    install.cfg.update(limit_gib=0)
    install.folder("game/out/finished", 30)
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=90 * GIB, total=1000 * GIB))
    monkeypatch.setattr(hd, "_finished", lambda *args: "")
    assert hd.space_note(install.cfg) == ""


def test_a_goal_that_is_met_is_not_mentioned(install):
    install.cfg.update(limit_gib=0)
    install.folder("game/out/pinned", 30, **{".housekeep-keep": "why"})
    assert hd.space_note(install.cfg) == ""


def test_a_nearly_full_drive_is_said_without_any_setting(install, monkeypatch):
    install.cfg.update(limit_gib=0)
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=20 * GIB, total=200 * GIB))
    assert "only 20 GiB free" in hd.space_note(install.cfg) and "low_space_warn_gib" in hd.space_note(install.cfg)
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=30 * GIB, total=200 * GIB))
    assert "GiB free" not in hd.space_note(install.cfg)


@pytest.mark.parametrize("change, said", [({"archive_enabled": False}, "archiving is switched off"),
                                          ({"approved_sha256": "older"}, "waits until you approve")])
def test_finished_work_that_housekeep_will_not_handle_is_brought_up(install, change, said):
    install.folder("game/out/done", 40, **{"notes.txt": "a line\n" * 50_000})
    install.cfg.update(change)
    assert said in hd.space_note(install.cfg)


def test_a_drive_that_records_no_reads_is_said(install, monkeypatch):
    install.folder("game/out/done", 40, **{"notes.txt": "a line\n" * 50_000})
    monkeypatch.setattr(h, "reads_recorded", lambda folder: False)
    assert h.CLOSED_MARK in hd.space_note(install.cfg)


def test_what_is_left_of_an_archived_folder_is_brought_up(install):
    install.folder("game/out/done", 40, **{"notes.txt": "a line\n" * 50_000, "ARCHIVED.md": "x"})
    assert "archived, but the original could not be deleted" in hd.space_note(install.cfg)


def test_only_tell_me_says_that_finished_work_stays_for_that_reason(install, monkeypatch):
    install.folder("game/out/done", 40, **{"notes.txt": "a line\n" * 50_000})
    monkeypatch.setattr(h.consent, "read", lambda root: {"answer": "report", "kinds": []})
    assert "you chose \"only tell me\"" in hd.space_note(install.cfg)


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
