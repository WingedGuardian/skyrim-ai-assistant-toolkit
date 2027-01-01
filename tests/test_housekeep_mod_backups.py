"""Old backups of mods leave the drive only where the user named their folder, and only for an archive on another drive."""
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from test_housekeep_retire import DAY, forbidden, install, run  # noqa: F401  (install is a fixture)
from test_housekeep_rules import h

REAL_PUT_HERE = h.put_here


@pytest.fixture
def backups(install, tmp_path, monkeypatch):  # noqa: F811
    """A mod backup that is idle for a month, in a folder the user named; the archive counts as another drive."""
    cfg, task, nas = install
    root = tmp_path / "mods/manual-installs/backups"
    folder = root / "DevBench-1.39"
    (folder / "SKSE").mkdir(parents=True)
    (folder / "SKSE/devbench.dll").write_bytes(b"x" * 90_000)
    age(folder)
    cfg.update(archive_roots={str(root): 7}, archive_backups=[str(root)])
    monkeypatch.setattr(h, "on_another_drive", lambda a, b: Path(b).is_dir())
    monkeypatch.setattr(h, "put_here", lambda folder: time.time() - 30 * DAY)       # the folders of a test are seconds old
    return cfg, folder, nas


def age(folder, days=30):
    for path in Path(folder).rglob("*"):
        if path.is_file():
            os.utime(path, (time.time() - days * DAY,) * 2)


def test_an_old_mod_backup_leaves_once_its_copy_was_compared(backups):
    cfg, folder, nas = backups
    done = run(cfg)
    assert done["failed"] == 0 and not (folder / "SKSE").exists() and (folder / "ARCHIVED.md").exists()
    h._archive_module().restore_archive(folder / "ARCHIVED.md")
    assert (folder / "SKSE/devbench.dll").read_bytes() == b"x" * 90_000


def test_a_backup_used_within_the_week_stays(backups):
    cfg, folder, _ = backups
    age(folder, 6)
    run(cfg)
    assert (folder / "SKSE/devbench.dll").exists() and not (folder / "ARCHIVED.md").exists()


@pytest.mark.parametrize("why", ["not named by the user", "an archive on the same drive", "the default archive", "no archive there"])
def test_a_backup_stays_without_a_named_folder_and_another_drive(backups, monkeypatch, why):
    cfg, folder, nas = backups
    if why == "not named by the user":
        cfg["archive_backups"] = []
    elif why == "an archive on the same drive":
        monkeypatch.setattr(h, "on_another_drive", lambda a, b: False)
    elif why == "the default archive":
        cfg.update(archive_root=str(cfg["root"] / ".claude/archive"), archive_named=False)
        Path(cfg["archive_root"]).mkdir(parents=True)
    else:
        nas.rename(nas.with_name("gone"))
    assert h.archive_keeps(folder, h.Guard(cfg))
    run(cfg)
    assert (folder / "SKSE/devbench.dll").exists()


def test_every_other_protection_still_holds_in_a_named_backup_folder(backups):
    cfg, folder, _ = backups
    names = ["linked.txt", "known-good-1/a.txt", "trace.etl", "AUDIT_LOG.txt", "globbed.key", "pinned/b.txt"]
    for name in names:
        (folder / "SKSE" / name).parent.mkdir(exist_ok=True)
        (folder / "SKSE" / name).write_bytes(b"k" * 100)
    (folder / "SKSE/pinned/.housekeep-keep").write_text("")
    age(folder)
    link = (folder / "SKSE/linked.txt").as_posix()
    (cfg["root"] / "CLAUDE.md").write_text("[how it was]({})\n".format(link), encoding="utf-8")
    cfg["evidence_docs"] = ["CLAUDE.md"]
    guard = h.Guard(cfg)
    stays = {Path(p).name for p in h.archive_keeps(folder, guard)}
    assert "devbench.dll" not in stays and {"linked.txt", "a.txt", "trace.etl", "audit_log.txt", "b.txt"} <= {n.lower() for n in stays}
    guard.globs = ["*.key"]
    assert "globbed.key" in {Path(p).name for p in h.archive_keeps(folder, guard)}


def test_a_note_that_names_the_backups_folder_keeps_none_and_one_that_names_a_backup_keeps_that(backups):
    cfg, folder, _ = backups
    named = folder.parent / "Follower-2.0"
    named.mkdir()
    (named / "old.dll").write_bytes(b"y" * 90_000)
    age(named)
    (cfg["root"] / "CLAUDE.md").write_text("Backups are under {}/. Undo: `{}/old.dll`\n".format(folder.parent.as_posix(), named.as_posix()), encoding="utf-8")
    cfg["evidence_docs"] = ["CLAUDE.md"]
    assert run(cfg)["failed"] == 0
    assert (named / "old.dll").exists() and not (folder / "SKSE").exists() and (folder / "ARCHIVED.md").exists()


def test_a_link_to_the_named_folder_still_counts_for_every_cleanup_but_the_archive(backups):
    cfg, _, _ = backups
    root = cfg["root"] / "old-mods"                              # no "backup" in its name, so no other rule keeps it
    (root / "Mod-1").mkdir(parents=True)
    (root / "Mod-1/a.dll").write_bytes(b"x")
    (cfg["root"] / "CLAUDE.md").write_text("Old mods are under old-mods/. \n", encoding="utf-8")
    cfg.update(archive_roots={"old-mods": 7}, archive_backups=["old-mods"], evidence_docs=["CLAUDE.md"])
    guard = h.Guard(cfg)
    assert guard.why_protected(root / "Mod-1/a.dll") == "linked evidence"
    assert guard.why_protected(root / "Mod-1/a.dll", archived=True) == ""


def test_a_save_in_a_backup_keeps_the_whole_folder(backups):
    cfg, folder, _ = backups
    (folder / "SKSE/Save1.ess").write_bytes(b"save")
    age(folder)
    run(cfg)
    assert (folder / "SKSE/devbench.dll").exists() and (folder / "SKSE/Save1.ess").exists()


def test_backups_elsewhere_and_every_other_rule_stay_as_strict_as_before(backups, tmp_path):
    cfg, folder, _ = backups
    guard = h.Guard(cfg)
    dll = folder / "SKSE/devbench.dll"
    assert guard.why_protected(dll) == "backup folder", "only an archive may take it: no other class asks for more"
    other = tmp_path / "mods/manual-installs/backups-of-saves/x.bin"
    assert guard.why_protected(other, archived=True) == "backup folder"
    assert guard.why_protected(cfg["root"] / ".claude/backups/kb/x.md", archived=True) == "backup folder"
    assert guard.why_protected(folder.parent / "loose.zip", archived=True) == "backup folder", "nothing is archived but a folder of it"
    above = folder.parent.parent                                 # archived as a whole, say by a shorter archive_roots entry
    assert [Path(p).name for p in h.archive_keeps(above, guard)] == ["devbench.dll"]


@pytest.mark.parametrize("value", ["backups", ["elsewhere"], [7], [""]])
def test_a_backup_folder_has_to_be_one_that_is_archived(tmp_path, value):
    path = tmp_path / "housekeep.json"
    path.write_text(json.dumps({"root": str(tmp_path), "archive_roots": {"mods/backups": 7}, "archive_backups": value}))
    with pytest.raises(ValueError, match="archive_backups"):
        h.load_config(path)
    for own in (".claude", ".claude/backups", ".claude/backups/kb", "."):       # the toolkit's own stores
        path.write_text(json.dumps({"root": str(tmp_path), "archive_roots": {own: 7}, "archive_backups": [own]}))
        with pytest.raises(ValueError, match="archive_backups"):
            h.load_config(path)
    path.write_text(json.dumps({"root": str(tmp_path), "archive_roots": {"mods/backups": 7}, "archive_backups": ["mods/x/../backups"]}))
    assert h.load_config(path)["archive_backups"] == ["mods/x/../backups"]


def test_drives_are_told_apart_and_an_unknown_one_counts_as_the_same(tmp_path):
    (tmp_path / "a").mkdir()
    assert not h.on_another_drive(tmp_path, tmp_path / "a")
    assert not h.on_another_drive(tmp_path, tmp_path / "missing")


@pytest.mark.parametrize("when", ["planned", "applied"])
def test_a_backup_made_this_week_stays_however_old_its_files_look(backups, monkeypatch, when):
    """A copy keeps the times of the file it was made from: a backup of yesterday can look years old."""
    cfg, folder, _ = backups
    plan = h.plan(cfg, only={"archive"})
    monkeypatch.setattr(h, "put_here", lambda folder: time.time() - 6 * DAY)
    if when == "planned":
        plan = h.plan(cfg, only={"archive"})
        assert "DevBench-1.39" not in [Path(a["path"]).name for a in plan["actions"]] and h.accounting(plan["rows"], plan["actions"]) == "OK"
    else:
        assert "DevBench-1.39" in [Path(a["path"]).name for a in plan["actions"]]
    h.apply(plan, cfg, only={"archive"}, summary=True, recycler=forbidden)
    assert (folder / "SKSE/devbench.dll").exists() and not (folder / "ARCHIVED.md").exists()


def test_a_fresh_copy_with_old_file_dates_stays_by_the_times_of_the_drive(backups, monkeypatch):
    cfg, folder, _ = backups
    monkeypatch.setattr(h, "put_here", REAL_PUT_HERE)
    run(cfg)
    assert (folder / "SKSE/devbench.dll").exists() and not (folder / "ARCHIVED.md").exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows carries the time of the last change along")
def test_a_copy_made_by_windows_counts_from_when_it_was_made(tmp_path):
    """PowerShell, robocopy and Python since 3.12 copy with a function that gives the copy the original's times, also the one of
    its last change. Only the time it was created is new then."""
    import ctypes
    old, copy = tmp_path / "old.dll", tmp_path / "copy.dll"
    old.write_bytes(b"y")
    before = h._changed(old)
    time.sleep(0.3)
    assert ctypes.windll.kernel32.CopyFileExW(str(old), str(copy), None, None, None, 0)
    assert h._changed(copy) > before + 0.2


@pytest.mark.parametrize("how", ["an old file written over one in it", "an old file moved into a subfolder", "the folder moved"])
def test_a_backup_counts_from_the_last_time_something_was_put_there(tmp_path, how):
    folder, old = tmp_path / "backup", tmp_path / "old.dll"
    (folder / "deep").mkdir(parents=True)
    (folder / "deep/a.dll").write_bytes(b"x")
    old.write_bytes(b"y")
    for path in (old, folder / "deep/a.dll", folder / "deep", folder):
        os.utime(path, (time.time() - 900 * DAY,) * 2)
    first = h.put_here(folder)
    assert abs(time.time() - first) < 5, "the dates of the files say 900 days"
    time.sleep(0.05)
    if how == "an old file written over one in it":
        shutil.copyfileobj(old.open("rb"), (folder / "deep/a.dll").open("wb"))
        shutil.copystat(old, folder / "deep/a.dll")
    elif how == "an old file moved into a subfolder":
        old.rename(folder / "deep/b.dll")
    else:
        folder = folder.rename(tmp_path / "moved")
    assert h.put_here(folder) > first


def test_nothing_is_zipped_when_the_archive_drive_did_not_answer_at_the_start(backups, monkeypatch):
    """Its backups then count as staying: a zip and a receipt would be made, nothing would leave, and it would never be tried again."""
    cfg, folder, _ = backups
    plan = h.plan(cfg, only={"archive"})
    assert "DevBench-1.39" in [Path(a["path"]).name for a in plan["actions"]]
    monkeypatch.setattr(h, "on_another_drive", lambda a, b: False)
    done = h.apply(plan, cfg, only={"archive"}, summary=True, recycler=forbidden)
    assert done["failed"] == 1 and (folder / "SKSE/devbench.dll").exists() and not (folder / "ARCHIVED.md").exists()


@pytest.mark.parametrize("name", ["saves.zip", "Saves.7Z", "old.bak", "x.tar.gz", "all.rar"])
def test_a_backup_with_an_archive_file_stays_whole_since_saves_can_be_in_it(backups, name):
    cfg, folder, _ = backups
    (folder / "SKSE" / name).write_bytes(b"PK")
    age(folder)
    run(cfg)
    assert (folder / "SKSE/devbench.dll").exists() and (folder / "SKSE" / name).exists()


def test_a_file_of_protected_globs_keeps_the_whole_backup(backups):
    cfg, folder, nas = backups
    cfg["protected_globs"] = ["*/devbench-1.39/skse/keep.txt"]
    (folder / "SKSE/keep.txt").write_text("k")
    age(folder)
    run(cfg)
    assert (folder / "SKSE/devbench.dll").exists() and "DevBench-1.39.zip" not in [z.name for z in nas.rglob("*.zip")]
