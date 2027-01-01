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
    (nas / ".housekeep-archive").write_text("")
    cfg = dict(h.DEFAULTS, root=tmp_path / "game", live_roots=[], agent_output=["out"], archive_root=str(nas), archive_named=True,
               approved_sha256=h.cleanup_code_sha256(), read_veto_hours=0)
    task = tmp_path / "game/out/old-task"
    (task / "deep").mkdir(parents=True)
    (task / "README.md").write_text("what it was")
    (task / "deep/data.txt").write_text("a line\n" * 50_000)
    for path in (task / "README.md", task / "deep/data.txt"):
        os.utime(path, (time.time() - 30 * DAY,) * 2)
    monkeypatch.setattr(h, "rb_job_cwds", lambda: [])
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])       # not the games of this machine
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

    real, work = os.unlink, {os.path.normcase(str(path)) for path in task.rglob("*")}

    def locked(path, *args, **kwargs):                      # only the work: housekeep's own temporary files still go
        if os.path.normcase(str(path)) in work:
            raise PermissionError("in use")
        return real(path, *args, **kwargs)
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


def planned(cfg):
    doc = h.plan(cfg, only={"archive"})
    assert doc["actions"]
    return doc


def applied(cfg, doc):
    return h.apply(doc, cfg, only={"archive"}, summary=True, recycler=forbidden)


def test_a_place_that_went_away_after_the_plan_is_not_made_anew_on_this_drive(install):
    cfg, task, nas = install
    doc = planned(cfg)
    h.shutil.rmtree(nas)
    assert applied(cfg, doc)["failed"] == 1
    assert (task / "deep/data.txt").exists() and not nas.exists() and not (task / "ARCHIVED.md").exists()


def test_a_named_folder_without_the_mark_is_not_taken_for_the_archive(install):
    """An unmounted share leaves its empty mount folder behind; a drive letter may belong to another disk today."""
    cfg, task, nas = install
    doc = planned(cfg)
    nas.rename(nas.with_name("unplugged"))
    nas.mkdir()
    assert applied(cfg, doc)["failed"] == 1 and (task / "deep/data.txt").exists() and not list(nas.rglob("*.zip"))
    waiting = h.plan(cfg, only={"archive"})
    assert not waiting["actions"] and "archive-to" in json.dumps(waiting["coverage"])


def test_naming_the_folder_marks_it_and_only_an_existing_one(install, capsys):
    cfg, task, nas = install
    (nas / ".housekeep-archive").unlink()
    assert h._run("archive-to", [str(nas / "typo")], cfg) == 2 and not (nas / "typo").exists()
    assert h._run("archive-to", [str(nas)], cfg) == 0 and "archive_root" in capsys.readouterr().out
    assert run(cfg)["failed"] == 0 and not (task / "deep").exists()


def test_a_local_archive_that_was_removed_is_simply_started_again(install):
    cfg, task, _ = install
    cfg.update(archive_root=str(cfg["root"] / ".claude/archive"), archive_named=False)
    assert run(cfg)["failed"] == 0 and list((cfg["root"] / ".claude/archive").rglob("*.zip"))
    h.shutil.rmtree(cfg["root"] / ".claude/archive")
    second = cfg["root"] / "out/second-task"
    second.mkdir()
    (second / "data.txt").write_text("b line\n" * 50_000)
    os.utime(second / "data.txt", (time.time() - 20 * DAY,) * 2)
    assert run(cfg)["failed"] == 0 and not (second / "data.txt").exists()


def test_a_place_that_goes_away_while_zipping_keeps_the_original(install, monkeypatch):
    cfg, task, nas = install
    module = h._archive_module()
    real = module.archive_folder

    def then_unplugged(*args, **kwargs):
        record = real(*args, **kwargs)
        (nas / ".housekeep-archive").unlink()
        return record
    monkeypatch.setattr(module, "archive_folder", then_unplugged)
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    assert run(cfg)["failed"] == 1 and (task / "deep/data.txt").exists()


def test_the_zip_is_on_the_disk_before_the_original_goes(install, monkeypatch):
    cfg, task, _ = install
    order, sync, unlink = [], os.fsync, os.unlink
    monkeypatch.setattr(h.os, "fsync", lambda fd: order.append("sync") or sync(fd))
    monkeypatch.setattr(h.os, "unlink", lambda p, **kw: (str(p).endswith("data.txt") and order.append("delete")) or unlink(p, **kw))
    assert run(cfg)["failed"] == 0
    assert order.index("sync") < order.index("delete")
    order.clear()


def test_a_zip_that_cannot_be_flushed_keeps_the_original(install, monkeypatch):
    cfg, task, _ = install
    works = h.flush_to_disk
    monkeypatch.setattr(h, "flush_to_disk", lambda path: (_ for _ in ()).throw(OSError("write error")))
    assert run(cfg)["failed"] == 1 and (task / "deep/data.txt").exists()
    assert not (task / "ARCHIVED.md").exists()                           # it is no archived folder: the next run tries again
    monkeypatch.setattr(h, "flush_to_disk", works)
    assert run(cfg)["failed"] == 0 and not (task / "deep").exists()


def test_room_is_judged_again_for_every_folder(install, monkeypatch):
    cfg, task, _ = install
    doc = planned(cfg)
    monkeypatch.setattr(h, "archive_place", lambda *args: {"folder": None, "why": "no room in X", "ask": ""})
    assert applied(cfg, doc)["failed"] == 1 and (task / "deep/data.txt").exists()


def test_one_folder_is_finished_before_the_next_is_zipped(install, monkeypatch):
    cfg, task, _ = install
    second = cfg["root"] / "out/second-task"
    second.mkdir()
    (second / "data.txt").write_text("b line\n" * 50_000)
    os.utime(second / "data.txt", (time.time() - 20 * DAY,) * 2)
    module, seen = h._archive_module(), []
    real = module.archive_folder

    def watch(src, *args, **kwargs):
        seen.append([(task / "deep/data.txt").exists(), (second / "data.txt").exists()])
        return real(src, *args, **kwargs)
    monkeypatch.setattr(module, "archive_folder", watch)
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    assert run(cfg)["failed"] == 0 and len(seen) == 2 and seen[1].count(True) == 1


def test_saying_off_stops_a_cleanup_that_is_running(install, monkeypatch):
    cfg, task, _ = install
    second = cfg["root"] / "out/second-task"
    second.mkdir()
    (second / "data.txt").write_text("b line\n" * 50_000)
    os.utime(second / "data.txt", (time.time() - 20 * DAY,) * 2)
    module, answers = h._archive_module(), []
    real, yes = module.archive_folder, h.consent.read

    def then_off(*args, **kwargs):
        monkeypatch.setattr(h.consent, "read", lambda root: {"answer": "off", "kinds": []})
        answers.append(1)
        return real(*args, **kwargs)
    monkeypatch.setattr(module, "archive_folder", then_off)
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    done = run(cfg)
    assert len(answers) == 1 and done["deferred"] == 1 and "switched" in done["paused"]
    assert (task / "deep/data.txt").exists() and (second / "data.txt").exists()     # the one being zipped stays as well
    monkeypatch.setattr(h.consent, "read", yes)


def test_what_was_done_is_said_by_name(install, capsys):
    cfg, task, _ = install
    run(cfg)
    assert "DONE     archive     {}".format(task) in capsys.readouterr().out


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
    monkeypatch.setattr(hd.housekeep_space, "last_look", lambda folder: {"began": time.time(), "items": [item]})
    monkeypatch.setattr(hd.housekeep_space, "bytes_now", lambda *args: item["bytes"])
    text = hd.space_note(cfg)
    assert "old-task" in text and "would not save enough" in text and "archive_root" in text


def old_backup(tmp_path, name="DevBench-1.39"):
    """A mod's backup: housekeep never removes a file below a folder named "backup", so archiving it frees nothing."""
    folder = tmp_path / "mods/backups" / name
    folder.mkdir(parents=True)
    (folder / "devbench.dll").write_bytes(b"x" * 90_000)
    os.utime(folder / "devbench.dll", (time.time() - 30 * DAY,) * 2)
    return folder


def test_a_folder_of_which_nothing_would_leave_is_not_archived(install, tmp_path):
    """2026-12-30: 1.6 GB of mod backups were zipped, stayed on the drive and were reported as freed."""
    cfg, _, nas = install
    backup = old_backup(tmp_path)
    cfg["archive_roots"] = {str(backup.parent): 7}
    plan = h.plan(cfg, only={"archive"})
    assert [Path(a["path"]).name for a in plan["actions"]] == ["old-task"]
    assert sum(size for row, size in plan["rows"].items() if "nothing of it would leave" in row) == 90_000
    assert h.accounting(plan["rows"], plan["actions"]) == "OK"
    h.apply(plan, cfg, only={"archive"}, summary=True, recycler=forbidden)
    assert (backup / "devbench.dll").exists() and not (backup / "ARCHIVED.md").exists()
    assert [z.name for z in nas.rglob("*.zip")] == ["old-task.zip"]


def test_only_what_leaves_the_drive_is_counted(install):
    cfg, task, _ = install
    held = task / "backup of the settings"
    held.mkdir()
    (held / "a.ini").write_bytes(b"y" * 70_000)
    os.utime(held / "a.ini", (time.time() - 30 * DAY,) * 2)
    leaves, stays = (task / "deep/data.txt").stat().st_size, 70_000 + (task / "README.md").stat().st_size
    plan = h.plan(cfg, only={"archive"})
    action, = plan["actions"]
    assert action["bytes"] == leaves
    assert sum(size for row, size in plan["rows"].items() if "stays here" in row) == stays
    assert sum(plan["rows"].values()) == leaves + stays and h.accounting(plan["rows"], plan["actions"]) == "OK"
    done = h.apply(plan, cfg, only={"archive"}, summary=True, recycler=forbidden)
    assert done["failed"] == 0 and round(done["gib"] * h.GIB) == leaves
    assert (held / "a.ini").exists() and not (task / "deep").exists()


def test_the_archive_needs_room_for_the_whole_folder(install, monkeypatch):
    """The zip also holds what stays here."""
    cfg, task, _ = install
    whole = sum(p.stat().st_size for p in task.rglob("*") if p.is_file())
    asked, real = [], h.archive_place
    monkeypatch.setattr(h, "archive_place", lambda cfg, folder, size: asked.append(size) or real(cfg, folder, size))
    run(cfg)
    assert asked == [whole, whole]


def test_a_folder_that_cannot_be_measured_is_held_and_the_rest_goes_on(install, monkeypatch):
    cfg, task, _ = install
    other = task.with_name("another-task")
    other.mkdir()
    (other / "data.txt").write_bytes(b"z" * 80_000)
    os.utime(other / "data.txt", (time.time() - 30 * DAY,) * 2)
    real = h.archive_leaves

    def gone(folder, guard):
        if folder.name == "old-task":
            raise FileNotFoundError("deleted meanwhile")
        return real(folder, guard)
    monkeypatch.setattr(h, "archive_leaves", gone)
    plan = h.plan(cfg, only={"archive"})
    assert [Path(a["path"]).name for a in plan["actions"]] == ["another-task"]
    assert ["old-task"] == [Path(i["path"]).name for i in plan["coverage"]["held"]]
    assert h.accounting(plan["rows"], plan["actions"]) == "OK"


def test_the_user_hears_about_finished_work_that_is_all_backups(install, monkeypatch):
    """Housekeep never deletes a backup, so a large folder of them is the user's to decide."""
    cfg, task, _ = install
    cfg["limit_gib"] = 1
    (task / "deep").rename(task / "backup")
    item = {"path": str(task), "bytes": 5 * 1024 ** 3, "written": time.time() - 30 * DAY}
    monkeypatch.setattr(hd.housekeep_space, "last_look", lambda folder: {"began": time.time(), "items": [item]})
    monkeypatch.setattr(hd.housekeep_space, "bytes_now", lambda *args: item["bytes"])
    text = hd.space_note(cfg)
    assert "old-task" in text and "which housekeep never deletes" in text
    monkeypatch.setattr(h, "archive_facts", lambda folder, *more: (_ for _ in ()).throw(OSError("locked")))
    assert "it cannot be read (locked)" in hd.space_note(cfg)


def test_a_root_written_with_dots_counts_the_same(install, tmp_path):
    cfg, _, _ = install
    old_backup(tmp_path)
    cfg["archive_roots"] = {"../mods/backups": 7}
    assert [Path(a["path"]).name for a in h.plan(cfg, only={"archive"})["actions"]] == ["old-task"]


def test_a_few_bytes_are_no_reason_to_zip_a_large_backup(install, tmp_path):
    cfg, _, _ = install
    backup = old_backup(tmp_path, "kept")
    folder = tmp_path / "work/done"
    folder.mkdir(parents=True)
    backup.rename(folder / "backup")
    (folder / "run.py").write_text("x = 1")
    os.utime(folder / "run.py", (time.time() - 30 * DAY,) * 2)
    cfg["archive_roots"] = {str(folder.parent): 7}
    plan = h.plan(cfg, only={"archive"})
    assert [Path(a["path"]).name for a in plan["actions"]] == ["old-task"]
    assert h.accounting(plan["rows"], plan["actions"]) == "OK"
    (folder / "backup/devbench.dll").unlink()                      # small, but nothing stays: it goes as before
    os.utime(folder, (time.time() - 30 * DAY,) * 2)
    assert "done" in [Path(a["path"]).name for a in h.plan(cfg, only={"archive"})["actions"]]


def test_a_folder_stays_when_housekeep_is_updated_while_it_is_zipped(install, monkeypatch):
    cfg, task, _ = install
    module, code = h._archive_module(), [h.cleanup_code_sha256()]
    real = module.archive_folder
    monkeypatch.setattr(h, "cleanup_code_sha256", lambda: code[-1])
    monkeypatch.setattr(module, "archive_folder", lambda *args: (real(*args), code.append("0" * 64))[0])
    monkeypatch.setattr(h, "_archive_module", lambda: module)
    assert run(cfg)["failed"] == 1
    assert (task / "deep/data.txt").exists() and not (task / "ARCHIVED.md").exists()
