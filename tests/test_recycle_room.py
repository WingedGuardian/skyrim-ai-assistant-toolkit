"""A recycle never makes Windows evict the user's older Recycle Bin items (user ruling 2026-12-21).

When a drive's Recycle Bin would pass its maximum size, Windows permanently deletes the Bin's OLDEST items to make
room, without asking. Items the user deleted by hand and meant to keep there for a while would be pushed out by
whatever housekeep, mod-install or kb-guard recycled. So housekeep.recycle checks the room first: a batch that would
pass the cap stays where it is, and the user gets the numbers. Anything it cannot read also leaves the batch in place.
"""
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import housekeep as hk  # noqa: E402
import housekeep_backups as hb  # noqa: E402

GIB = 1024 ** 3
C = ("{c-guid}", "C:\\")
D = ("{d-guid}", "D:\\")


def check(paths, *, volumes, caps, used, sizes, policy=None):
    return hk.bin_room_refusals(
        paths,
        volume_of=lambda p: volumes[p],
        policy_of=lambda root: policy,
        cap_of=lambda guid: caps[guid] if not isinstance(caps[guid], Exception) else (_ for _ in ()).throw(caps[guid]),
        used_of=lambda root: used[root] if not isinstance(used[root], Exception) else (_ for _ in ()).throw(used[root]),
        size_of=lambda p: sizes[p] if not isinstance(sizes[p], Exception) else (_ for _ in ()).throw(sizes[p]))


def test_a_batch_that_fits_under_the_cap_is_recycled():
    refused = check(["a", "b"], volumes={"a": C, "b": C}, caps={"{c-guid}": 100 * GIB},
                    used={"C:\\": 60 * GIB}, sizes={"a": 20 * GIB, "b": 10 * GIB})
    assert refused == {}


def test_a_batch_that_reaches_the_cap_exactly_still_fits():
    refused = check(["a"], volumes={"a": C}, caps={"{c-guid}": 100 * GIB}, used={"C:\\": 60 * GIB},
                    sizes={"a": 40 * GIB})
    assert refused == {}


def test_a_batch_that_would_pass_the_cap_stays_in_place_with_the_numbers():
    refused = check(["a", "b"], volumes={"a": C, "b": C}, caps={"{c-guid}": 100 * GIB},
                    used={"C:\\": 60 * GIB}, sizes={"a": 30 * GIB, "b": 11 * GIB})
    assert set(refused) == {"a", "b"}            # the whole batch on that drive, not the part that fits
    why = refused["a"]
    assert why.startswith("left in place")
    assert "oldest" in why and "60.0 GiB" in why and "100.0 GiB" in why and "41.0 GiB" in why


def test_only_the_drive_whose_bin_would_overflow_is_held():
    refused = check(["c1", "d1"], volumes={"c1": C, "d1": D}, caps={"{c-guid}": 100 * GIB, "{d-guid}": 50 * GIB},
                    used={"C:\\": 99 * GIB, "D:\\": 0}, sizes={"c1": 2 * GIB, "d1": 2 * GIB})
    assert set(refused) == {"c1"}


@pytest.mark.parametrize("broken", ["cap", "used", "size", "volume"])
def test_anything_unreadable_leaves_the_batch_in_place(broken, monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])
    error = OSError("access denied")
    caps = {"{c-guid}": error if broken == "cap" else 100 * GIB}
    used = {"C:\\": error if broken == "used" else 0}
    sizes = {"a": error if broken == "size" else GIB}

    def volume_of(p):
        if broken == "volume":
            raise error
        return C

    refused = hk.bin_room_refusals(
        ["a"], volume_of=volume_of, policy_of=lambda root: None,
        cap_of=lambda g: (_ for _ in ()).throw(caps[g]) if isinstance(caps[g], Exception) else caps[g],
        used_of=lambda r: (_ for _ in ()).throw(used[r]) if isinstance(used[r], Exception) else used[r],
        size_of=lambda p: (_ for _ in ()).throw(sizes[p]) if isinstance(sizes[p], Exception) else sizes[p])
    assert set(refused) == {"a"}
    assert refused["a"].startswith("left in place") and "access denied" in refused["a"]


def test_the_cap_is_read_in_megabytes_from_the_volumes_bin_settings():
    reads = []

    def read(key, name):
        reads.append((key, name))
        return 97434

    assert hk.bin_cap_bytes("{c0817606-0000}", read=read) == 97434 * 1024 * 1024
    assert reads == [(r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{c0817606-0000}",
                      "MaxCapacity")]


def test_a_missing_cap_is_an_error_never_an_unlimited_bin():
    with pytest.raises(OSError, match="maximum size"):
        hk.bin_cap_bytes("{x}", read=lambda key, name: None)


def test_the_bin_in_use_is_the_users_own_bin_folder_on_that_drive(tmp_path):
    bin_dir = tmp_path / "$Recycle.Bin" / "S-1-5-21-test"
    (bin_dir / "$Rabc" / "sub").mkdir(parents=True)
    (bin_dir / "$Rabc" / "sub" / "f.bin").write_bytes(b"x" * 300)
    (bin_dir / "$Iabc").write_bytes(b"y" * 20)
    (tmp_path / "$Recycle.Bin" / "S-1-5-21-other").mkdir()
    (tmp_path / "$Recycle.Bin" / "S-1-5-21-other" / "big").write_bytes(b"z" * 5000)
    assert hk.bin_used_bytes(str(tmp_path), sid="S-1-5-21-test") == 2 * hk.CLUSTER     # each file in whole clusters


def test_a_drive_with_no_bin_folder_yet_has_an_empty_bin(tmp_path):
    assert hk.bin_used_bytes(str(tmp_path), sid="S-1-5-21-test") == 0


def test_the_batch_size_counts_a_folder_tree_and_a_single_file(tmp_path):
    (tmp_path / "d" / "e").mkdir(parents=True)
    (tmp_path / "d" / "e" / "f").write_bytes(b"x" * 100)
    (tmp_path / "d" / "g").write_bytes(b"x" * 50)
    (tmp_path / "one").write_bytes(b"x" * 7)
    (tmp_path / "empty").write_bytes(b"")
    assert hk.tree_bytes(str(tmp_path / "d")) == 2 * hk.CLUSTER
    assert hk.tree_bytes(str(tmp_path / "one")) == hk.CLUSTER
    assert hk.tree_bytes(str(tmp_path / "empty")) == 0


def test_housekeep_recycle_never_hands_a_held_item_to_windows(monkeypatch):
    handed = []
    import modding_harness.windows_recycle as wr
    monkeypatch.setattr(hk, "under_test_harness", lambda: False)
    monkeypatch.setattr(hk, "has_recycle_bin", lambda: True)
    monkeypatch.setattr(hk, "bin_refusal", lambda p: "")
    monkeypatch.setattr(hk, "bin_room_refusals",
                        lambda paths: {p: "left in place: the Recycle Bin is full" for p in paths if p == "held"})
    monkeypatch.setattr(wr, "recycle", lambda paths, **kw: handed.extend(paths) or dict.fromkeys(paths))
    result = hk.recycle(["held", "fine"])
    assert handed == ["fine"]
    assert result == {"held": "left in place: the Recycle Bin is full", "fine": None}


def _policy(values):
    return lambda hive, key, name: values.get((hive, name))


def test_storage_sense_emptying_the_bin_is_named_in_the_session_note():
    note = hb.storage_sense_note(read=_policy({("user", "01"): 1, ("user", "08"): 1, ("user", "256"): 30}))
    assert "Storage Sense" in note and "30 days" in note


@pytest.mark.parametrize("values", [
    {("user", "01"): 0, ("user", "08"): 1, ("user", "256"): 30},     # Storage Sense off
    {("user", "01"): 1, ("user", "08"): 0, ("user", "256"): 30},     # Bin cleanup off
    {("user", "01"): 1, ("user", "08"): 1, ("user", "256"): 0},      # "never"
    {},                                                                # never configured
])
def test_storage_sense_that_never_empties_the_bin_says_nothing(values):
    assert hb.storage_sense_note(read=_policy(values)) == ""


def test_storage_sense_on_without_a_recorded_bin_setting_still_says_it_may_empty_the_bin():
    note = hb.storage_sense_note(read=_policy({("user", "01"): 1}))
    assert "Storage Sense is on" in note and "Recycle Bin" in note


def test_a_storage_sense_policy_threshold_wins_over_the_users_setting():
    note = hb.storage_sense_note(read=_policy({("user", "01"): 0, ("policy", "AllowStorageSenseGlobal"): 1,
                                               ("policy", "ConfigStorageSenseRecycleBinCleanupThreshold"): 14}))
    assert "14 days" in note


def test_the_session_note_carries_the_storage_sense_line(tmp_path, monkeypatch):
    monkeypatch.setattr(hk.certainty, "recycle_bin_note", lambda cfg: "")
    monkeypatch.setattr(hk.certainty, "storage_sense_note", lambda: "Storage Sense empties it after 30 days")
    state = tmp_path / "disk-note.txt"
    hk.add_bin_note({"root": tmp_path}, state)
    assert "Storage Sense empties it after 30 days" in state.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="the user's SID is read from the Windows process token")
def test_the_users_sid_is_read_from_the_process_token():
    assert hk._user_sid().startswith("S-1-5-")


def test_a_held_batch_is_recorded_for_the_daily_summary(monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])
    check(["a"], volumes={"a": C}, caps={"{c-guid}": 10 * GIB}, used={"C:\\": 10 * GIB}, sizes={"a": 1})
    assert hk.BIN_HELD == [("C:\\", "is full (10.0 of 10.0 GiB): empty it to let cleanup run")]


def test_one_unreadable_item_holds_only_itself(monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])
    refused = check(["gone", "ok"], volumes={"gone": C, "ok": C}, caps={"{c-guid}": 100 * GIB},
                    used={"C:\\": 0}, sizes={"gone": FileNotFoundError("no such file"), "ok": GIB})
    assert set(refused) == {"gone"}
    assert "could not read its size" in refused["gone"] and "no such file" in refused["gone"]
    assert hk.BIN_HELD == []


def test_a_batch_bigger_than_the_bins_maximum_says_so_instead_of_empty_the_bin(monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])
    refused = check(["a"], volumes={"a": C}, caps={"{c-guid}": 97 * GIB}, used={"C:\\": 0},
                    sizes={"a": 120 * GIB})
    assert "more than the Recycle Bin" in refused["a"] and "Raise its maximum" in refused["a"]
    assert "Empty the Recycle Bin" not in refused["a"]
    assert hk.BIN_HELD == [("C:\\", "is too small for this cleanup (120.0 GiB against its 97.0 GiB maximum): "
                                    "raise its maximum size (Recycle Bin > Properties)")]


def test_an_administrators_smaller_bin_limit_wins(monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])
    refused = check(["a"], volumes={"a": C}, caps={"{c-guid}": 100 * GIB}, used={"C:\\": 5 * GIB},
                    sizes={"a": 6 * GIB}, policy=10 * GIB)
    assert set(refused) == {"a"} and "10.0 GiB maximum" in refused["a"]


def test_the_policy_limit_is_a_percentage_of_the_drive():
    assert hk.policy_cap_bytes("C:\\", percent_of=lambda: 5, total_of=lambda r: 2000 * GIB) == 100 * GIB
    assert hk.policy_cap_bytes("C:\\", percent_of=lambda: None, total_of=lambda r: 1 / 0) is None
    with pytest.raises(OSError, match="percentage"):
        hk.policy_cap_bytes("C:\\", percent_of=lambda: 250, total_of=lambda r: GIB)


def test_a_group_policy_limit_stands_in_for_an_unwritten_per_drive_maximum(monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])
    refused = check(["a"], volumes={"a": C}, caps={"{c-guid}": OSError("no MaxCapacity")}, used={"C:\\": 0},
                    sizes={"a": GIB}, policy=10 * GIB)
    assert refused == {}
    refused = check(["a"], volumes={"a": C}, caps={"{c-guid}": OSError("no MaxCapacity")}, used={"C:\\": 0},
                    sizes={"a": 11 * GIB}, policy=10 * GIB)
    assert set(refused) == {"a"} and "10.0 GiB" in refused["a"]


def test_a_drive_that_cannot_be_identified_is_named_in_the_summary(monkeypatch):
    monkeypatch.setattr(hk, "BIN_HELD", [])

    def volume_of(p):
        raise OSError("no volume")

    hk.bin_room_refusals(["C:\\x\\a.log"], volume_of=volume_of, cap_of=None, policy_of=lambda r: None,
                         used_of=None, size_of=None)
    [(drive, why)] = hk.BIN_HELD          # the drive letter on Windows; the whole path where there is none
    assert drive.startswith("C:") and why == "could not be identified (no volume)"


def test_the_summary_names_each_held_drive_once_with_its_latest_numbers():
    held = [("C:\\", "is full (95.0 of 97.0 GiB): empty it to let cleanup run"),
            ("D:\\", "could not be checked (access denied)"),
            ("C:\\", "is full (96.0 of 97.0 GiB): empty it to let cleanup run")]
    assert hk.held_by_drive(held) == {"C:\\": "is full (96.0 of 97.0 GiB): empty it to let cleanup run",
                                      "D:\\": "could not be checked (access denied)"}
