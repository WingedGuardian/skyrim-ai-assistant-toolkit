"""Exercise mirroring through vault transactions and recover with the source absent."""

import json
import os
from pathlib import Path

import pytest

from test_save_vault import Clock, Vault, _legacy, game_save, write_pair
from save_vault import INI_EXTS
import save_vault_mirror as mirror


@pytest.fixture
def setup(tmp_path):
    saves, ini = tmp_path / "saves", tmp_path / "ini"
    saves.mkdir()
    ini.mkdir()
    clock = Clock()
    save_vault = Vault(tmp_path / "vault", [saves], is_busy=lambda: False, clock=clock, reserve_gb=0)
    ini_vault = Vault(tmp_path / "vault-config", [ini], is_busy=lambda: False, clock=clock,
                      reserve_gb=0, exts=INI_EXTS)
    write_pair(saves, "Save1", ess=b"earlier ESS", skse=b"earlier SKSE", age=3600)
    config = ini / "Skyrim.ini"
    config.write_bytes(b"earlier INI")
    [old_save] = save_vault.sweep()["captured"]
    [old_ini] = ini_vault.sweep()["captured"]
    game_save(saves, "Save1", b"later ESS", b"later SKSE")
    config.write_bytes(b"later INI")
    save_vault.sweep()
    ini_vault.sweep()
    clock.tick(60)
    assert len(save_vault.sweep()["captured"]) == len(ini_vault.sweep()["captured"]) == 1
    off_drive = tmp_path / "separate-volume"
    off_drive.mkdir()
    return {
        "roots": {"saves": save_vault.root, "config": ini_vault.root},
        "destination": off_drive / "mirror",
        "device": lambda path: path.is_relative_to(off_drive),
        "old_save": old_save, "old_ini": old_ini,
        "saves": saves, "ini": ini, "vault": save_vault, "clock": clock,
    }


def copy(setup, **options):
    return mirror.mirror_vaults(setup["roots"], setup["destination"], device=setup["device"],
                                **({"reserve": 0, "is_busy": lambda: False, "apply": True} | options))


def test_recovers_save_pair_and_old_ini_with_source_unavailable(tmp_path, setup):
    result = copy(setup)
    assert result["state"] == "verified" and result["versions"] == 4
    assert copy(setup) == dict(result, objectsCopied=0)
    for root in setup["roots"].values():
        root.rename(root.with_name(root.name + "-unavailable"))
    for kind, event, expected in (
        ("saves", setup["old_save"], {"Save1.ess": b"earlier ESS", "Save1.skse": b"earlier SKSE"}),
        ("config", setup["old_ini"], {"Skyrim.ini": b"earlier INI"}),
    ):
        target = tmp_path / (kind + "-recovered")
        preview = mirror.restore_version(setup["destination"], kind, event["id"], target)
        assert preview["files"] == sorted(expected) and not target.exists()
        report = mirror.restore_version(setup["destination"], kind, event["id"], target, apply=True)
        assert report["state"] == "restored"
        assert {p.name: p.read_bytes() for p in (target / "restored").iterdir()} == expected


def test_same_size_corruption_fails_copy_and_restore(tmp_path, setup):
    first = copy(setup)
    event = setup["old_save"]
    store = setup["destination"] / "store"
    blob = store / "blobs" / event["ess"]["sha256"]
    damaged = b"?" * blob.stat().st_size
    blob.write_bytes(damaged)
    with pytest.raises(ValueError, match="SHA-256"):
        copy(setup)
    assert mirror.read_snapshot(setup["destination"])["snapshot"] == first["snapshot"]
    assert blob.read_bytes() == damaged
    target = tmp_path / "restore"
    with pytest.raises(ValueError, match="SHA-256"):
        mirror.restore_version(setup["destination"], "saves", event["id"], target, apply=True)
    assert not target.exists()


def test_interrupted_copy_keeps_previous_recovery_point(tmp_path, setup, monkeypatch):
    first = copy(setup)
    game_save(setup["saves"], "Save1", b"third ESS", b"third SKSE")
    setup["vault"].sweep()
    setup["clock"].tick(60)
    assert len(setup["vault"].sweep()["captured"]) == 1
    original = mirror.durable.copy_verified
    calls = []

    def interrupt(*args):
        calls.append(args)
        if len(calls) == 2:
            raise OSError("destination disconnected")
        return original(*args)

    with monkeypatch.context() as patch:
        patch.setattr(mirror.durable, "copy_verified", interrupt)
        with pytest.raises(OSError, match="disconnected"):
            copy(setup)
    assert mirror.read_snapshot(setup["destination"])["snapshot"] == first["snapshot"]
    mirror.restore_version(setup["destination"], "saves", setup["old_save"]["id"],
                           tmp_path / "previous", apply=True)
    assert (tmp_path / "previous/restored/Save1.skse").read_bytes() == b"earlier SKSE"
    next_result = copy(setup)
    assert next_result["snapshot"] != first["snapshot"] and next_result["versions"] == 5
    assert not list(setup["destination"].glob(".mirror-staging-*"))


def test_unavailable_overlapping_and_same_volume_destinations_are_refused(tmp_path, setup):
    with pytest.raises(OSError):
        mirror.mirror_vaults(setup["roots"], tmp_path / "not-mounted" / "mirror", is_busy=lambda: False)
    with pytest.raises(ValueError, match="overlapping"):
        mirror.mirror_vaults(setup["roots"], setup["roots"]["saves"] / "mirror", is_busy=lambda: False)
    with pytest.raises(ValueError, match="another volume"):
        mirror.mirror_vaults(setup["roots"], tmp_path / "same-volume", is_busy=lambda: False)
    assert not (tmp_path / "not-mounted").exists()


def test_low_space_publishes_no_snapshot(setup, monkeypatch):
    usage = type("DiskUsage", (), {"free": 0})
    monkeypatch.setattr(mirror.shutil, "disk_usage", lambda _: usage())
    with pytest.raises(ValueError, match="space"):
        copy(setup)
    assert mirror.snapshot_paths(setup["destination"]) == []


def test_preview_and_busy_gate_write_nothing(setup):
    assert copy(setup, apply=False)["state"] == "preview"
    with pytest.raises(mirror.MirrorDeferred, match="running"):
        copy(setup, is_busy=lambda: True)
    assert not setup["destination"].exists()


def test_restore_cannot_write_into_the_original_save_tree(setup):
    copy(setup)
    with pytest.raises(ValueError, match="overlapping"):
        mirror.restore_version(setup["destination"], "saves", setup["old_save"]["id"],
                               setup["saves"] / "recovery", apply=True)


def test_interrupted_restore_exposes_no_half_pair(tmp_path, setup, monkeypatch):
    copy(setup)
    original = mirror.durable.copy_verified
    calls = 0

    def interrupt(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("restore destination disconnected")
        return original(*args)

    monkeypatch.setattr(mirror.durable, "copy_verified", interrupt)
    target = tmp_path / "recovery"
    with pytest.raises(OSError, match="disconnected"):
        mirror.restore_version(setup["destination"], "saves", setup["old_save"]["id"], target, apply=True)
    assert list(target.iterdir()) == []


def test_incomplete_source_journal_never_publishes(setup):
    event_file = next((setup["roots"]["saves"] / "events").glob("*.jsonl"))
    with event_file.open("ab") as stream:
        stream.write(b'{"event":')
    with pytest.raises(mirror.MirrorDeferred, match="incomplete tail"):
        copy(setup)
    assert not os.path.lexists(setup["destination"])


def journal(setup):
    [path] = (setup["roots"]["saves"] / "events").glob("*.jsonl")
    return path


def edit_event(setup, version, **changes):
    """Rewrite the journal line of one version; a value of None removes the key."""
    lines = []
    for line in journal(setup).read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event.get("id") == version["id"]:
            event = {key: value for key, value in (event | changes).items() if value is not None}
        lines.append(json.dumps(event))
    journal(setup).write_text("\n".join(lines) + "\n", encoding="utf-8")


def transaction(setup, version):
    return setup["roots"]["saves"] / "store" / "transactions" / (version["transaction"] + ".json")


def restored(setup, tmp_path, version, name="back"):
    mirror.restore_version(setup["destination"], "saves", version["id"], tmp_path / name, apply=True)
    return (tmp_path / name / "restored" / "Save1.ess").read_bytes()


def newest_save(setup):
    return setup["vault"].versions("Save1")[-1]


def command(setup, monkeypatch, *arguments):
    """The command line, with the destination taken for another volume and the game for closed."""
    real = mirror.mirror_vaults
    monkeypatch.setattr(mirror, "mirror_vaults", lambda *a: real(
        *a, reserve=0, is_busy=lambda: False, device=setup["device"]))
    return mirror.main([str(a) for a in arguments])


def test_imported_backup_keeps_its_original_time(tmp_path, setup):
    setup["vault"].import_legacy(_legacy(tmp_path, setup["saves"], "Old", b"L" * 30, "20261013-000000-aaaaaa-0"))
    [event] = [e for e in setup["vault"].events() if e["event"] == "import"]
    copy(setup)
    [entry] = [v for v in mirror.read_snapshot(setup["destination"])["versions"] if v["stem"] == "Old"]
    assert entry["time"] == event["legacy_time"] != event["time"]


def damaged_journal_line(setup, version):
    with journal(setup).open("ab") as stream:
        stream.write(b'{"event": "version", \xff\n')


def damaged_transaction(setup, version):
    transaction(setup, version).write_bytes(b"\0" * 64)


def lone_member(setup, version):
    path = transaction(setup, version)
    record = json.loads(path.read_text(encoding="ascii"))
    del record["groups"][0]["members"][1]
    path.write_text(json.dumps(record), encoding="ascii")


def no_transaction_named(setup, version):
    edit_event(setup, version, transaction=None)


def no_id(setup, version):
    edit_event(setup, version, id=None)


def unusable_time(setup, version):
    edit_event(setup, version, time=[3])


def other_bytes_named(setup, version):
    edit_event(setup, version, ess=dict(version["ess"], sha256="0" * 64))


def same_id_twice(setup, version):
    with journal(setup).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(newest_save(setup)) + "\n")


def damaged_bytes(setup, version):
    blob = setup["roots"]["saves"] / "store" / "blobs" / version["ess"]["sha256"]
    blob.write_bytes(b"?" * version["ess"]["size"])


def lost_bytes(setup, version):
    (setup["roots"]["saves"] / "store" / "blobs" / version["ess"]["sha256"]).unlink()


@pytest.mark.parametrize("damage, lost", [
    (damaged_journal_line, 0), (same_id_twice, 0), (damaged_transaction, 1), (lone_member, 1), (no_transaction_named, 1),
    (no_id, 1), (unusable_time, 1), (other_bytes_named, 1), (damaged_bytes, 1), (lost_bytes, 1)])
def test_one_unreadable_record_is_reported_and_the_rest_mirrored(tmp_path, setup, monkeypatch, capsys, damage, lost):
    """A disk that starts to fail is when the copy matters most: one bad record must not stop all the others."""
    damage(setup, setup["old_save"])
    assert command(setup, monkeypatch, "copy", "--vault", setup["roots"]["saves"], "--to", setup["destination"],
                   "--apply") == 1
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "partial" and len(result["skipped_records"]) == 1
    assert result["versions"] == 4 - lost
    assert restored(setup, tmp_path, newest_save(setup)) == b"later ESS"
    listed = {v["id"] for v in mirror.read_snapshot(setup["destination"])["versions"]}
    assert (setup["old_save"]["id"] in listed) == (lost == 0)


def test_a_vault_with_no_readable_version_publishes_nothing(setup):
    del setup["roots"]["config"]
    for version in setup["vault"].versions("Save1"):
        damaged_transaction(setup, version)
    with pytest.raises(ValueError, match="no version could be read"):
        copy(setup)
    assert mirror.snapshot_paths(setup["destination"]) == []


@pytest.mark.parametrize("rot", [damaged_transaction, no_transaction_named, no_id])
def test_a_mirrored_version_whose_source_record_rots_stays_in_the_next_snapshot(tmp_path, setup, rot):
    first = copy(setup)
    rot(setup, setup["old_save"])
    write_pair(setup["saves"], "Save1", ess=b"third ESS", skse=b"third SKSE", age=3000)
    setup["vault"].sweep()
    setup["clock"].tick(60)
    setup["vault"].sweep()
    second = copy(setup)
    assert second["state"] == "partial" and second["snapshot"] != first["snapshot"] and second["versions"] == 5
    assert restored(setup, tmp_path, setup["old_save"], "old") == b"earlier ESS"
    assert restored(setup, tmp_path, newest_save(setup), "new") == b"third ESS"
    assert copy(setup) == dict(second, objectsCopied=0)                    # and nothing is published twice

    blob = setup["destination"] / "store" / "blobs" / setup["old_save"]["ess"]["sha256"]
    blob.write_bytes(b"?" * blob.stat().st_size)                          # the mirror's own copy is checked first
    with pytest.raises(ValueError, match="SHA-256"):
        copy(setup)


@pytest.mark.parametrize("change", [{"stem": "Renamed"}, {"event": "forgotten"}])
def test_a_readable_history_that_contradicts_the_mirror_is_refused(tmp_path, setup, change):
    first = copy(setup)
    edit_event(setup, setup["old_save"], **change)
    with pytest.raises(ValueError, match="use a new mirror folder"):
        copy(setup)
    assert mirror.read_snapshot(setup["destination"])["snapshot"] == first["snapshot"]
    assert restored(setup, tmp_path, setup["old_save"]) == b"earlier ESS"


def test_an_unfinished_line_in_an_older_journal_does_not_wait_for_ever(setup):
    """Only the newest journal is still written. A line cut off by a power loss in an older month never gets its end."""
    older = journal(setup).with_name("2000-01.jsonl")
    older.write_bytes(b'{"event":')
    result = copy(setup)
    assert result["state"] == "partial" and "2000-01.jsonl" in result["skipped_records"][0]


def test_mirror_without_config_vault_copies_saves(tmp_path, setup):
    missing = setup["roots"]["config"] = tmp_path / "never-made-config"
    result = copy(setup)
    assert result["state"] == "verified" and result["versions"] == 2 and result["missing_vaults"] == [str(missing)]
    assert restored(setup, tmp_path, setup["old_save"]) == b"earlier ESS"


def test_a_vault_that_disappears_keeps_its_mirrored_versions(tmp_path, setup):
    copy(setup)
    setup["roots"]["config"].rename(tmp_path / "gone")
    result = copy(setup)
    assert result["state"] == "partial" and result["versions"] == 4
    assert result["missing_vaults"] == [str(setup["roots"]["config"])]


def test_no_vault_at_all_is_an_error_naming_the_folder(tmp_path, setup):
    setup["roots"] = {"saves": tmp_path / "typo", "config": tmp_path / "typo-config"}
    with pytest.raises(ValueError) as refused:
        copy(setup)
    assert str(tmp_path / "typo") in str(refused.value)
    assert not setup["destination"].exists()


def test_status_by_name_lists_ids(setup, capsys):
    copy(setup)
    newest, old, ini = newest_save(setup), setup["old_save"], setup["old_ini"]
    for name in ("Save1", "save1.ess"):
        assert mirror.main(["status", "--mirror", str(setup["destination"]), "--name", name]) == 0
        assert capsys.readouterr().out.splitlines() == [
            "{} {} saves Save1".format(e["time"], e["id"]) for e in (old, newest)]
    assert mirror.main(["status", "--mirror", str(setup["destination"]), "--name", "Skyrim"]) == 0
    assert " {} config Skyrim".format(ini["id"]) in capsys.readouterr().out.splitlines()[0]
    assert mirror.main(["status", "--mirror", str(setup["destination"]), "--name", "Nothing"]) == 1
    assert "Nothing" in capsys.readouterr().out


def test_restore_works_when_source_drive_errors(tmp_path, setup, monkeypatch):
    """Windows answers some calls on a dying disk with an error that Path.resolve passes on."""
    copy(setup)
    real = Path.resolve

    def resolve(path, *args, **options):
        if path.is_relative_to(setup["saves"]) or path.is_relative_to(setup["ini"]):
            raise OSError(1117, "I/O device error")
        return real(path, *args, **options)
    monkeypatch.setattr(Path, "resolve", resolve)
    assert restored(setup, tmp_path, setup["old_save"]) == b"earlier ESS"
    with pytest.raises(ValueError, match="overlapping"):
        mirror.restore_version(setup["destination"], "saves", setup["old_save"]["id"], setup["saves"] / "new", apply=True)


def test_mirror_carries_restore_instructions(setup):
    copy(setup)
    text = (setup["destination"] / "RESTORE.txt").read_text(encoding="utf-8")
    assert "Python 3.10" in text and "releases" in text
    for action in ("status", "restore"):
        assert "save_vault_mirror.py " + action in text
    assert "made on Windows can only be read on Windows" in text and "made on Linux only on Linux" in text


def test_a_restore_txt_that_was_there_before_is_left_alone(setup):
    setup["destination"].mkdir()
    (setup["destination"] / "RESTORE.txt").write_text("mine", encoding="utf-8")
    copy(setup)
    assert (setup["destination"] / "RESTORE.txt").read_text(encoding="utf-8") == "mine"
