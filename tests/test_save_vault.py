"""Save vault (tools/save_vault.py): every settled version of every save pair is kept, verified, forever.

Temp folders only: every Vault here is built from explicit folders, so no test reads the real profile's saves.
The game is simulated by writing X.ess.tmp and replacing X.ess, the order the vault must not disturb.
Twins: the `sv-*` block in tests/test_mutations.py, one per guarded clause.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import REPO

sys.path.insert(0, str(REPO / "tools"))
import save_vault  # noqa: E402
from save_vault import EXTS, PAIR_GRACE_S, SETTLE_S, Vault  # noqa: E402

WINDOWS = os.name == "nt"


class Clock:
    def __init__(self):
        self.t = time.time() + 10_000          # well after any file this test writes

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += s


def write_pair(folder, stem, ess=b"E" * 300, skse=b"S" * 50, age=None):
    paths = []
    for ext, data in ((".ess", ess), (".skse", skse)):
        if data is None:
            continue
        p = folder / (stem + ext)
        p.write_bytes(data)
        if age is not None:
            t = time.time() - age
            os.utime(p, (t, t))
        paths.append(p)
    return paths


def game_save(folder, stem, ess, skse=b"S2" * 25):
    """The game's order: write the temporary file, then replace the save with it."""
    for ext, data in ((".ess", ess), (".skse", skse)):
        tmp = folder / (stem + ext + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, folder / (stem + ext))


@pytest.fixture(autouse=True)
def this_process_keeps_its_priority(monkeypatch):
    """Most tests run the watcher in the test process, which would stay slowed down for the rest of the suite. They also
    run its passes without the pause between them, and that starves a folder search in the background. The priorities are
    tested in a child (test_the_watcher_takes_normal_disk_priority_and_only_its_search_gives_it_up)."""
    monkeypatch.setattr(save_vault, "set_watcher_priority", list)
    monkeypatch.setattr(save_vault, "put_thread_in_background", lambda: None)


@pytest.fixture
def bed(tmp_path):
    saves = tmp_path / "My Games" / "Saves"
    saves.mkdir(parents=True)
    clock = Clock()
    state = {"busy": False}
    vault = Vault(tmp_path / "vault", [saves], is_busy=lambda: state["busy"], clock=clock, reserve_gb=0)
    return {"saves": saves, "vault": vault, "clock": clock, "state": state, "root": tmp_path / "vault"}


def versions(vault, stem):
    return vault.versions(stem)


def test_a_settled_pair_is_kept_with_both_members(bed):
    write_pair(bed["saves"], "Save1", age=3600)
    out = bed["vault"].sweep()
    assert len(out["captured"]) == 1
    e = out["captured"][0]
    assert e["ess"]["size"] == 300 and e["skse"]["size"] == 50 and e["note"] == ""
    assert bed["vault"].verify()["bad"] == []


def test_one_version_holds_both_members(bed):
    write_pair(bed["saves"], "Save1", age=3600)
    bed["vault"].sweep()
    [e] = versions(bed["vault"], "Save1")
    tx = bed["vault"].store.inspect(e["transaction"])
    assert sorted(Path(r["path"]).suffix for r in tx["groups"][0]["members"]) == [".ess", ".skse"]


def test_a_pair_still_being_written_is_not_captured(bed):
    write_pair(bed["saves"], "Save1", age=3600)
    v = bed["vault"]
    v.sweep()                                               # first version kept
    p = bed["saves"] / "Save1.ess"
    p.write_bytes(b"F" * 300)
    t = bed["clock"]() - 1                                  # just written, by the vault's clock
    os.utime(p, (t, t))
    assert v.sweep()["captured"] == []
    bed["clock"].tick(SETTLE_S + 1)
    assert len(v.sweep()["captured"]) == 1


def test_tmp_files_are_never_captured(bed):
    write_pair(bed["saves"], "Save1", age=3600)
    for name in ("Save1.ess.tmp", "Other.ess.tmp"):
        (bed["saves"] / name).write_bytes(b"partial")
        os.utime(bed["saves"] / name, (bed["clock"]() - 1, bed["clock"]() - 1))      # being written now
    pairs, _, _ = bed["vault"].scan()
    key = next(k for k, p in pairs.items() if p["stem"] == "Save1")
    assert not bed["vault"].due(key, pairs[key], bed["clock"](), bed["vault"].kept())   # never queued
    out = bed["vault"].sweep()
    assert out["captured"] == []                            # Save1 is mid-write; Other.ess.tmp is no save
    assert not any(e["stem"].lower().startswith("other") for e in bed["vault"].events())


def test_unchanged_pair_is_not_kept_twice(bed):
    write_pair(bed["saves"], "Save1", age=3600)
    bed["vault"].sweep()
    bed["clock"].tick(100)
    assert bed["vault"].sweep()["captured"] == []
    assert len(versions(bed["vault"], "Save1")) == 1
    pairs, _, _ = bed["vault"].scan()
    key = next(iter(pairs))
    assert not bed["vault"].due(key, pairs[key], bed["clock"](), bed["vault"].kept())   # skipped before any link


def test_every_version_of_an_overwritten_slot_is_kept(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Quicksave0", ess=b"1" * 300, age=3600)
    v.sweep()
    for n in (b"2", b"3"):
        game_save(s, "Quicksave0", n * 300)
        for p in s.glob("Quicksave0.*"):
            os.utime(p, (c() - 100, c() - 100))
        v.sweep()                                           # sees the change; its settle clock starts
        c.tick(SETTLE_S + 1)
        v.sweep()
    kept = versions(v, "Quicksave0")
    assert len(kept) == 3
    assert len({e["ess"]["sha256"] for e in kept}) == 3


def test_a_missing_cosave_is_recorded_not_an_error(bed):
    write_pair(bed["saves"], "Save2", skse=None, age=3600)
    out = bed["vault"].sweep()
    assert out["errors"] == [] and len(out["captured"]) == 1
    assert out["captured"][0]["skse"] is None and out["captured"][0]["note"] == "co-save missing"


def test_a_late_cosave_joins_its_pair(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    p = s / "Save3.ess"
    p.write_bytes(b"E" * 300)
    os.utime(p, (c() - (SETTLE_S + 5), c() - (SETTLE_S + 5)))     # settled, but younger than the partner grace
    assert v.sweep()["captured"] == []
    q = s / "Save3.skse"
    q.write_bytes(b"S" * 50)
    os.utime(q, (c() - (SETTLE_S + 5), c() - (SETTLE_S + 5)))
    v.sweep()                                               # sees the partner arrive
    c.tick(SETTLE_S + 1)
    [e] = v.sweep()["captured"]
    assert e["skse"] is not None and e["ess"] is not None


def test_one_failed_listing_is_not_a_vanish(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    paths = write_pair(s, "Save4", age=3600)
    v.sweep()
    for p in paths:
        p.unlink()
    c.tick(15)
    assert v.sweep()["vanished"] == []
    c.tick(15)
    [e] = v.sweep()["vanished"]
    assert e["stem"] == "Save4" and e["last"] == versions(v, "Save4")[-1]["id"]


def test_a_removed_pair_is_recorded_vanished_once(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    for p in write_pair(s, "Save5", age=3600):
        pass
    v.sweep()
    for p in s.glob("Save5.*"):
        p.unlink()
    for _ in range(5):
        c.tick(15)
        v.sweep()
    assert sum(1 for e in v.events() if e.get("event") == "vanished") == 1


def test_unreadable_folder_is_not_vanished(bed, tmp_path):
    s, c = bed["saves"], bed["clock"]
    write_pair(s, "Save6", age=3600)
    bed["vault"].sweep()
    moved = tmp_path / "elsewhere"
    s.rename(moved)                                         # the folder itself is gone (drive unplugged, renamed)
    for _ in range(4):
        c.tick(15)
        bed["vault"].sweep()
    assert not any(e.get("event") == "vanished" for e in bed["vault"].events())


def test_the_game_can_replace_a_save_while_the_vault_reads_it(bed, monkeypatch):
    """The vault reads only its own staging link: with that link held OPEN, the game's tmp->replace of the live save
    succeeds, and the kept version is the one that had settled, byte for byte."""
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Quicksave1", ess=b"OLD" * 100, age=3600)
    real = save_vault.durable.digest
    fired = {}

    def digest_while_holding_the_link_open(path, deadline=None):
        if "staging-links" in str(path) and str(path).lower().endswith(".ess") and not fired:
            with open(path, "rb") as held:
                held.read(10)
                game_save(s, "Quicksave1", b"NEW" * 100)    # raises if a handle blocked the replace
                fired["x"] = True
        return real(path, deadline)

    monkeypatch.setattr(save_vault.durable, "digest", digest_while_holding_the_link_open)
    [e] = v.sweep()["captured"]
    assert fired and (s / "Quicksave1.ess").read_bytes() == b"NEW" * 100
    blob = v.store.root / "blobs" / e["ess"]["sha256"]
    assert blob.read_bytes() == b"OLD" * 100


def test_a_save_during_the_stores_own_copy_still_keeps_the_settled_version(bed, monkeypatch):
    """On POSIX the game's replace moves the link's change time mid-copy; the store's recheck fails once and the
    retry, on the SAME links, keeps the settled bytes (re-linking would take the next version and lose this one).
    On Windows st_ctime is the creation time, so the recheck passes and only the outcome is checked."""
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Quicksave2", ess=b"OLD" * 100, age=3600)
    real = save_vault.durable.copy_verified
    fired = {}

    def copy_then_game_saves(source, target, deadline=None):
        info = real(source, target, deadline)
        if "staging-links" in str(source) and "store" in str(target) and not fired:
            fired["x"] = True
            game_save(s, "Quicksave2", b"NEW" * 100)
        return info

    monkeypatch.setattr(save_vault.durable, "copy_verified", copy_then_game_saves)
    [e] = v.sweep()["captured"]
    assert fired
    assert (v.store.root / "blobs" / e["ess"]["sha256"]).read_bytes() == b"OLD" * 100


def test_the_capture_never_reads_a_live_save(bed, monkeypatch):
    """Every read the capture makes is of its own staging link, never of the file in Saves (an open live save makes
    the game's replace fail, measured 2026-11-10)."""
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save40", age=3600)
    read = []
    for name in ("digest", "copy_verified"):
        real = getattr(save_vault.durable, name)

        def spy(path, *a, _real=real, **k):
            read.append(str(path))
            return _real(path, *a, **k)
        monkeypatch.setattr(save_vault.durable, name, spy)
    assert len(v.sweep()["captured"]) == 1
    live = os.path.normcase(str(s))
    assert read and not [p for p in read if os.path.normcase(p).startswith(live)]


def test_staging_links_are_removed(bed):
    write_pair(bed["saves"], "Save7", age=3600)
    bed["vault"].sweep()
    assert list((bed["root"] / "staging-links").iterdir()) == []


def test_events_survive_a_second_capture(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save8", age=3600)
    v.sweep()
    first = [e["id"] for e in v.events()]
    game_save(s, "Save8", b"Z" * 300)
    for p in s.glob("Save8.*"):
        os.utime(p, (c() - 100, c() - 100))
    v.sweep()
    c.tick(SETTLE_S + 1)
    v.sweep()
    ids = [e["id"] for e in v.events()]
    assert ids[:len(first)] == first and len(ids) == len(first) + 1


@pytest.mark.parametrize("damage", [b"\xff\xfe{\n", b"\0" * 40 + b"\n", b"3\n", b'{"event":\n'])
def test_a_damaged_event_line_hides_no_other_version(bed, damage):
    write_pair(bed["saves"], "Save1", age=3600)
    bed["vault"].sweep()
    [log] = (bed["root"] / "events").glob("*.jsonl")
    log.write_bytes(damage + log.read_bytes())
    (bed["root"] / "status" / "kept.json").unlink()                # the index is rebuilt from the same lines
    assert len(versions(bed["vault"], "Save1")) == 1
    assert len(bed["vault"].kept()["pairs"]) == 1


def test_a_lost_state_file_costs_no_recapture(bed):
    write_pair(bed["saves"], "Save9", age=3600)
    bed["vault"].sweep()
    (bed["root"] / "status" / "state.json").unlink()
    again = Vault(bed["root"], [bed["saves"]], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0)
    assert again.sweep()["captured"] == []


def test_only_one_pair_per_pass_while_the_game_runs(bed):
    for n in range(4):
        write_pair(bed["saves"], "Save%d" % (20 + n), ess=bytes([65 + n]) * 300, age=3600)
    bed["state"]["busy"] = True
    out = bed["vault"].sweep()
    assert len(out["captured"]) == 1 and out["pending"] == 3
    bed["state"]["busy"] = False
    assert len(bed["vault"].sweep()["captured"]) == 3


def test_busy_counts_unknown_as_running(monkeypatch):
    def boom(*a, **k):
        raise OSError("no tasklist")
    monkeypatch.setattr(save_vault.subprocess, "run", boom)
    assert save_vault.busy() is True


@pytest.mark.parametrize("program", ["SkyrimVR.exe", "SkyrimSE.exe", "TESV.exe"])
def test_every_editions_program_counts_as_the_game_running(monkeypatch, program):
    """Legendary Edition's program is TESV.exe."""
    listed = '"{}","4242"\n'.format(program) if os.name == "nt" else program + "\n"
    monkeypatch.setattr(save_vault.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listed))
    assert save_vault.busy() is True
    monkeypatch.setattr(save_vault.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='"notepad.exe","1"\n'))
    assert save_vault.busy() is False


def test_restore_without_apply_writes_nothing(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save10", age=3600)
    v.sweep()
    for p in s.glob("Save10.*"):
        p.unlink()
    before = sorted(os.listdir(s))
    plan = v.restore("Save10")
    assert plan["mode"] == "put-back" and plan["apply"] is False and sorted(os.listdir(s)) == before


def test_a_vanished_pair_is_put_back_byte_for_byte(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save11", ess=b"Q" * 300, skse=b"R" * 50, age=3600)
    v.sweep()
    for p in s.glob("Save11.*"):
        p.unlink()
    v.restore("Save11", apply=True)
    assert (s / "Save11.ess").read_bytes() == b"Q" * 300 and (s / "Save11.skse").read_bytes() == b"R" * 50


def test_a_present_pair_is_never_overwritten_without_replace(bed):
    write_pair(bed["saves"], "Save12", age=3600)
    bed["vault"].sweep()
    with pytest.raises(FileExistsError):
        bed["vault"].restore("Save12", apply=True)


def test_replace_vaults_the_current_pair_first(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save13", ess=b"A" * 300, age=3600)
    v.sweep()
    old = versions(v, "Save13")[-1]["id"]
    (s / "Save13.ess").write_bytes(b"B" * 300)               # changed, not yet seen by any sweep
    v.restore("Save13", event_id=old, replace=True, apply=True)
    assert (s / "Save13.ess").read_bytes() == b"A" * 300
    assert any(e["ess"]["size"] == 300 and e["id"] != old for e in versions(v, "Save13"))
    blobs = {e["ess"]["sha256"] for e in versions(v, "Save13")}
    import hashlib
    assert hashlib.sha256(b"B" * 300).hexdigest() in blobs   # the overwritten version was kept first


def test_restore_into_the_live_folder_is_refused_while_the_game_runs(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save14", age=3600)
    v.sweep()
    for p in s.glob("Save14.*"):
        p.unlink()
    bed["state"]["busy"] = True
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save14", apply=True)


def test_restore_as_a_new_name_never_clobbers(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save15", age=3600)
    v.sweep()
    v.restore("Save15", as_stem="Save15-restored", apply=True)
    assert (s / "Save15-restored.ess").exists()
    with pytest.raises(FileExistsError):
        v.restore("Save15", as_stem="Save15-restored", apply=True)


def test_a_blob_that_does_not_verify_is_named(bed):
    write_pair(bed["saves"], "Save16", age=3600)
    v = bed["vault"]
    v.sweep()
    [e] = versions(v, "Save16")
    blob = v.store.root / "blobs" / e["ess"]["sha256"]
    os.chmod(blob, 0o666)
    blob.write_bytes(b"corrupt")
    out = v.verify()
    assert [tx for tx, _ in out["bad"]] == [e["transaction"]]


def test_an_existing_blob_is_never_replaced(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save17", ess=b"K" * 300, age=3600)
    write_pair(s, "Save18", ess=b"K" * 300, age=3600)        # identical bytes: one blob
    v.sweep()
    blobs = list((v.store.root / "blobs").iterdir())
    stamp = {b.name: b.stat().st_mtime_ns for b in blobs}
    assert len(blobs) == 2                                   # one shared .ess blob + one shared .skse blob
    c.tick(1)
    write_pair(s, "Save19", ess=b"K" * 300, age=3600)
    v.sweep()
    assert {b.name: b.stat().st_mtime_ns for b in (v.store.root / "blobs").iterdir()} == stamp


def test_legacy_import_is_idempotent_and_skips_empty_records(bed, tmp_path):
    old = tmp_path / "legacy"
    old.mkdir()
    (old / "Save1.ess").write_bytes(b"L" * 300)
    import hashlib
    sha = hashlib.sha256(b"L" * 300).hexdigest()
    orig = str(bed["saves"] / "Save1.ess")
    recs = [{"id": "20261013-000000-aaaaaa-0", "time": "2026-10-13T00:00:00", "originals": [orig, orig[:-4] + ".skse"],
             "ess": {"original": orig, "backup": str(old / "Save1.ess"), "sha256": sha, "size": 300},
             "note": "co-save missing"},
            {"id": "20261013-000001-bbbbbb-0", "originals": [orig], "note": "no file existed (nothing to back up)"}]
    m = tmp_path / "manifest.jsonl"
    m.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    first = bed["vault"].import_legacy(m)
    assert (first["imported"], first["skipped"], first["failed"]) == (1, 1, [])
    assert bed["vault"].import_legacy(m) == {"imported": 0, "skipped": 0, "failed": []}
    assert (old / "Save1.ess").read_bytes() == b"L" * 300


def test_legacy_hash_mismatch_is_refused(bed, tmp_path):
    old = tmp_path / "legacy"
    old.mkdir()
    (old / "Save1.ess").write_bytes(b"L" * 300)
    orig = str(bed["saves"] / "Save1.ess")
    rec = {"id": "x-0", "originals": [orig], "ess": {"original": orig, "backup": str(old / "Save1.ess"),
                                                       "sha256": "0" * 64, "size": 300}}
    m = tmp_path / "manifest.jsonl"
    m.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    out = bed["vault"].import_legacy(m)
    assert out["imported"] == 0 and len(out["failed"]) == 1


def test_stale_heartbeat_reports_watcher_down(bed):
    write_pair(bed["saves"], "Save30", age=3600)
    bed["vault"].sweep()
    beat = json.loads((bed["root"] / "status" / "heartbeat.json").read_text())
    alive, _ = save_vault.watcher_status(bed["root"], now=beat["last_sweep"] + 10)
    dead, line = save_vault.watcher_status(bed["root"], now=beat["last_sweep"] + save_vault.STALE_S + 1)
    assert alive is True and dead is False and "NOT RUNNING" in line
    missing, _ = save_vault.watcher_status(bed["root"].parent / "nowhere")
    assert missing is False


def test_a_stale_heartbeat_with_an_owned_watch_lock_is_stalled(bed):
    bed["vault"].sweep()
    beat = json.loads((bed["root"] / "status" / "heartbeat.json").read_text())
    with save_vault.exclusive(bed["root"] / "status" / "watch.lock", 0):
        healthy, line = save_vault.watcher_status(bed["root"], now=beat["last_sweep"] + save_vault.STALE_S + 1)
        assert not healthy and "STALLED" in line and "start it" not in line


def test_a_watcher_without_its_first_heartbeat_is_not_reported_stopped(bed):
    with save_vault.exclusive(bed["root"] / "status" / "watch.lock", 0):
        healthy, line = save_vault.watcher_status(bed["root"])
        assert not healthy and "WAITING FOR FIRST SWEEP" in line and "start it" not in line


@pytest.mark.parametrize("previous_age", [10, save_vault.STALE_S + 1])
def test_watcher_replaces_previous_heartbeat_before_startup_work(bed, monkeypatch, previous_age):
    from skyguard.vault_watch import running

    vault, root, clock = bed["vault"], bed["root"], bed["clock"]
    vault.sweep()
    clock.tick(previous_age)
    real_cleanup = vault.clean_staging

    def slow_cleanup():
        healthy, line = save_vault.watcher_status(root, now=clock())
        assert not healthy and "WAITING FOR FIRST SWEEP" in line and "start it" not in line
        clock.tick(save_vault.STALE_S + 1)
        assert running(root, now=clock())
        healthy, line = save_vault.watcher_status(root, now=clock())
        assert not healthy and "STALLED" in line and "first sweep incomplete" in line and "start it" not in line
        real_cleanup()

    monkeypatch.setattr(vault, "clean_staging", slow_cleanup)
    monkeypatch.setattr(save_vault.time, "sleep", lambda _: None)
    assert save_vault.watch(lambda: vault, stop=iter([False, True]).__next__) == 0
    healthy, line = save_vault.watcher_status(root, now=clock())
    assert healthy and "running" in line and "first sweep incomplete" not in line


def test_a_watcher_that_stops_during_startup_is_immediately_reported_stopped(bed):
    from skyguard.vault_watch import running

    assert save_vault.watch(lambda: bed["vault"], stop=lambda: True) == 0
    now = bed["clock"]()
    assert not running(bed["root"], now=now)
    healthy, line = save_vault.watcher_status(bed["root"], now=now)
    assert not healthy and "NOT RUNNING" in line and "start it" in line


def test_a_second_watcher_exits(bed):
    root = bed["root"]
    from modding_harness.locking import exclusive
    with exclusive(root / "status" / "watch.lock", 0):
        assert save_vault.watch(lambda: bed["vault"], stop=lambda: True) == 0


def test_the_vault_never_deletes_what_it_stored():
    """Outside its own staging links, save_vault.py has no unlink/rmtree/remove: nothing it stored can go."""
    tree = ast.parse((REPO / "tools" / "save_vault.py").read_text(encoding="utf-8"))
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
                "unlink", "rmtree", "remove", "rmdir", "removedirs"):
            offenders.append(ast.unparse(node))
    # the only removals: its own staging links and parts, and in a restore's rollback the file that restore itself
    # just wrote, or (after a successful replace) the set-aside member already kept as a vault version
    allowed = {"link.unlink()", "part.unlink(missing_ok=True)", "os.unlink(target)", "os.unlink(aside)"}
    assert set(offenders) <= allowed, offenders


def test_the_vault_store_must_be_outside_the_save_folders(tmp_path):
    saves = tmp_path / "Saves"
    saves.mkdir()
    with pytest.raises(ValueError):
        Vault(saves / "vault", [saves], is_busy=lambda: False, reserve_gb=0)


def test_discovery_reads_save_dirs_and_the_override(tmp_path):
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    assert save_vault.discover(tmp_path, env={"SAVE_VAULT_FOLDERS": str(a) + os.pathsep + str(b)}) == [a, b]
    found = save_vault.discover(tmp_path, env={"SKYRIM_SAVE_DIRS": str(a), "SKYGUARD_NO_KNOWN_FOLDERS": "1",
                                               "USERPROFILE": str(tmp_path / "nohome"), "HOME": str(tmp_path / "nohome")})
    assert a in found and b not in found


def test_paths_file_adds_vault_folders_and_preserves_both_save_pairs(tmp_path):
    project = tmp_path / "project"
    a, b = tmp_path / "Vault saves A", tmp_path / "Vault saves B"
    for folder in (project, a, b):
        folder.mkdir()
    (project / "skyrim-paths.env").write_text(
        "SKYRIM_SAVE_DIRS='{}'\n".format(os.pathsep.join((a.as_posix(), b.as_posix()))), encoding="utf-8")
    env = {"SKYGUARD_NO_KNOWN_FOLDERS": "1", "USERPROFILE": str(tmp_path / "nohome"),
           "HOME": str(tmp_path / "nohome")}
    assert save_vault.discover(project, env=env) == [a, b]
    write_pair(a, "Save30", age=3600)
    write_pair(b, "Save31", age=3600)
    vault = save_vault.Vault(tmp_path / "vault", save_vault.discover(project, env=env),
                            is_busy=lambda: False, reserve_gb=0)
    result = vault.sweep()
    assert len(result["captured"]) == 2
    for stem in ("Save30", "Save31"):
        version, = versions(vault, stem)
        assert version["ess"]["size"] == 300 and version["skse"]["size"] == 50
    assert vault.verify()["bad"] == []


def test_bad_vault_path_setting_does_not_hide_valid_folders(tmp_path, capsys):
    valid = tmp_path / "Saves"
    valid.mkdir()
    (tmp_path / "skyrim-paths.env").write_text(
        "SKYRIM_SAVE_DIRS='unterminated\nSKYRIM_SAVE_DIRS='{}'\n".format(valid.as_posix()), encoding="utf-8")
    env = {"SKYGUARD_NO_KNOWN_FOLDERS": "1", "USERPROFILE": str(tmp_path / "nohome"),
           "HOME": str(tmp_path / "nohome")}
    assert valid in save_vault.discover(tmp_path, env=env)
    assert "SKYRIM_SAVE_DIRS" in capsys.readouterr().err


def test_a_marked_folder_is_watched(tmp_path):
    kept = tmp_path / "_CLAUDE_OUTPUT" / "baseline"
    kept.mkdir(parents=True)
    (kept / ".protect-saves").write_text("")
    found = save_vault.discover(tmp_path, env={"SKYGUARD_NO_KNOWN_FOLDERS": "1", "USERPROFILE": str(tmp_path / "x"),
                                               "HOME": str(tmp_path / "x")})
    assert kept in found


# ---- review 2026-11-10 (BLOCK on d4cdc0e): one test per finding

def test_a_changed_pair_waits_one_settle_period(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save50", ess=b"A" * 300, age=3600)
    v.sweep()
    (s / "Save50.ess").write_bytes(b"B" * 300)
    os.utime(s / "Save50.ess", (c() - 3600, c() - 3600))       # an old mtime: only the settle clock can hold it
    assert v.sweep()["captured"] == []
    c.tick(SETTLE_S + 1)
    assert len(v.sweep()["captured"]) == 1


def test_a_young_file_waits_even_on_first_sight(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    for p in write_pair(s, "Save51"):
        os.utime(p, (c() - 2, c() - 2))
    assert v.sweep()["captured"] == []


def _patch_live_links(bed, monkeypatch, fake):
    """Replace os.link for links FROM the saves folder only. The store publishes with os.link on POSIX
    (durable.publish_new: link, then unlink the .part), and save_vault.os is the one os module, so a blanket patch
    broke or counted the store's own publish: CI 43158003086, Linux only (Windows publishes by rename)."""
    real_link = save_vault.os.link
    saves = os.path.normcase(str(bed["saves"])) + os.sep

    def link(src, dst, *a, **k):
        if os.path.normcase(str(src)).startswith(saves):
            return fake(src, dst)
        return real_link(src, dst, *a, **k)
    monkeypatch.setattr(save_vault.os, "link", link)


def test_a_locked_save_is_kept_by_copy(bed, monkeypatch):
    """os.link fails on a locked save (deny WA); the copy's own mtime is new, so the live file's stat decides."""
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save52", age=3600)

    def no_link(*a, **k):
        raise PermissionError(5, "Access is denied")
    _patch_live_links(bed, monkeypatch, no_link)
    out = v.sweep()
    assert len(out["captured"]) == 1, out                 # the sweep's own errors, if any, say why (Linux CI)
    [e] = out["captured"]
    assert e["ess"]["size"] == 300 and list((bed["root"] / "staging-links").iterdir()) == []


def test_another_volume_waits_while_the_game_runs(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save53", age=3600)

    def no_link(*a, **k):
        raise OSError(17, "cross-device")
    _patch_live_links(bed, monkeypatch, no_link)
    monkeypatch.setattr(Vault, "_same_volume", lambda self, path: False)
    bed["state"]["busy"] = True
    out = v.sweep()
    assert out["captured"] == [] and out["deferred"] == 1 and out["errors"] == []
    bed["state"]["busy"] = False
    out = v.sweep()
    assert len(out["captured"]) == 1, out


def test_one_pair_that_cannot_be_kept_does_not_starve_the_rest(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Old", ess=b"O" * 300, age=7200)
    write_pair(s, "New", ess=b"N" * 300, age=3600)              # newest first in the queue
    real = Vault.capture

    def capture(self, key, pair):
        return None if pair["stem"] == "New" else real(self, key, pair)
    monkeypatch.setattr(Vault, "capture", capture)
    bed["state"]["busy"] = True
    out = v.sweep()
    assert [e["stem"] for e in out["captured"]] == ["Old"]
    for _ in range(save_vault.FAIL_REPORT):
        c.tick(15)
        v.sweep()
    alive, line = save_vault.watcher_status(bed["root"], now=c())
    assert alive is False and "New" in line                      # a pair that keeps failing is reported


def test_a_leftover_tmp_does_not_block_its_pair_forever(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save54", age=3600)
    tmp = s / "Save54.ess.tmp"
    tmp.write_bytes(b"crashed save")
    os.utime(tmp, (c() - save_vault.TMP_LIVE_S - 60, c() - save_vault.TMP_LIVE_S - 60))
    out = v.sweep()
    assert len(out["captured"]) == 1 and out["stale_tmp"] == [str(tmp)]


def _legacy(tmp_path, saves, stem, data, rid):
    import hashlib
    old = tmp_path / ("legacy-" + stem)
    old.mkdir()
    (old / (stem + ".ess")).write_bytes(data)
    orig = str(saves / (stem + ".ess"))
    rec = {"id": rid, "time": "2026-10-13T00:00:00", "originals": [orig, orig[:-4] + ".skse"],
           "ess": {"original": orig, "backup": str(old / (stem + ".ess")), "sha256": hashlib.sha256(data).hexdigest(),
                   "size": len(data)}, "note": "co-save missing"}
    m = tmp_path / ("manifest-" + stem + ".jsonl")
    m.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    return m


def test_legacy_backups_can_be_listed_and_restored(bed, tmp_path):
    m = _legacy(tmp_path, bed["saves"], "Save55", b"L" * 300, "20261013-000000-cccccc-0")
    bed["vault"].import_legacy(m)
    [e] = bed["vault"].versions("Save55")
    assert e["legacy"] is True
    bed["vault"].restore("Save55", apply=True)
    assert (bed["saves"] / "Save55.ess").read_bytes() == b"L" * 300


def test_legacy_import_stays_idempotent_beside_a_running_watcher(bed, tmp_path):
    m = _legacy(tmp_path, bed["saves"], "Save56", b"W" * 300, "20261013-000000-dddddd-0")
    watcher = bed["vault"]                                       # holds its state in memory
    cli = Vault(bed["root"], [bed["saves"]], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0)
    assert cli.import_legacy(m)["imported"] == 1
    write_pair(bed["saves"], "Save57", age=3600)
    watcher.sweep()                                              # writes its own (older) state
    again = Vault(bed["root"], [bed["saves"]], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0)
    assert again.import_legacy(m)["imported"] == 0
    assert sum(1 for e in again.events() if e.get("event") == "import") == 1


def test_two_processes_keep_one_version_once(bed):
    write_pair(bed["saves"], "Save58", age=3600)
    other = Vault(bed["root"], [bed["saves"]], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0)
    pairs, _, _ = other.scan()
    stale_view = other.kept()                                    # taken before the first process keeps it
    bed["vault"].sweep()
    key = next(iter(pairs))
    assert other.due(key, pairs[key], bed["clock"](), stale_view)
    assert other.capture(key, pairs[key]) is None               # the capture re-checks under the lock
    assert len(bed["vault"].versions("Save58")) == 1


def test_replace_keeps_the_current_pair_even_with_a_tmp_beside_it(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save59", ess=b"A" * 300, age=3600)
    v.sweep()
    old = v.versions("Save59")[-1]["id"]
    (s / "Save59.ess").write_bytes(b"C" * 300)
    os.utime(s / "Save59.ess", (c() - 3600, c() - 3600))
    (s / "Save59.ess.tmp").write_bytes(b"x")
    os.utime(s / "Save59.ess.tmp", (c() - 1, c() - 1))
    v.restore("Save59", event_id=old, replace=True, apply=True)
    import hashlib
    assert hashlib.sha256(b"C" * 300).hexdigest() in {e["ess"]["sha256"] for e in v.versions("Save59")}


def test_now_does_not_shorten_the_wait_while_the_game_runs(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    for p in write_pair(s, "Save60"):
        os.utime(p, (c() - 5, c() - 5))                          # 5 s old: --now alone would take it
    bed["state"]["busy"] = True
    assert v.sweep(force=True)["captured"] == []
    bed["state"]["busy"] = False
    assert len(v.sweep(force=True)["captured"]) == 1


def _by_the_harness():
    """True when the CALLER is the test launcher's audit hook (tests/harness_isolation.py resolves every os.link and
    os.stat path to keep writes inside the fixture). MEASURED 2026-11-11: under the launcher every resolve of a live
    save name came from there and none from the vault; without it there are none. Those calls are the test
    harness's, not the vault's, so the spies below do not count them."""
    frame = sys._getframe(2)                 # a frame walk reads no file (traceback would os.stat: recursion)
    while frame is not None:
        if frame.f_code.co_filename.endswith("harness_isolation.py"):
            return True
        frame = frame.f_back
    return False


def test_scanning_never_opens_a_live_save_by_name(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save61", age=3600)
    opened = []
    for name in ("stat", "lstat"):
        real = getattr(save_vault.os, name)

        def spy(path, *a, _real=real, **k):
            if not _by_the_harness():
                opened.append(str(path))
            return _real(path, *a, **k)
        monkeypatch.setattr(save_vault.os, name, spy)
    real_isfile = save_vault.os.path.isfile
    monkeypatch.setattr(save_vault.os.path, "isfile",
                        lambda p: (_by_the_harness() or opened.append(str(p))) and False or real_isfile(p))
    assert len(v.sweep()["captured"]) == 1
    live = os.path.normcase(str(s))
    assert not [p for p in opened if os.path.normcase(p).startswith(live) and p.lower().endswith(EXTS)]


def test_a_vault_watching_nothing_is_not_reported_running(tmp_path):
    v = Vault(tmp_path / "vault", [], is_busy=lambda: False, reserve_gb=0)
    v.sweep()
    alive, line = save_vault.watcher_status(tmp_path / "vault")
    assert alive is False and "NO SAVE FOLDER" in line


def test_a_version_without_a_cosave_never_orphans_the_present_one(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save62", skse=None, age=3600)
    v.sweep()
    (s / "Save62.skse").write_bytes(b"S" * 50)
    with pytest.raises(FileExistsError):
        v.restore("Save62", replace=True)                        # the dry run already says no


def test_restore_as_refuses_paths_and_a_running_game(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save63", age=3600)
    v.sweep()
    with pytest.raises(ValueError):
        v.restore("Save63", as_stem="../escape", apply=True)
    bed["state"]["busy"] = True
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save63", as_stem="Save63-b", apply=True)


def test_links_left_by_a_crash_are_cleared_at_watcher_start(bed):
    stray = bed["root"] / "staging-links" / "dead-Save64.ess"
    stray.write_bytes(b"x")
    bed["vault"].clean_staging()
    assert not stray.exists()


def test_a_lost_index_is_rebuilt_from_the_events(bed):
    write_pair(bed["saves"], "Save65", age=3600)
    bed["vault"].sweep()
    (bed["root"] / "status" / "kept.json").unlink()
    again = Vault(bed["root"], [bed["saves"]], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0)
    assert again.sweep()["captured"] == [] and len(again.versions("Save65")) == 1


def test_now_still_waits_out_a_write_in_progress(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    for p in write_pair(s, "Save66"):
        os.utime(p, (c() - 0.5, c() - 0.5))
    assert v.sweep(force=True)["captured"] == []


def test_the_watcher_clears_stray_links_when_it_starts(bed):
    stray = bed["root"] / "staging-links" / "dead-Save67.ess"
    stray.write_bytes(b"x")
    save_vault.watch(lambda: bed["vault"], stop=lambda: True)
    assert not stray.exists()


def test_an_old_tmp_file_is_never_kept_as_a_save(bed):
    s, c = bed["saves"], bed["clock"]
    junk = s / "Other.ess.tmp"
    junk.write_bytes(b"left over")
    os.utime(junk, (c() - 3600, c() - 3600))
    bed["vault"].sweep()
    assert not [e for e in bed["vault"].events() if e.get("stem", "").lower().startswith("other")]


# ---- re-review 2026-11-10 (BLOCK on 0c7a8dd) and the INI vault

def test_the_capture_resolves_no_live_save_name(bed, monkeypatch):
    """The store is handed the staging link, so its path resolution (a handle on the name) never touches the save;
    the one remaining open of a live name is os.link, once per member."""
    import pathlib
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save70", age=3600)
    resolved, linked = [], []
    real_resolve = pathlib.Path.resolve
    monkeypatch.setattr(pathlib.Path, "resolve", lambda self, *a, **k: (
        _by_the_harness() or resolved.append(str(self))) and False or real_resolve(self, *a, **k))
    real_link = save_vault.os.link
    _patch_live_links(bed, monkeypatch, lambda src, dst: linked.append(str(src)) or real_link(src, dst))
    assert len(v.sweep()["captured"]) == 1
    live = [str(s / "Save70.ess"), str(s / "Save70.skse")]
    assert not [r for r in resolved if os.path.normcase(r) in map(os.path.normcase, live)]
    assert sorted(map(os.path.normcase, linked)) == sorted(map(os.path.normcase, live))


def test_a_pair_the_game_starts_saving_is_skipped_before_linking(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save71", age=3600)
    pairs, _, _ = v.scan()
    tmp = s / "Save71.ess.tmp"
    tmp.write_bytes(b"writing")
    os.utime(tmp, (c() - 1, c() - 1))
    linked = []
    monkeypatch.setattr(save_vault.os, "link", lambda *a: linked.append(a))
    key = next(iter(pairs))
    assert v.capture(key, pairs[key]) is None and linked == []


def test_another_volume_is_copied_never_linked(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save72", age=3600)
    monkeypatch.setattr(Vault, "_same_volume", lambda self, folder: False)
    linked = []
    _patch_live_links(bed, monkeypatch, lambda *a: linked.append(a))
    out = v.sweep()
    assert len(out["captured"]) == 1 and linked == [], out


def test_deferred_pairs_do_not_starve_a_same_volume_folder(tmp_path):
    far, near = tmp_path / "Far" / "Saves", tmp_path / "Near" / "Saves"
    far.mkdir(parents=True)
    near.mkdir(parents=True)
    for n in range(save_vault.BUSY_TRIES + 1):
        write_pair(far, "Far%d" % n, ess=bytes([70 + n]) * 300, age=100 + n)      # newest: first in the queue
    write_pair(near, "Near", ess=b"N" * 300, age=7200)
    v = Vault(tmp_path / "vault", [far, near], is_busy=lambda: True, clock=Clock(), reserve_gb=0)
    v._same_volume = lambda folder: os.path.normcase(str(near)) == os.path.normcase(str(folder))
    out = v.sweep()
    assert [e["stem"] for e in out["captured"]] == ["Near"] and out["deferred"] == save_vault.BUSY_TRIES + 1


def test_a_failure_count_clears_once_the_pair_is_kept_elsewhere_or_gone(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Bad", ess=b"B" * 300, age=7200)
    write_pair(s, "Gone", ess=b"G" * 300, age=7200)
    real = Vault.capture
    monkeypatch.setattr(Vault, "capture", lambda self, key, pair, ignore_tmp=False: None)
    for _ in range(save_vault.FAIL_REPORT):
        c.tick(15)
        v.sweep()
    assert save_vault.watcher_status(bed["root"], now=c())[0] is False
    monkeypatch.setattr(Vault, "capture", real)
    other = Vault(bed["root"], [s], is_busy=lambda: False, clock=c, reserve_gb=0)
    other.sweep(only="Bad")                                      # kept by another process
    for p in s.glob("Gone.*"):
        p.unlink()                                               # and the other one is deleted
    monkeypatch.setattr(Vault, "capture", lambda self, key, pair, ignore_tmp=False: None)
    c.tick(15)
    v.sweep()
    assert save_vault.watcher_status(bed["root"], now=c())[0] is True


def test_an_unreadable_folder_is_reported(bed, tmp_path):
    other = tmp_path / "Other" / "Saves"
    other.mkdir(parents=True)
    v = Vault(tmp_path / "vault2", [bed["saves"], other], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0)
    other.rmdir()
    v.sweep()
    alive, line = save_vault.watcher_status(tmp_path / "vault2", now=bed["clock"]())
    assert alive is False and "folder unreadable" in line


def test_restore_checks_the_game_before_looking_at_the_saves(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save73", age=3600)
    v.sweep()
    bed["state"]["busy"] = True

    def looked(*a, **k):
        raise AssertionError("listed the save folder before the game check")
    monkeypatch.setattr(Vault, "_listed", staticmethod(looked))
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save73", replace=True, apply=True)


def test_replace_refuses_when_the_current_pair_could_not_be_kept(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save74", ess=b"A" * 300, age=3600)
    v.sweep()
    old = v.versions("Save74")[-1]["id"]
    (s / "Save74.ess").write_bytes(b"D" * 300)
    os.utime(s / "Save74.ess", (c() - 3600, c() - 3600))
    monkeypatch.setattr(Vault, "capture", lambda self, key, pair, ignore_tmp=False: None)
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save74", event_id=old, replace=True, apply=True)
    assert (s / "Save74.ess").read_bytes() == b"D" * 300           # nothing replaced


def test_copy_to_writes_plain_names(bed, tmp_path):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save75", ess=b"T" * 300, age=3600)
    v.sweep()
    out = tmp_path / "out"
    v.restore("Save75", to=str(out), apply=True)
    assert (out / "Save75.ess").read_bytes() == b"T" * 300 and (out / "Save75.skse").exists()


def test_legacy_import_waits_for_the_game(bed, tmp_path):
    m = tmp_path / "manifest.jsonl"
    m.write_text("", encoding="utf-8")
    bed["state"]["busy"] = True
    with pytest.raises(save_vault.PreservationFailed):
        bed["vault"].import_legacy(m)


def test_a_save_replaced_between_scan_and_link_is_not_kept_under_the_old_signature(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save76", ess=b"1" * 300, age=3600)
    pairs, _, _ = v.scan()
    key = next(iter(pairs))
    game_save(s, "Save76", b"2" * 300)                          # replaced after the listing; its .tmp is gone again
    assert v.capture(key, pairs[key]) is None
    assert v.versions("Save76") == []


def test_a_heartbeat_with_no_folders_is_not_ok(tmp_path):
    v = Vault(tmp_path / "vault", [], is_busy=lambda: False, reserve_gb=0)
    v.heartbeat(True, 0)
    assert json.loads((tmp_path / "vault" / "status" / "heartbeat.json").read_text())["ok"] is False


def test_busy_counts_an_empty_process_list_as_running(monkeypatch):
    class R:
        stdout = ""
    monkeypatch.setattr(save_vault.subprocess, "run", lambda *a, **k: R())
    assert save_vault.busy() is True


def test_the_logon_task_names_its_user_and_escapes_paths():
    xml = save_vault.task_xml("C:/P&Q/pythonw.exe", "C:/a<b>/save_vault.py", '--project "C:/x&y" ', "DOM\\me")
    assert xml.count("<UserId>DOM\\me</UserId>") == 2
    assert "P&amp;Q" in xml and "a&lt;b&gt;" in xml and "x&amp;y" in xml and "P&Q" not in xml


@pytest.mark.parametrize("marker", ["PYTEST_CURRENT_TEST", "HARNESS_FIXTURE_ROOT"])
def test_no_logon_task_is_registered_under_a_test_harness(monkeypatch, tmp_path, marker):
    """setup.sh and the CLI are run by hundreds of tests; none may leave a real scheduled task on the machine."""
    ran = []
    monkeypatch.setenv("SAVE_VAULT_DIR", str(tmp_path / "vault"))     # a broken guard still writes nothing real
    monkeypatch.setattr(save_vault.subprocess, "run", lambda *a, **k: ran.append(a) or pytest.fail("ran schtasks"))
    for k in ("PYTEST_CURRENT_TEST", "HARNESS_FIXTURE_ROOT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv(marker, "1")
    with pytest.raises(SystemExit, match="refused under a test harness"):
        save_vault.install_task('--project "x" ')
    assert ran == []


def test_windows_task_commands_run_without_a_console(tmp_path, monkeypatch):
    from types import SimpleNamespace

    flag = 0x08000000
    calls = []

    def record(argv, **kwargs):
        calls.append((argv[1], kwargs.get("creationflags")))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(save_vault, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(save_vault.getpass, "getuser", lambda: "fixture-user")
    monkeypatch.setattr(save_vault.subprocess, "CREATE_NO_WINDOW", flag, raising=False)
    monkeypatch.setattr(save_vault.subprocess, "run", record)
    monkeypatch.setattr(save_vault, "default_root", lambda: tmp_path)
    assert save_vault.install_task("") == 0
    assert save_vault.main(["uninstall-task"]) == 0
    assert calls == [("/Create", flag), ("/Run", flag), ("/Delete", flag)]


def test_a_stopped_watcher_line_says_how_to_start_it(tmp_path):
    alive, line = save_vault.watcher_status(tmp_path / "none")
    assert alive is False and "python tools/save_vault.py watch" in line and "schtasks /Run /TN SkyrimSaveVault" in line


def test_a_rebuilt_index_remembers_a_vanished_pair(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save77", age=3600)
    v.sweep()
    for p in s.glob("Save77.*"):
        p.unlink()
    for _ in range(save_vault.VANISH_MISSES):
        c.tick(15)
        v.sweep()
    (bed["root"] / "status" / "kept.json").unlink()
    again = Vault(bed["root"], [s], is_busy=lambda: False, clock=c, reserve_gb=0)
    assert any(p.get("gone") for p in again.kept()["pairs"].values())


def test_a_returning_pair_is_no_longer_gone(bed):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    paths = write_pair(s, "Save78", age=3600)
    data = [p.read_bytes() for p in paths]
    v.sweep()
    for p in paths:
        p.unlink()
    for _ in range(save_vault.VANISH_MISSES):
        c.tick(15)
        v.sweep()
    for p, d in zip(paths, data):
        p.write_bytes(d)
        os.utime(p, (c() - 3600, c() - 3600))
    c.tick(15)
    v.sweep()
    assert not any(p.get("gone") for p in v.kept()["pairs"].values())


def test_every_version_of_an_ini_is_kept_and_can_be_put_back(tmp_path):
    cfg = tmp_path / "My Games" / "Skyrim VR"
    cfg.mkdir(parents=True)
    c = Clock()
    v = Vault(tmp_path / "ini-vault", [cfg], is_busy=lambda: False, clock=c, reserve_gb=0, exts=save_vault.INI_EXTS)
    ini = cfg / "SkyrimPrefs.ini"
    ini.write_text("[Display]\nfGamma=1.0\n")
    os.utime(ini, (c() - 3600, c() - 3600))
    v.sweep()
    ini.write_text("[Display]\nfGamma=1.5\n")
    os.utime(ini, (c() - 1800, c() - 1800))                      # a later write: a later mtime
    v.sweep()
    c.tick(SETTLE_S + 1)
    v.sweep()
    kept = v.versions("SkyrimPrefs")
    assert len(kept) == 2 and kept[0]["note"] == ""
    ini.unlink()
    v.restore("SkyrimPrefs", event_id=kept[0]["id"], apply=True)
    assert "fGamma=1.0" in ini.read_text()


def test_one_watcher_sweeps_both_vaults(bed, tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "Skyrim.ini").write_text("x")
    os.utime(cfg / "Skyrim.ini", (bed["clock"]() - 3600, bed["clock"]() - 3600))
    write_pair(bed["saves"], "Save79", age=3600)
    ini = Vault(tmp_path / "ini-vault", [cfg], is_busy=lambda: False, clock=bed["clock"], reserve_gb=0,
                exts=save_vault.INI_EXTS)
    monkeypatch.setattr(save_vault.time, "sleep", lambda s: None)
    calls = iter([False, True])
    save_vault.watch(lambda: bed["vault"], lambda: next(calls), lambda: ini)
    assert bed["vault"].versions("Save79") and ini.versions("Skyrim")


# ---- review round 3 (BLOCK on 35374ac)

def test_replace_keeps_the_current_pair_even_from_a_vault_that_does_not_watch_its_folder(bed, tmp_path):
    s, c = bed["saves"], bed["clock"]
    write_pair(s, "Save80", ess=b"A" * 300, age=3600)
    bed["vault"].sweep()
    old = bed["vault"].versions("Save80")[-1]["id"]
    (s / "Save80.ess").write_bytes(b"E" * 300)
    os.utime(s / "Save80.ess", (c() - 3600, c() - 3600))
    elsewhere = tmp_path / "Elsewhere"
    elsewhere.mkdir()
    cli = Vault(bed["root"], [elsewhere], is_busy=lambda: False, clock=c, reserve_gb=0)   # restore without --folder
    cli.restore("Save80", event_id=old, replace=True, apply=True)
    import hashlib
    assert hashlib.sha256(b"E" * 300).hexdigest() in {e["ess"]["sha256"] for e in cli.versions("Save80")}


def test_replace_refuses_when_the_present_pair_cannot_be_read(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save81", age=3600)
    v.sweep()
    old = v.versions("Save81")[-1]["id"]
    for p in s.glob("Save81.*"):
        p.unlink()
    (s / "Save81.ess").mkdir()                                   # present by name, not a file the scan can keep
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save81", event_id=old, replace=True, apply=True)


def test_a_vault_that_fails_to_start_does_not_stop_the_other(bed, monkeypatch):
    write_pair(bed["saves"], "Save82", age=3600)
    monkeypatch.setattr(save_vault.time, "sleep", lambda s: None)
    calls = iter([False, True])

    def broken():
        raise OSError("Documents unreachable")
    save_vault.watch(lambda: bed["vault"], lambda: next(calls), broken)
    assert bed["vault"].versions("Save82")


def test_a_second_watcher_on_the_ini_vault_alone_also_blocks(bed, tmp_path):
    ini_root = tmp_path / "ini-vault"
    ini = Vault(ini_root, [], is_busy=lambda: False, reserve_gb=0, exts=save_vault.INI_EXTS)
    write_pair(bed["saves"], "Save83", age=3600)
    from modding_harness.locking import exclusive
    calls = iter([False, True])                                  # one pass at most, should the lock be ignored
    with exclusive(ini_root / "status" / "watch.lock", 0):
        save_vault.watch(lambda: bed["vault"], lambda: next(calls), lambda: ini)
    assert bed["vault"].versions("Save83") == []                 # it exited before sweeping anything


def test_other_volume_pairs_cost_one_game_check_per_pass(tmp_path):
    far = tmp_path / "Far" / "Saves"
    far.mkdir(parents=True)
    for n in range(10):
        write_pair(far, "Far%d" % n, ess=bytes([65 + n]) * 300, age=3600 + n)
    calls = []
    v = Vault(tmp_path / "vault", [far], is_busy=lambda: calls.append(1) or True, clock=Clock(), reserve_gb=0)
    v._same_volume = lambda folder: False
    out = v.sweep()
    assert out["deferred"] == 10 and len(calls) <= 2


def test_a_restore_that_fails_on_the_second_file_changes_neither(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save84", ess=b"A" * 300, skse=b"a" * 50, age=3600)
    v.sweep()
    old = v.versions("Save84")[-1]["id"]
    for p in s.glob("Save84.*"):
        p.unlink()
    real = save_vault.durable.copy_verified

    def fail_on_skse(src, dst, deadline=None):
        if str(dst).endswith(".skse") or ".vault-" in str(dst) and src.name == v.versions("Save84")[-1]["skse"]["sha256"]:
            raise OSError(28, "No space left")
        return real(src, dst, deadline)
    monkeypatch.setattr(save_vault.durable, "copy_verified", fail_on_skse)
    with pytest.raises(OSError):
        v.restore("Save84", event_id=old, apply=True)
    assert not (s / "Save84.ess").exists() and not list(s.glob(".vault-*"))


def test_a_publish_that_fails_midway_leaves_nothing_behind(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save85", age=3600)
    v.sweep()
    for p in s.glob("Save85.*"):
        p.unlink()
    real = save_vault.durable.publish_new

    def second_fails(part, target):
        if str(target).endswith(".skse"):
            raise OSError(5, "Access is denied")
        return real(part, target)
    monkeypatch.setattr(save_vault.durable, "publish_new", second_fails)
    with pytest.raises(OSError):
        v.restore("Save85", apply=True)
    assert not list(s.glob("Save85*")) and not list(s.glob(".vault-*"))


def test_a_replace_that_fails_midway_puts_the_current_pair_back(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save91", ess=b"1" * 300, skse=b"1" * 50, age=3600)
    v.sweep()
    old = v.versions("Save91")[-1]["id"]
    for p, d in ((s / "Save91.ess", b"2" * 300), (s / "Save91.skse", b"2" * 50)):
        p.write_bytes(d)
        os.utime(p, (c() - 3600, c() - 3600))
    real = save_vault.durable.publish_new

    def second_fails(part, target):
        if str(target).endswith(".skse"):
            raise OSError(5, "Access is denied")
        return real(part, target)
    monkeypatch.setattr(save_vault.durable, "publish_new", second_fails)
    with pytest.raises(OSError):
        v.restore("Save91", event_id=old, replace=True, apply=True)
    assert (s / "Save91.ess").read_bytes() == b"2" * 300 and (s / "Save91.skse").read_bytes() == b"2" * 50
    assert not list(s.glob(".vault-*"))


def test_to_a_save_folder_waits_for_the_game(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save92", age=3600)
    v.sweep()
    bed["state"]["busy"] = True
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save92", to=str(s), apply=True)


def test_a_slow_folder_search_does_not_hold_up_the_sweeps(bed, monkeypatch):
    """The search walks the install. Under disk load one took 6.5 minutes, and no save was kept meanwhile."""
    monkeypatch.setattr(save_vault, "FOLDER_REFRESH_S", -1)
    monkeypatch.setattr(save_vault.time, "sleep", lambda s: None)
    released, searching, during, calls = threading.Event(), threading.Event(), [], []

    def factory():
        calls.append(1)
        if len(calls) == 2:
            searching.set()
            released.wait(1)
            searching.clear()
        return bed["vault"]
    monkeypatch.setattr(bed["vault"], "sweep", lambda **_: during.append(1) if searching.is_set() else None)
    until = time.monotonic() + 5
    save_vault.watch(factory, lambda: len(during) >= 3 or time.monotonic() > until)
    released.set()
    assert len(during) >= 3


def test_a_folder_found_by_a_later_search_is_watched_and_the_clocks_go_on(bed, tmp_path, monkeypatch):
    """The new vault was built while the old one went on sweeping: what the old one knows by then counts."""
    more = tmp_path / "more"
    more.mkdir()
    write_pair(more, "Late", age=3600)
    monkeypatch.setattr(save_vault, "FOLDER_REFRESH_S", -1)
    monkeypatch.setattr(save_vault.time, "sleep", lambda s: None)
    old, built = bed["vault"], []

    def factory():
        built.append(old if not built else Vault(old.root, [bed["saves"], more], is_busy=lambda: False,
                                                 clock=bed["clock"], reserve_gb=0))
        return built[-1]
    until = time.monotonic() + 5
    save_vault.watch(factory, lambda: bool(old.versions("Late")) or time.monotonic() > until)
    assert old.versions("Late")
    assert built[1].state is old.state


@pytest.fixture
def watched_install(tmp_path, monkeypatch):
    """`save_vault.py watch` for a made-up user, ended after the first pass for which `enough()` is true (or 5 s)."""
    from functools import partial
    from skyguard import save_sentinel
    home, project, root = tmp_path / "home", tmp_path / "project", tmp_path / "vault"
    documents = home / "Documents" / "My Games" / "Skyrim Special Edition" / "Saves"
    documents.mkdir(parents=True)
    project.mkdir()
    for name in ("SAVE_VAULT_FOLDERS", "SAVE_VAULT_CONFIG_FOLDERS", "SKYRIM_SAVE_DIRS", "SKYRIM_CONFIG_DIR", "OneDrive"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SKYGUARD_NO_KNOWN_FOLDERS", "1")
    monkeypatch.setattr(save_vault, "Vault", partial(Vault, is_busy=lambda: False, reserve_gb=0))

    class Ended(Exception):
        pass

    def run(search, enough):
        until = time.monotonic() + 5

        def after_a_pass(_):
            if enough() or time.monotonic() > until:
                raise Ended
        monkeypatch.setattr(save_sentinel, "marked_folders", search)
        monkeypatch.setattr(save_vault.time, "sleep", after_a_pass)
        with pytest.raises(Ended):
            save_vault.main(["--vault", str(root), "--project", str(project), "watch"])

    def run_while_searching(stem):
        """Was a version of `stem` kept while the search for marked folders was still going on?"""
        searching, release, kept = threading.Event(), threading.Event(), []

        def blocked(*_):
            searching.set()
            release.wait(3)
            searching.clear()
            return []

        def enough():
            if searching.is_set() and Vault(root, [], reserve_gb=0).versions(stem):
                kept.append(stem)
            return bool(kept)
        try:
            run(blocked, enough)
        finally:
            release.set()
        return bool(kept)

    return {"documents": documents, "project": project, "root": root, "run": run,
            "run_while_searching": run_while_searching}


def test_a_pair_is_kept_while_the_first_folder_search_still_runs(watched_install):
    """After a restart the search for marked folders can take minutes. A save must not wait for it."""
    write_pair(watched_install["documents"], "Early", age=3600)
    assert watched_install["run_while_searching"]("Early")


def test_the_first_pass_watches_the_folders_of_the_last_heartbeat(watched_install):
    marked = watched_install["project"] / "Kept saves"
    marked.mkdir()
    write_pair(marked, "Marked", age=3600)
    Vault(watched_install["root"], [marked], reserve_gb=0).heartbeat(True, 0)
    assert watched_install["run_while_searching"]("Marked")


# What Windows itself says about a watcher that came up with low disk priority, as its sign-in task starts it.
WATCHER_WITH_LOW_DISK_PRIORITY = """
import ctypes, json, os, sys, threading
from ctypes import wintypes as w
kernel, ntdll = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
kernel.GetCurrentProcess.restype = kernel.GetCurrentThread.restype = w.HANDLE
kernel.GetPriorityClass.argtypes = (w.HANDLE,)
ntdll.NtSetInformationProcess.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG)
for query in (ntdll.NtQueryInformationProcess, ntdll.NtQueryInformationThread):
    query.argtypes = (w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG, ctypes.c_void_p)
me, low, seen = kernel.GetCurrentProcess(), w.ULONG(1), {}


def disk_priority(query, handle, which):
    value = w.ULONG(99)
    assert query(handle, which, ctypes.byref(value), 4, None) == 0
    return value.value


def process():
    return [disk_priority(ntdll.NtQueryInformationProcess, me, 33), kernel.GetPriorityClass(me)]


def thread():
    return disk_priority(ntdll.NtQueryInformationThread, kernel.GetCurrentThread(), 22)


assert ntdll.NtSetInformationProcess(me, 33, ctypes.byref(low), 4) == 0
seen["process at start"] = process()
tools, vault, project = sys.argv[1:]
sys.path.insert(0, tools)
import save_vault
from skyguard import save_sentinel
searching = threading.Event()


def blocked_search(*_):
    seen["search thread"] = thread()
    searching.set()
    threading.Event().wait(60)
    return []


def after_the_first_pass(_):
    assert searching.wait(30)
    seen["process"], seen["saving thread"] = process(), thread()
    print(json.dumps(seen), flush=True)
    os._exit(0)


save_sentinel.marked_folders, save_vault.time.sleep = blocked_search, after_the_first_pass
save_vault.main(["--vault", vault, "--project", project, "watch"])
"""


@pytest.mark.skipif(not WINDOWS, reason="Windows disk priorities")
def test_the_watcher_takes_normal_disk_priority_and_only_its_search_gives_it_up(watched_install, monkeypatch):
    """With low disk priority a watcher on a busy disk reads next to nothing, and no save is kept."""
    monkeypatch.setenv("SAVE_VAULT_RESERVE_GB", "0")
    r = subprocess.run([sys.executable, "-B", "-c", WATCHER_WITH_LOW_DISK_PRIORITY, str(REPO / "tools"),
                        str(watched_install["root"]), str(watched_install["project"])],
                       capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                       creationflags=0x08000000 | 0x00000020)               # no window; starts at normal CPU priority
    assert r.returncode == 0, r.stderr
    seen = json.loads(r.stdout.splitlines()[-1])
    very_low, low, normal = 0, 1, 2
    cpu_at_start = seen["process at start"][1]
    # A job object around the test run can pin the CPU class; the disk priority is free even then.
    cpu = 0x4000 if cpu_at_start == 0x20 else cpu_at_start
    assert seen == {"process at start": [low, cpu_at_start], "process": [normal, cpu],
                    "saving thread": normal, "search thread": very_low}


def test_a_priority_that_windows_refuses_is_in_the_watch_record(bed, monkeypatch, tmp_path):
    monkeypatch.setattr(save_vault, "set_watcher_priority", lambda: ["disk"])
    log = tmp_path / "watch.log"
    assert save_vault.watch(lambda: bed["vault"], lambda: True, log=log) == 0
    assert re.search("^.* note: .*disk priority", log.read_text(encoding="utf-8"), re.M)


@pytest.mark.parametrize("outcome", ["found", "nothing", "failed"])
def test_no_folder_yet_is_no_alarm_while_the_first_search_still_runs(watched_install, outcome):
    """An install whose only save folder is a marked one: the search is what finds it, and it can take minutes."""
    root, marked = watched_install["root"], watched_install["project"] / "Kept saves"
    marked.mkdir()
    watched_install["documents"].rmdir()
    searching, release, during = threading.Event(), threading.Event(), []

    def search(*_):
        searching.set()
        release.wait(3)
        if outcome == "failed":
            raise ValueError("drive not ready")
        return [marked] if outcome == "found" else []

    def enough():
        line = save_vault.watcher_status(root)[1]
        if searching.is_set() and not release.is_set():
            during.append(line)
            release.set()
            return False
        return release.is_set() and "STILL SEARCHING" not in line
    watched_install["run"](search, enough)
    assert during and "STILL SEARCHING" in during[0] and "check discovery" not in during[0]
    alive, line = save_vault.watcher_status(root)
    assert (alive and "running (1 folders" in line) if outcome == "found" else "WATCHING NO SAVE FOLDER" in line


def test_folders_the_user_replaced_are_not_remembered(watched_install, tmp_path, monkeypatch):
    """SAVE_VAULT_FOLDERS names the only folders to watch: one from the last run must not come back."""
    before, now = tmp_path / "before", tmp_path / "now"
    before.mkdir()
    now.mkdir()
    Vault(watched_install["root"], [before], reserve_gb=0).heartbeat(True, 0)
    assert save_vault.remembered_folders(watched_install["root"], env={}) == [str(before)]
    monkeypatch.setenv("SAVE_VAULT_FOLDERS", str(now))
    watched_install["run"](lambda *_: [], lambda: True)
    beat = json.loads((watched_install["root"] / "status" / "heartbeat.json").read_text(encoding="utf-8"))
    assert beat["folders"] == [str(now)]


@pytest.mark.parametrize("text", [None, "", "[]", "{}", '{"folders": 3}', '{"folders": [3, null]}'])
def test_an_unreadable_heartbeat_remembers_no_folder(tmp_path, text):
    (tmp_path / "status").mkdir()
    if text is not None:
        (tmp_path / "status" / "heartbeat.json").write_text(text, encoding="utf-8")
    assert save_vault.remembered_folders(tmp_path, env={}) == []


def test_discover_without_marked_search_does_not_walk_the_install(tmp_path, monkeypatch):
    from skyguard import save_sentinel
    monkeypatch.setattr(save_sentinel, "marked_folders", lambda *_: pytest.fail("walked the install"))
    saves = tmp_path / "Saves"
    saves.mkdir()
    env = {"SKYRIM_SAVE_DIRS": str(saves), "SKYGUARD_NO_KNOWN_FOLDERS": "1", "USERPROFILE": str(tmp_path / "x"),
           "HOME": str(tmp_path / "x")}
    assert save_vault.discover(tmp_path, env=env, marked=False) == [saves]


def test_a_failed_folder_search_is_reported_and_a_later_one_clears_it(watched_install, monkeypatch):
    """The watcher goes on with the folders it has: without a word, a newly marked folder would just stay unwatched."""
    root, searches = watched_install["root"], []
    monkeypatch.setattr(save_vault, "FOLDER_REFRESH_S", -1)                       # search again as soon as one ended

    def notes():
        return json.loads((root / "status" / "heartbeat.json").read_text(encoding="utf-8"))["notes"]

    def failing(*_):
        searches.append(1)
        raise ValueError("drive not ready")
    watched_install["run"](failing, lambda: len(searches) >= 3 and bool(notes()))
    assert ["drive not ready" in note for note in notes()] == [True]
    log = (root / "status" / "watch.log").read_text(encoding="utf-8")
    assert len(re.findall("^.* note: .*drive not ready", log, re.M)) == 1         # once, not once per search
    alive, line = save_vault.watcher_status(root)
    assert alive and "drive not ready" in line
    del searches[:]
    watched_install["run"](lambda *_: [] if searches else failing(), lambda: bool(searches) and not notes())
    assert notes() == []


def test_a_note_in_the_watch_record_is_not_taken_for_the_stop(tmp_path):
    log = tmp_path / "status" / "watch.log"
    save_vault.record_watch(log, "started (pid 4242)")
    save_vault.record_watch(log, "note: the folder search failed")
    line = save_vault.watcher_status(tmp_path)[1]
    assert "pid 4242" in line and "no stop record" in line and "search" not in line
    save_vault.record_watch(log, "stopped: OSError: note: disk gone")
    assert "disk gone" in save_vault.watcher_status(tmp_path)[1]


def test_a_vault_that_recovers_on_refresh_takes_its_lock(bed, tmp_path, monkeypatch):
    ini_root = tmp_path / "ini-vault"
    tries = {"n": 0}

    def flaky():
        tries["n"] += 1
        if tries["n"] == 1:
            raise OSError("Documents unreachable")
        return Vault(ini_root, [], is_busy=lambda: False, reserve_gb=0, exts=save_vault.INI_EXTS)
    monkeypatch.setattr(save_vault, "FOLDER_REFRESH_S", -1)
    monkeypatch.setattr(save_vault.time, "sleep", lambda s: None)
    seen, until = {}, time.monotonic() + 5

    def stop():
        if (ini_root / "status").is_dir():                   # the search found it; the watcher takes the lock a pass later
            from modding_harness.locking import exclusive
            try:
                with exclusive(ini_root / "status" / "watch.lock", 0):
                    seen["free"] = True
            except TimeoutError:
                seen["free"] = False
            return not seen["free"] or time.monotonic() > until
        return False
    save_vault.watch(lambda: bed["vault"], stop, flaky)
    assert seen == {"free": False}


def test_a_corrupt_stored_copy_is_never_restored(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save86", age=3600)
    v.sweep()
    e = v.versions("Save86")[-1]
    blob = v.store.root / "blobs" / e["ess"]["sha256"]
    os.chmod(blob, 0o666)
    blob.write_bytes(b"x" * 300)
    for p in s.glob("Save86.*"):
        p.unlink()
    with pytest.raises(save_vault.PreservationFailed):
        v.restore("Save86", apply=True)
    assert not (s / "Save86.ess").exists()


def test_copy_to_never_overwrites(bed, tmp_path):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save87", age=3600)
    v.sweep()
    out = tmp_path / "out"
    out.mkdir()
    (out / "Save87.skse").write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        v.restore("Save87", to=str(out))
    assert (out / "Save87.skse").read_bytes() == b"mine"


def test_legacy_import_stops_when_the_game_starts(bed, tmp_path):
    m1 = _legacy(tmp_path, bed["saves"], "Save88", b"P" * 300, "20261013-000000-eeeeee-0")
    m2 = _legacy(tmp_path, bed["saves"], "Save89", b"Q" * 300, "20261013-000000-ffffff-0")
    both = tmp_path / "both.jsonl"
    both.write_text(m1.read_text() + m2.read_text(), encoding="utf-8")
    answers = iter([False, False, True])                         # start check, record 1, record 2
    v = Vault(bed["root"], [bed["saves"]], is_busy=lambda: next(answers), clock=bed["clock"], reserve_gb=0)
    with pytest.raises(save_vault.PreservationFailed):
        v.import_legacy(both)
    assert [e["legacy_id"] for e in v.events() if e.get("event") == "import"] == ["20261013-000000-eeeeee-0"]


def test_config_discovery_finds_the_edition_folders(tmp_path):
    docs = tmp_path / "Docs"
    (docs / "My Games" / "Skyrim VR").mkdir(parents=True)
    (docs / "My Games" / "Oblivion").mkdir(parents=True)
    found = save_vault.discover_config(tmp_path, env={"SKYGUARD_NO_KNOWN_FOLDERS": "1", "USERPROFILE": str(tmp_path),
                                                      "HOME": str(tmp_path), "SKYRIM_DOCUMENTS": str(docs),
                                                      "SKYRIM_CONFIG_DIR": str(docs / "My Games" / "Skyrim VR")})
    assert docs / "My Games" / "Skyrim VR" in found and docs / "My Games" / "Oblivion" not in found


def test_another_volume_waits_if_the_game_starts_during_the_pass(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save90", age=3600)
    pairs, _, _ = v.scan()
    key = next(iter(pairs))
    monkeypatch.setattr(Vault, "_same_volume", lambda self, folder: False)
    v._busy = False                                              # the pass began with the game closed
    bed["state"]["busy"] = True                                  # and it started before the copy
    with pytest.raises(save_vault.Deferred):
        v.capture(key, pairs[key])


# ---- 4.1 release review fixes

def test_a_same_size_same_time_rewrite_is_left_beside_the_save_never_deleted(bed):
    """restore --replace removes the set-aside current pair only when its BYTES are the kept version's."""
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save60", ess=b"A" * 300, age=3600)
    v.sweep()
    first = versions(v, "Save60")[-1]["id"]
    st = os.stat(s / "Save60.ess")
    (s / "Save60.ess").write_bytes(b"C" * 300)                # same size ...
    os.utime(s / "Save60.ess", ns=(st.st_atime_ns, st.st_mtime_ns))   # ... and its old time put back
    out = v.restore("Save60", event_id=first, replace=True, apply=True)
    assert (s / "Save60.ess").read_bytes() == b"A" * 300
    left = [p for p in s.iterdir() if p.name.startswith(".vault-old-")]
    assert [p.read_bytes() for p in left] == [b"C" * 300], left
    assert out["result"]["kept_aside"] == [str(left[0])]
    kinds = [e.get("event") for e in v.events()]
    assert "restore-kept-aside" in kinds and kinds.index("restore-begin") < kinds.index("restored")


def test_a_byte_identical_current_pair_is_removed_after_replace(bed):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save61", ess=b"A" * 300, age=3600)
    v.sweep()
    first = versions(v, "Save61")[-1]["id"]
    (s / "Save61.ess").write_bytes(b"B" * 300)
    v.sweep()                                                 # B is kept now
    v.restore("Save61", event_id=first, replace=True, apply=True)
    assert (s / "Save61.ess").read_bytes() == b"A" * 300
    assert not [p for p in s.iterdir() if p.name.startswith(".vault-old-")]


def test_an_unreadable_or_z_suffixed_time_does_not_break_status(bed, monkeypatch):
    assert save_vault.parse_time("2026-01-01T00:00:00Z") == save_vault.parse_time("2026-01-01T00:00:00+00:00")
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save62", age=3600)
    v.sweep()
    real, good = v.events, versions(v, "Save62")[-1]
    bad = dict(good, id="bad", time="nope")
    monkeypatch.setattr(v, "events", lambda: list(real()) + [bad])
    assert [e["id"] for e in v.versions("Save62")] == ["bad", good["id"]]   # sorts first instead of raising
    assert v.choose("Save62", event_id=good["id"])["id"] == good["id"]


def test_the_tmp_check_opens_no_handle_on_the_tmp(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save63", age=3600)
    (s / "Save63.ess.tmp").write_bytes(b"x")
    real = os.stat

    def stat(path, *a, **k):
        assert not str(path).endswith(".tmp"), "a handle was opened on the game's .tmp"
        return real(path, *a, **k)
    pair = {"folder": str(s), "stem": "Save63"}
    bed["clock"].t = time.time()
    # The spy is live only around the vault's own calls: the test's unlink below is resolved by CI's isolation
    # audit hook (an os.stat on the .tmp that is not the vault's).
    with monkeypatch.context() as m:
        m.setattr(save_vault.os, "stat", stat)
        assert v._writing_now(pair) is True
    (s / "Save63.ess.tmp").unlink()
    with monkeypatch.context() as m:
        m.setattr(save_vault.os, "stat", stat)
        assert v._writing_now(pair) is False


def test_the_staging_link_name_does_not_carry_the_save_name(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    stem = "Save64_" + "416476656E7475726572" * 6
    write_pair(s, stem, age=3600)
    seen, real = [], os.link

    def link(src, dst, *a, **k):
        if Path(dst).parent.name == "staging-links":   # the store's own publishes are named by hash, not checked here
            seen.append(Path(dst).name)
        return real(src, dst, *a, **k)
    monkeypatch.setattr(save_vault.os, "link", link)
    v.sweep()
    assert seen and all(len(n) <= 40 and stem not in n for n in seen), seen


def test_a_link_that_fails_while_the_game_runs_waits_instead_of_reading_the_live_save(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save65", age=3600)

    def link(src, dst, *a, **k):
        raise OSError("no links here")
    monkeypatch.setattr(save_vault.os, "link", link)
    monkeypatch.setattr(save_vault.durable, "copy_verified",
                        lambda *a, **k: pytest.fail("read the live save while the game runs"))
    bed["state"]["busy"] = True
    out = v.sweep()
    assert out["captured"] == [] and out["deferred"] == 1


def test_a_one_off_sweep_writes_no_heartbeat(bed):
    write_pair(bed["saves"], "Save66", age=3600)
    bed["vault"].sweep(beat=False)
    assert not (bed["root"] / "status" / "heartbeat.json").exists()


def test_a_long_pass_refreshes_the_heartbeat_as_it_goes(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    for i in range(3):
        write_pair(s, "Save67_{}".format(i), age=3600)
    real, beats = v.capture, []

    def slow(*a, **k):
        c.tick(save_vault.BEAT_S + 1)
        return real(*a, **k)
    monkeypatch.setattr(v, "capture", slow)
    real_beat = v.heartbeat
    monkeypatch.setattr(v, "heartbeat", lambda *a, **k: (beats.append(a), real_beat(*a, **k)))
    v.sweep()
    assert len(beats) >= 3                                     # during the pass, not only at its end


def test_first_sweep_progress_does_not_report_completion_early(bed, monkeypatch):
    vault, clock = bed["vault"], bed["clock"]
    write_pair(bed["saves"], "FirstSweep", age=3600)
    capture = vault.capture
    heartbeat = vault.heartbeat
    beats = []

    def slow_capture(*args):
        clock.tick(save_vault.BEAT_S + 1)
        return capture(*args)

    def inspect_heartbeat(*args, **kwargs):
        heartbeat(*args, **kwargs)
        beats.append(save_vault.watcher_status(bed["root"], now=clock()))

    monkeypatch.setattr(vault, "capture", slow_capture)
    monkeypatch.setattr(vault, "heartbeat", inspect_heartbeat)
    monkeypatch.setattr(save_vault.time, "sleep", lambda _: None)
    save_vault.watch(lambda: vault, stop=iter([False, True]).__next__)
    assert len(beats) == 3
    assert all(not healthy and "WAITING FOR FIRST SWEEP" in line for healthy, line in beats[:2])
    assert beats[2][0]


def test_the_default_reserve_is_the_stores_own():
    from modding_harness import preservation
    assert save_vault.DEFAULT_RESERVE_GB * 1024 ** 3 == preservation.DEFAULT_RESERVE


def test_a_link_that_keeps_failing_while_the_game_runs_is_reported(bed, monkeypatch):
    """Confirmation review: a deferred link must not stay silent for a whole session."""
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    write_pair(s, "Save68", age=3600)

    def link(src, dst, *a, **k):
        raise OSError("no links here")
    monkeypatch.setattr(save_vault.os, "link", link)
    bed["state"]["busy"] = True
    out = None
    for _ in range(save_vault.FAIL_REPORT):
        out = v.sweep()
        c.tick(save_vault.POLL_S)
    assert out["failing"] == ["Save68"], out
    beat = json.loads((bed["root"] / "status" / "heartbeat.json").read_text())
    assert beat["ok"] is False and any("link failed" in n for n in beat["notes"])


def test_a_long_pass_keeps_an_earlier_failure_visible(bed, monkeypatch):
    s, v, c = bed["saves"], bed["vault"], bed["clock"]
    for i in range(2):
        write_pair(s, "Save69_{}".format(i), age=3600)
    v.state["fails"]["x|Broken"] = save_vault.FAIL_REPORT
    real, beats = v.capture, []

    def slow(*a, **k):
        c.tick(save_vault.BEAT_S + 1)
        return real(*a, **k)
    monkeypatch.setattr(v, "capture", slow)
    real_beat = v.heartbeat
    monkeypatch.setattr(v, "heartbeat", lambda *a, **k: (beats.append(a), real_beat(*a, **k)))
    v.sweep()
    assert beats and beats[0][0] is False and "Broken" in beats[0][2]


def test_a_null_or_numeric_event_time_does_not_break_status(bed, monkeypatch):
    s, v = bed["saves"], bed["vault"]
    write_pair(s, "Save70", age=3600)
    v.sweep()
    real, good = v.events, versions(v, "Save70")[-1]
    monkeypatch.setattr(v, "events", lambda: list(real()) + [dict(good, id="n", time=None), dict(good, id="i", time=5)])
    assert {e["id"] for e in v.versions("Save70")} == {"n", "i", good["id"]}


TASK_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def test_the_logon_task_also_retries_a_stopped_watcher_every_ten_minutes():
    """A watcher that never started at logon, or died later, is back within ten minutes. IgnoreNew makes each retry a
    no-op while one runs, so the retry never starts a second watcher."""
    import xml.etree.ElementTree as ET
    task = ET.fromstring(save_vault.task_xml("py", "s.py", "", "DOM\\me").split("?>", 1)[1])
    assert task.find("t:Triggers/t:LogonTrigger", TASK_NS) is not None
    timer = task.find("t:Triggers/t:TimeTrigger", TASK_NS)
    assert timer is not None and timer.findtext("t:StartBoundary", namespaces=TASK_NS)
    repeat = timer.find("t:Repetition", TASK_NS)
    assert repeat.findtext("t:Interval", namespaces=TASK_NS) == "PT10M"
    assert repeat.find("t:Duration", TASK_NS) is None, "a duration would end the retries"
    assert repeat.findtext("t:StopAtDurationEnd", namespaces=TASK_NS) != "true", "it would stop the running watcher"
    assert task.findtext("t:Settings/t:MultipleInstancesPolicy", namespaces=TASK_NS) == "IgnoreNew"


def test_a_watcher_that_dies_records_why_and_the_status_line_shows_it(bed):
    log = bed["root"] / "status" / "watch.log"

    def stop():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        save_vault.watch(lambda: bed["vault"], stop, log=log)
    text = log.read_text(encoding="utf-8")
    assert "started (pid {})".format(os.getpid()) in text and "stopped: RuntimeError: boom" in text
    assert "Traceback" in text
    alive, line = save_vault.watcher_status(bed["root"])
    assert alive is False and "NOT RUNNING" in line and "stopped: RuntimeError: boom" in line


def test_a_watcher_that_could_start_no_vault_records_why(tmp_path):
    log = tmp_path / "status" / "watch.log"

    def unreachable():
        raise OSError("Documents unreachable")

    with pytest.raises(SystemExit):
        save_vault.watch(unreachable, log=log)
    text = log.read_text(encoding="utf-8")
    assert "stopped: no vault could start" in text and "Documents unreachable" in text


def test_a_watcher_ended_from_outside_is_named_as_such(tmp_path):
    save_vault.record_watch(tmp_path / "status" / "watch.log", "started (pid 4242)")
    alive, line = save_vault.watcher_status(tmp_path)
    assert alive is False and "pid 4242" in line and "no stop record" in line


def test_a_second_watcher_leaves_no_record(bed):
    log = bed["root"] / "status" / "watch.log"
    with save_vault.exclusive(bed["root"] / "status" / "watch.lock", 0):
        assert save_vault.watch(lambda: bed["vault"], lambda: True, log=log) == 0
    assert not log.exists(), "a refused second watcher would hide why the first one stopped"


def test_the_watch_record_stays_small(tmp_path):
    log = tmp_path / "status" / "watch.log"
    for i in range(3000):
        save_vault.record_watch(log, "started (pid {}) ".format(i) + "x" * 60)
    assert log.stat().st_size <= save_vault.WATCH_LOG_MAX
    assert "started (pid 2999)" in log.read_text(encoding="utf-8")


def test_the_cli_watcher_writes_its_record_beside_the_heartbeat(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(save_vault, "watch", lambda *a, **k: seen.update(k) or 0)
    assert save_vault.main(["--vault", str(tmp_path / "v"), "watch"]) == 0
    assert seen["log"] == tmp_path / "v" / "status" / "watch.log"


def test_a_vault_that_did_not_start_is_named_in_the_start_record(bed):
    log = bed["root"] / "status" / "watch.log"

    def unreachable():
        raise OSError("paths file unreadable")

    def stop():
        raise RuntimeError("end")

    with pytest.raises(RuntimeError):
        save_vault.watch(lambda: bed["vault"], stop, unreachable, log=log)
    assert "not started: OSError: paths file unreadable" in log.read_text(encoding="utf-8")
    save_vault.record_watch(log, "started (pid 4242); not started: OSError: paths file unreadable")
    line = save_vault.watcher_status(bed["root"])[1]
    assert "paths file unreadable" in line and "ended by a shutdown" not in line


def test_a_watcher_starting_beside_a_brief_status_probe_still_runs(bed):
    """watcher_status takes watch.lock for a moment; a watcher starting then must wait, not exit."""
    import threading
    lock = save_vault.exclusive(bed["root"] / "status" / "watch.lock", 0)
    lock.__enter__()
    threading.Timer(0.5, lambda: lock.__exit__(None, None, None)).start()
    log = bed["root"] / "status" / "watch.log"
    assert save_vault.watch(lambda: bed["vault"], lambda: True, log=log) == 0
    assert "started (pid" in log.read_text(encoding="utf-8")


def test_a_retry_beside_a_running_watcher_exits_before_any_discovery(tmp_path, monkeypatch):
    """The ten-minute retry must cost nothing while a watcher runs: no folder search, no record."""
    root = tmp_path / "v"
    (root / "status").mkdir(parents=True)
    monkeypatch.setattr(save_vault, "discover", lambda *a, **k: pytest.fail("searched for save folders"))
    with save_vault.exclusive(root / "status" / "watch.lock", 0):
        assert save_vault.main(["--vault", str(root), "watch"]) == 0
    assert not (root / "status" / "watch.log").exists()


def test_a_stop_record_is_one_capped_line(bed):
    log = bed["root"] / "status" / "watch.log"

    def stop():
        raise RuntimeError("first line\nsecond line " + "x" * 5000)

    with pytest.raises(RuntimeError):
        save_vault.watch(lambda: bed["vault"], stop, log=log)
    header = [line for line in log.read_text(encoding="utf-8").splitlines() if " stopped: " in line]
    assert len(header) == 1 and "first line second line" in header[0] and len(header[0]) < 2200
    assert "first line second line" in save_vault.watcher_status(bed["root"])[1]


def test_without_pythonw_the_task_has_no_retry_that_would_open_a_console(tmp_path, monkeypatch):
    from types import SimpleNamespace
    exe = tmp_path / "python.exe"
    exe.write_text("")
    monkeypatch.setattr(save_vault, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(save_vault.sys, "executable", str(exe))
    monkeypatch.setattr(save_vault.getpass, "getuser", lambda: "fixture-user")
    # task_command is the only way install_task reaches schtasks: replaced, so no real task can ever be registered
    monkeypatch.setattr(save_vault, "task_command", lambda *a, **k: SimpleNamespace(stdout="", stderr="", returncode=0))
    monkeypatch.setattr(save_vault.subprocess, "run", lambda *a, **k: pytest.fail("ran a process"))
    monkeypatch.setattr(save_vault, "default_root", lambda: tmp_path)
    assert save_vault.install_task("") == 0
    xml = (tmp_path / "status" / "task.xml").read_text(encoding="utf-16")
    assert "<LogonTrigger>" in xml and "<TimeTrigger>" not in xml


@pytest.mark.skipif(os.name != "nt", reason="a Windows task")
def test_registering_the_task_again_keeps_the_options_it_had(tmp_path, monkeypatch):
    """`--folder` lives only in the task. The changelog tells users to run a bare install-task once."""
    import types
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("HARNESS_FIXTURE_ROOT", raising=False)
    monkeypatch.setenv("SAVE_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(save_vault.getpass, "getuser", lambda: "fixture-user")
    had = save_vault.task_xml("C:/Py/pythonw.exe", "C:/x/save_vault.py", '--project "C:/x" --folder "E:/Old & saves" ', "me")

    def task_command(*args, **_options):
        if "/FO" in args:                                                            # the list of all tasks
            return types.SimpleNamespace(stdout='"\\Another task","N/A","Ready"\n', stderr="", returncode=0)
        return types.SimpleNamespace(stdout=had if args[0] == "/Query" else "ok", stderr="",
                                     returncode=1 if args[0] == "/Query" and not had else 0)
    monkeypatch.setattr(save_vault, "task_command", task_command)
    assert save_vault.main(["install-task"]) == 0
    made = (tmp_path / "vault" / "status" / "task.xml").read_text(encoding="utf-16")
    assert '--folder "E:/Old &amp; saves"' in made
    assert save_vault.main(["--folder", "F:/New", "install-task"]) == 0
    made = (tmp_path / "vault" / "status" / "task.xml").read_text(encoding="utf-16")
    assert '--folder "F:/New"' in made and '--folder "E:/Old &amp; saves"' in made
    had, before = had.replace("Old", "???"), made                                    # letters the console cannot write
    with pytest.raises(SystemExit) as stopped:
        save_vault.main(["--folder", "G:/Asked for", "install-task"])
    assert (tmp_path / "vault" / "status" / "task.xml").read_text(encoding="utf-16") == before
    said = str(stopped.value)
    assert "???" in said and "G:/Asked for" in said                      # every folder that has to be named again
    had = ""                                                             # `uninstall-task` has run
    remove, command = re.findall(r"^  python tools/save_vault\.py (.+)$", said, re.M)
    assert save_vault.main(shlex.split(remove)) == 0
    assert save_vault.main(shlex.split(command.replace("FULL PATH", "H:/Typed in"))) in (0, None)
    made = (tmp_path / "vault" / "status" / "task.xml").read_text(encoding="utf-16")
    assert '--folder "H:/Typed in"' in made                              # the printed command runs as printed


@pytest.fixture
def registered_task(tmp_path, monkeypatch):
    """A faked Task Scheduler: `register(arguments)` is the task that is there; install(...) runs install-task."""
    import types
    monkeypatch.setenv("SAVE_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(save_vault.getpass, "getuser", lambda: "fixture-user")
    there, asked = [], []

    def task_command(*args, **_):
        asked.append(args[0])
        if "/FO" in args:                                                            # the list of all tasks
            return types.SimpleNamespace(stdout='"\\Another task","N/A","Ready"\n', stderr="", returncode=0)
        found = args[0] != "/Query" or bool(there)
        return types.SimpleNamespace(stdout=there[-1] if there and args[0] == "/Query" else "", stderr="",
                                     returncode=0 if found else 1)
    monkeypatch.setattr(save_vault, "task_command", task_command)

    def install(*options):
        for name in ("PYTEST_CURRENT_TEST", "HARNESS_FIXTURE_ROOT"):        # pytest sets its own again for the test body
            monkeypatch.delenv(name, raising=False)
        return save_vault.main([*options, "install-task"])
    return types.SimpleNamespace(
        asked=asked, install=install,
        register=lambda arguments: there.append(save_vault.task_xml("pythonw.exe", "save_vault.py", arguments, "me")))


@pytest.mark.skipif(os.name != "nt", reason="a Windows task")
def test_install_task_says_which_project_it_replaces(registered_task, tmp_path, capsys):
    """There is one task per Windows user, so a second game folder takes it over from the first."""
    old, new = tmp_path / "Old & game", tmp_path / "New game"
    registered_task.register('--project "{}" '.format(old))
    assert registered_task.install("--project", str(new)) == 0
    said = capsys.readouterr().out
    assert str(old) in said and "Saves in Documents are still watched" in said and "SKYRIM_SAVE_DIRS" in said
    assert "another vault" not in said
    assert "/Create" in registered_task.asked


@pytest.mark.skipif(os.name != "nt", reason="a Windows task")
def test_install_task_says_when_new_versions_go_to_another_vault(registered_task, tmp_path, capsys):
    registered_task.register('--project "{}" --vault "{}" '.format(tmp_path, tmp_path / "first vault"))
    assert registered_task.install("--project", str(tmp_path)) == 0
    said = capsys.readouterr().out
    assert "another vault" in said and str(tmp_path / "first vault") in said and str(tmp_path / "vault") in said
    assert "replaces the task" not in said


@pytest.mark.skipif(os.name != "nt", reason="a Windows task")
def test_registering_the_same_task_again_names_no_other_project(registered_task, tmp_path, capsys):
    project = tmp_path / "Game"
    assert registered_task.install("--project", str(project)) == 0                     # the first one ever
    for written in (str(project), str(project).upper().replace("\\", "/"),
                    str(project).replace("Game", "G?me")):                              # a letter schtasks cannot write
        registered_task.register('--project "{}" --vault "{}" '.format(written, tmp_path / "vault"))
        assert registered_task.install("--project", str(project)) == 0
    said = capsys.readouterr().out
    assert "replaces" not in said and "another vault" not in said


def test_a_task_scheduler_that_does_not_answer_is_reported_and_changes_nothing(tmp_path, monkeypatch):
    """Without a limit, install-task hung. Without the folders it asks for first, it would drop them from the task."""
    asked = []

    def hangs(argv, **options):
        asked.append((argv[1], options.get("stdin")))
        raise save_vault.subprocess.TimeoutExpired(argv, options["timeout"])
    for name in ("PYTEST_CURRENT_TEST", "HARNESS_FIXTURE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SAVE_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(save_vault.subprocess, "run", hangs)
    for command, first in (("install-task", "/Query"), ("uninstall-task", "/Delete")):
        if command == "install-task" and os.name != "nt":
            continue
        with pytest.raises(SystemExit) as stopped:
            save_vault.main([command])
        assert "did not answer" in str(stopped.value)
        assert asked.pop() == (first, save_vault.subprocess.DEVNULL) and not asked


@pytest.mark.parametrize("torn", [b'{"torn":', b'{"v": 1, "event": "note", "id": "whole", "time": "2026-01-01T00:00:00"}'], ids=["half", "whole"])
def test_a_save_after_a_cut_off_line_is_in_the_history(bed, torn):
    """The PC went down in the middle of a line. The next version was written onto its end, so nothing could read it, and
    because the file itself was kept it was never recorded again."""
    saves, vault = bed["saves"], bed["vault"]
    vault.record({"event": "note"})
    journal = next((vault.root / "events").glob("*.jsonl"))
    with journal.open("ab") as stream:
        stream.write(torn)
    before = journal.read_bytes()
    write_pair(saves, "Save1", age=3600)
    assert len(vault.sweep()["captured"]) == 1
    assert len(versions(vault, "Save1")) == 1
    assert journal.read_bytes().startswith(before + b"\n")
    assert any(e.get("id") == "whole" for e in vault.events()) == torn.endswith(b"}")


def test_a_starting_watcher_ends_a_cut_off_line(bed):
    """Otherwise the mirror waits for the rest of it until the next save."""
    vault = bed["vault"]
    vault.clean_staging()                                               # no journal yet
    vault.record({"event": "note"})
    journal = next((vault.root / "events").glob("*.jsonl"))
    whole = journal.read_bytes()
    vault.clean_staging()
    assert journal.read_bytes() == whole
    journal.write_bytes(whole + b'{"torn":')
    vault.clean_staging()
    assert journal.read_bytes() == whole + b'{"torn":\n'


@pytest.mark.parametrize("typed, folders", [
    ('--folder E:/More --project "C:/My game"', ["E:/More"]), ('--project "C:/My game" --folder="E:/More saves"', ["E:/More saves"]),
    ('--folder "E:/More saves" --folder F:/x --project="C:/My game"', ["E:/More saves", "F:/x"])])
def test_options_typed_into_the_task_by_hand_are_kept(monkeypatch, typed, folders):
    monkeypatch.setattr(save_vault, "_registered_task", lambda: '-I "C:/x y/save_vault.py" ' + typed + " watch")
    assert save_vault.task_arguments() == {"project": "C:/My game", "vault": "", "folders": folders}


@pytest.mark.skipif(os.name != "nt", reason="a Windows task")
def test_the_new_task_starts_with_exactly_the_options_it_was_given(registered_task, tmp_path):
    """A backslash before a closing quote belongs to the value for Windows: `"E:\\" watch` became one word, and the
    watcher never started."""
    import ctypes
    from ctypes import wintypes
    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes, split.restype = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)], ctypes.POINTER(wintypes.LPWSTR)
    registered_task.register("--folder E:\\More\\ ")
    assert registered_task.install("--project", str(tmp_path) + "\\", "--folder", "F:\\", "--folder", "\\\\server\\saves two\\") == 0
    made = (tmp_path / "vault" / "status" / "task.xml").read_text(encoding="utf-16")
    line = save_vault.ElementTree.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", made)).find(".//{*}Arguments").text
    count = ctypes.c_int()
    got = split("x " + line, ctypes.byref(count))
    words = [got[i] for i in range(1, count.value)]
    assert words[0] == "-I" and words[1].endswith("save_vault.py") and words[-1] == "watch"
    named = [os.path.normpath(value) for option, value in zip(words[2:-1:2], words[3:-1:2]) if option == "--folder"]
    assert sorted(named) == sorted(map(os.path.normpath, ["E:\\More", "F:\\", "\\\\server\\saves two\\"]))
    assert os.path.normpath(words[words.index("--project") + 1]) == str(tmp_path)


@pytest.mark.parametrize("typed", ["--fold E:/More", "--folder", "E:/More", '--folder "E:\\More\\"', "--config", '--folder ""', '--folder "E:/More'])
def test_a_task_with_an_option_that_is_not_understood_is_not_replaced(monkeypatch, typed):
    monkeypatch.setattr(save_vault, "_registered_task", lambda: '-I "C:/x y/save_vault.py" ' + typed + " watch")
    with pytest.raises(SystemExit, match="Nothing was changed"):
        save_vault.task_arguments()


@pytest.mark.skipif(os.name != "nt", reason="a Windows task")
@pytest.mark.parametrize("answer", ["the service fails", "listed but not shown", "no list", "a damaged list", "cut short", "another program", "one with a longer name", "no arguments", "not started"])
def test_a_registered_task_that_cannot_be_read_is_not_replaced(tmp_path, monkeypatch, answer):
    """Only the task knows the folders added with --folder. Taken for "no task", they were dropped without a word."""
    import types
    made, sent = save_vault.task_xml("pythonw.exe", "save_vault.py", '--folder "E:/More saves" ', "me"), []
    named, other = '"\\{}","N/A","Ready"\n'.format(save_vault.TASK), '"\\Another task","N/A","Ready"\n'
    one, every = {"the service fails": ((1, ""), (1, "")), "listed but not shown": ((1, ""), (0, other + named)), "no list": ((1, ""), (0, "")),
                  "a damaged list": ((1, ""), (0, other + '"\\Skyrim')),
                  "cut short": ((0, made[:made.index("E:/More")]), (0, named)),
                  "another program": ((0, made.replace("save_vault.py", "other.py")), (0, named)), "one with a longer name": ((0, made.replace("save_vault.py", "other_save_vault.py")), (0, named)),
                  "no arguments": ((0, re.sub("<Arguments>.*</Arguments>", "<Arguments/>", made)), (0, named)), "not started": (None, None)}[answer]

    def task_command(*args, **_options):
        sent.append(args[0])
        if one is None:
            raise OSError("no such program")
        code, text = every if "/FO" in args else one
        return types.SimpleNamespace(stdout=text, stderr="", returncode=code)
    for name in ("PYTEST_CURRENT_TEST", "HARNESS_FIXTURE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SAVE_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(save_vault, "task_command", task_command)
    with pytest.raises(SystemExit) as stopped:
        save_vault.main(["--project", str(tmp_path), "install-task"])
    assert set(sent) == {"/Query"} and "Nothing was changed" in str(stopped.value) and "uninstall-task" in str(stopped.value)


def test_the_process_list_is_read_without_input(monkeypatch):
    """The watcher has no console: a child that inherits its input can wait for ever or fail to start."""
    from types import SimpleNamespace
    seen = {}
    monkeypatch.setattr(save_vault.subprocess, "run", lambda *a, **k: seen.update(k) or SimpleNamespace(stdout="x"))
    save_vault.busy()
    assert seen["stdin"] == save_vault.subprocess.DEVNULL and seen["timeout"]
