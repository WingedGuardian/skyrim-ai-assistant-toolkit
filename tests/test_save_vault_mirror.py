"""Exercise mirroring through vault transactions and recover with the source absent."""

import os

import pytest

from test_save_vault import Clock, Vault, game_save, write_pair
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
