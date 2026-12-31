"""Old backups of mods leave the drive only where the user named their folder, and only for an archive on another drive."""
import json
import os
import time
from pathlib import Path

import pytest

from test_housekeep_retire import DAY, forbidden, install, run  # noqa: F401  (install is a fixture)
from test_housekeep_rules import h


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


@pytest.mark.parametrize("value", ["backups", ["elsewhere"], [7], [""]])
def test_a_backup_folder_has_to_be_one_that_is_archived(tmp_path, value):
    path = tmp_path / "housekeep.json"
    path.write_text(json.dumps({"root": str(tmp_path), "archive_roots": {"mods/backups": 7}, "archive_backups": value}))
    with pytest.raises(ValueError, match="archive_backups"):
        h.load_config(path)
    path.write_text(json.dumps({"root": str(tmp_path), "archive_roots": {"mods/backups": 7}, "archive_backups": ["mods/x/../backups"]}))
    assert h.load_config(path)["archive_backups"] == ["mods/x/../backups"]


def test_drives_are_told_apart_and_an_unknown_one_counts_as_the_same(tmp_path):
    (tmp_path / "a").mkdir()
    assert not h.on_another_drive(tmp_path, tmp_path / "a")
    assert not h.on_another_drive(tmp_path, tmp_path / "missing")
