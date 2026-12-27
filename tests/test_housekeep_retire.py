"""Finished work leaves the drive: archived where the user can have it, compared, and then the original really goes."""
import json
import os
import time
from pathlib import Path

import pytest

from test_housekeep_rules import h, hd

DAY = 86400


@pytest.fixture
def install(tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    nas.mkdir()
    cfg = dict(h.DEFAULTS, root=tmp_path / "game", live_roots=[], agent_output=["out"], archive_root=str(nas), archive_named=True,
               approved_sha256=h.cleanup_code_sha256(), read_veto_hours=0)
    task = tmp_path / "game/out/old-task"
    (task / "deep").mkdir(parents=True)
    (task / "README.md").write_text("what it was")
    (task / "deep/data.txt").write_text("a line\n" * 50_000)
    for path in (task / "README.md", task / "deep/data.txt"):
        os.utime(path, (time.time() - 30 * DAY,) * 2)
    monkeypatch.setattr(h, "rb_job_cwds", lambda: [])
    monkeypatch.setattr(h, "reads_recorded", lambda folder: True)
    return cfg, task, nas


def forbidden(paths):
    raise AssertionError("the Recycle Bin was used: it frees nothing")


def run(cfg, **kw):
    return h.apply(h.plan(cfg, only={"archive"}), cfg, only={"archive"}, summary=True, **dict({"recycler": forbidden}, **kw))


def test_the_original_is_deleted_once_the_archive_was_compared(install):
    cfg, task, nas = install
    cfg["after_archive"] = "delete"
    done = run(cfg)
    assert done["failed"] == 0 and done["gib"] > 0
    assert not (task / "deep").exists() and (task / "README.md").exists()
    assert "restore" in (task / "ARCHIVED.md").read_text(encoding="utf-8")
    zipped, = nas.rglob("*.zip")
    h._archive_module().restore_archive(task / "ARCHIVED.md")
    assert (task / "deep/data.txt").read_text() == "a line\n" * 50_000 and zipped.exists()


def test_the_user_can_have_the_recycle_bin_instead(install):
    cfg, task, _ = install
    assert h.DEFAULTS["after_archive"] == "delete"                       # what the question tells the user (housekeep_consent.py)
    cfg["after_archive"] = "recycle"
    asked = []
    run(cfg, recycler=lambda paths: asked.extend(paths) or dict.fromkeys(paths))
    assert [Path(p).name for p in asked] == ["deep"]


def test_a_file_changed_after_the_zip_keeps_the_original(install, monkeypatch):
    cfg, task, _ = install
    cfg["after_archive"] = "delete"
    module = h._archive_module()
    real = module.archive_folder

    def late(src, *args, **kwargs):
        record = real(src, *args, **kwargs)
        (task / "deep/data.txt").write_text("newer")
        return record
    monkeypatch.setattr(module, "archive_folder", late)
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    assert run(cfg)["failed"] == 1
    assert (task / "deep/data.txt").read_text() == "newer"


def test_a_damaged_archive_keeps_the_original(install, monkeypatch):
    cfg, task, _ = install
    cfg["after_archive"] = "delete"
    module = h._archive_module()
    real = module.archive_folder

    def spoil(src, *args, **kwargs):
        record = real(src, *args, **kwargs)
        Path(record["zip"]).write_bytes(b"gone bad")
        return record
    monkeypatch.setattr(module, "archive_folder", spoil)
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    assert run(cfg)["failed"] == 1 and (task / "deep/data.txt").exists()


@pytest.mark.parametrize("name", ["deep/new.txt", "deep/data.txt"])
def test_what_is_written_after_the_last_comparison_stays(install, monkeypatch, name):
    cfg, task, _ = install
    cfg["after_archive"] = "delete"
    module = h._archive_module()
    real = module.verify_source

    def then_somebody_writes(src, *args, **kwargs):
        real(src, *args, **kwargs)
        (task / name).write_text("just now")
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    archive = module.archive_folder

    def archived(*args, **kwargs):                   # archive_folder compares once itself; the write comes after the last one
        record = archive(*args, **kwargs)
        monkeypatch.setattr(module, "verify_source", then_somebody_writes)
        return record
    monkeypatch.setattr(module, "archive_folder", archived)
    assert run(cfg)["failed"] == 1
    assert (task / name).read_text() == "just now"


def test_what_cannot_be_deleted_is_left_and_said(install, monkeypatch):
    cfg, task, _ = install
    cfg["after_archive"] = "delete"

    def locked(path, *args, **kwargs):
        raise PermissionError("in use")
    monkeypatch.setattr(h.os, "unlink", locked)
    assert run(cfg)["failed"] == 1
    assert "in use" in (task / "ARCHIVED.md").read_text(encoding="utf-8")


def test_a_read_only_file_goes_as_well(install):
    cfg, task, _ = install
    cfg["after_archive"] = "delete"
    os.chmod(task / "deep/data.txt", 0o444)
    assert run(cfg)["failed"] == 0 and not (task / "deep").exists()


@pytest.mark.parametrize("value", ["Delete", "", None, True])
def test_a_value_that_cannot_be_meant_is_refused(install, value):
    cfg, task, _ = install
    cfg["after_archive"] = value
    with pytest.raises(ValueError, match="after_archive"):
        run(cfg)
    assert (task / "deep").exists()


def test_work_for_a_named_place_that_is_away_waits(install):
    cfg, task, nas = install
    cfg["archive_root"] = str(nas / "unplugged")
    doc = h.plan(cfg, only={"archive"})
    assert not doc["actions"] and "cannot be reached" in json.dumps(doc["coverage"])
    assert not (nas / "unplugged").exists()


def test_without_a_named_place_only_work_that_shrinks_is_zipped_here(install):
    cfg, task, _ = install
    cfg.update(archive_root=str(cfg["root"] / ".claude/archive"), archive_named=False)
    assert len(h.plan(cfg, only={"archive"})["actions"]) == 1
    (task / "deep/data.txt").write_bytes(os.urandom(400_000))
    os.utime(task / "deep/data.txt", (time.time() - 30 * DAY,) * 2)
    doc = h.plan(cfg, only={"archive"})
    assert not doc["actions"] and "would not save enough" in json.dumps(doc["coverage"])


@pytest.mark.skipif(os.name != "nt", reason="last-access times are recorded for sure only where this probe says so")
def test_estimating_the_saving_is_not_taken_for_somebody_reading_there(install):
    cfg, task, _ = install
    if not h._archive_module().reads_recorded(task, {}):
        pytest.skip("this drive does not record reads")
    cfg.update(archive_root=str(cfg["root"] / ".claude/archive"), archive_named=False, read_veto_hours=48, after_archive="delete")
    for path in (task / "README.md", task / "deep/data.txt"):
        os.utime(path, (time.time() - 30 * DAY,) * 2)
    assert run(cfg)["failed"] == 0 and not (task / "deep").exists()


def test_the_config_tells_a_named_place_from_the_default(tmp_path):
    for text, named in (("{}", False), ('{"archive_root": ""}', False), ('{"archive_root": "D:/x"}', True)):
        path = tmp_path / "housekeep.json"
        path.write_text(text)
        assert h.load_config(path)["archive_named"] is named


def test_the_user_hears_about_finished_work_with_nowhere_to_go(install, monkeypatch):
    cfg, task, _ = install
    cfg.update(archive_root=str(cfg["root"] / ".claude/archive"), archive_named=False, limit_gib=1)
    (task / "deep/data.txt").write_bytes(os.urandom(400_000))
    item = {"path": str(task), "bytes": 5 * 1024 ** 3, "written": time.time() - 30 * DAY}
    monkeypatch.setattr(hd.housekeep_space, "measure", lambda roots: [item])
    text = hd.space_note(cfg)
    assert "old-task" in text and "would not save enough" in text and "archive_root" in text
