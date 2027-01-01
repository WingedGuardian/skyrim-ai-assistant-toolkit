"""The libraries vcpkg installed for an old build go only when this PC holds every byte of them elsewhere, and they can come back."""
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import housekeep_libraries as hl  # noqa: E402

ARCH = "x64-windows"
PACKAGES = {"zlib": {"lib/z.lib": b"z" * 500, "include/zlib.h": b"// zlib", "BUILD_INFO": b"info", "CONTROL": b"control"},
            "fmt": {"lib/fmt.lib": b"f" * 300, "bin/fmt.dll": b"dll", "CONTROL": b"control"}}


@pytest.fixture
def place(tmp_path):
    return Path(os.path.realpath(tmp_path))


def package(name, abi, status="install ok installed"):
    return "Package: {}\nVersion: 1\nArchitecture: {}\nAbi: {}\nStatus: {}\n\n".format(name, ARCH, abi, status)


@pytest.fixture
def libraries(place):
    """(the installed folder, vcpkg's store, where records go)"""
    folder, store, records = place / "build" / "vcpkg_installed", place / "archives", place / "records"
    status = package("old", "0" * 64, "purge ok not-installed")
    for name, files in PACKAGES.items():
        abi = hashlib.sha256(name.encode()).hexdigest()
        (store / abi[:2]).mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(store / abi[:2] / (abi + ".zip"), "w", zipfile.ZIP_DEFLATED) as out:
            for rel, data in files.items():
                out.writestr(rel, data)
                if "/" in rel:
                    (folder / ARCH / rel).parent.mkdir(parents=True, exist_ok=True)
                    (folder / ARCH / rel).write_bytes(data)
        status += package(name, abi)
    (folder / "vcpkg/info").mkdir(parents=True)
    (folder / "vcpkg/updates").mkdir()
    (folder / "vcpkg/status").write_text(status)
    (folder / "vcpkg/info/zlib_1_x64-windows.list").write_text("x64-windows/lib/z.lib\n")
    (folder / "vcpkg/manifest-info.json").write_text("{}")
    return folder, store, records


def content(folder):
    return {p.relative_to(folder).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.rglob("*") if p.is_file()}


def test_libraries_that_are_all_in_the_store_go_and_come_back_byte_for_byte(libraries):
    folder, store, records = libraries
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    assert not folder.exists()
    done = hl.remove(record)
    assert done["bytes"] == sum(len(data) for data, _ in before.values()) and not done["left"]
    assert [p.name for p in folder.parent.iterdir()] == []
    hl.restore(record)
    assert content(folder) == before


def spoil_store(folder, store):
    archive = next(store.rglob("*.zip"))
    data = bytearray(archive.read_bytes())
    data[40] ^= 0xFF
    archive.write_bytes(data)


def spoil_link(folder, store):
    """The right bytes, but they live somewhere else."""
    here, there = folder / ARCH / "include", store / "include"
    os.rename(here, there)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(here), str(there)], check=True, capture_output=True, creationflags=0x08000000)
    else:
        here.symlink_to(there, target_is_directory=True)


def spoil_attached(folder, store):
    if os.name != "nt":
        pytest.skip("only Windows attaches data to files")
    with open(str(folder / ARCH / "include/zlib.h") + ":mine", "w") as out:
        out.write("the only copy")


def spoil_attached_to_a_folder(folder, store):
    if os.name != "nt":
        pytest.skip("only Windows attaches data to files")
    with open(str(folder) + ":mine", "w") as out:
        out.write("the only copy")


SPOILED = {
    "something attached to a file": spoil_attached,
    "something attached to the folder": spoil_attached_to_a_folder,
    "a header somebody patched": lambda f, s: (f / ARCH / "include/zlib.h").write_bytes(b"// ZLIB"),
    "a library of somebody's own": lambda f, s: (f / ARCH / "lib/mine.lib").write_bytes(b"mine"),
    "a note among vcpkg's lists": lambda f, s: (f / "vcpkg/notes.txt").write_text("mine"),
    "a note in a folder of vcpkg's": lambda f, s: (f / "vcpkg/info/notes.txt").write_text("mine"),
    "something beside the triplets": lambda f, s: (f / "readme.txt").write_text("mine"),
    "a file that is missing": lambda f, s: (f / ARCH / "lib/z.lib").unlink(),
    "a package the store lost": lambda f, s: next(s.rglob("*.zip")).unlink(),
    "a damaged package in the store": spoil_store,
    "a link": spoil_link,
    "a pin": lambda f, s: (f / ".housekeep-keep").write_text(""),
    "a package without a fingerprint": lambda f, s: (f / "vcpkg/status").write_text(
        (f / "vcpkg/status").read_text().replace("Abi: " + hashlib.sha256(b"fmt").hexdigest() + "\n", "")),
    "an unfinished installation": lambda f, s: (f / "vcpkg/status").write_text(
        (f / "vcpkg/status").read_text() + package("fmt", hashlib.sha256(b"fmt").hexdigest(), "install ok half-installed")),
    "no list of what is installed": lambda f, s: (f / "vcpkg/status").unlink(),
}


@pytest.mark.parametrize("what", SPOILED)
def test_one_thing_that_is_not_in_the_store_keeps_the_whole_folder(libraries, what):
    folder, store, _ = libraries
    SPOILED[what](folder, store)
    with pytest.raises(hl.Stays):
        hl.prove(folder, store)


def test_a_later_update_in_vcpkgs_list_counts(libraries):
    folder, store, _ = libraries
    (folder / "vcpkg/updates/0000000001").write_text(package("zlib", "1" * 64))
    with pytest.raises(hl.Stays, match="zlib"):
        hl.prove(folder, store)


def test_a_file_changed_after_the_proof_stays(libraries):
    folder, store, records = libraries
    proof = hl.prove(folder, store)
    (folder / ARCH / "include/zlib.h").write_text("patched meanwhile")
    with pytest.raises(hl.Stays):
        hl.set_aside(proof, records)
    assert (folder / ARCH / "include/zlib.h").read_text() == "patched meanwhile"


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to rename a folder that is in use")
def test_libraries_a_program_has_open_stay(libraries):
    folder, store, records = libraries
    before = content(folder)
    proof = hl.prove(folder, store)
    with open(folder / ARCH / "bin/fmt.dll", "rb"), pytest.raises(hl.Stays):
        hl.set_aside(proof, records)
    assert content(folder) == before and not list(records.glob("*"))


def test_a_stop_before_the_first_deletion_puts_the_folder_back(libraries):
    folder, store, records = libraries
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    done = hl.remove(record, stop=lambda: "a game is running")
    assert (done["files"], done["stopped"]) == (0, "a game is running")
    assert content(folder) == before and not list(records.glob("*"))


def test_a_file_changed_after_the_new_name_stays_although_it_looks_the_same(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside, = folder.parent.iterdir()
    header = aside / ARCH / "include/zlib.h"
    written = header.stat().st_mtime_ns
    header.write_bytes(b"// ZLIB")
    os.utime(header, ns=(written, written))
    done = hl.remove(record)
    assert header.read_bytes() == b"// ZLIB" and [path for path, _ in done["left"]] == [str(header)]


def cut_off(record):
    """A run that ended after two files. What is left of the folder, under its other name."""
    reasons = iter(["", "", "a game is running"])
    done = hl.remove(record, stop=lambda: next(reasons), every=1)
    assert done["files"] == 2
    return next(path for path in Path(hl._read(record)["folder"]).parent.iterdir() if hl.ASIDE in path.name)


AFTER_A_CRASH = {
    "a new installation": lambda aside, folder: (folder / ARCH).mkdir(parents=True),
    "a mark to keep it": lambda aside, folder: (aside / ".housekeep-keep").write_text(""),
    "a mark on the build": lambda aside, folder: (aside.parent / ".housekeep-keep").write_text(""),
    "a file of somebody's": lambda aside, folder: (aside / ARCH / "mine.txt").write_text("mine"),
    "an empty folder of somebody's": lambda aside, folder: (aside / "mine").mkdir(),
    "another folder with that name": lambda aside, folder: (os.rename(aside, aside.parent / "kept"),
                                                            __import__("shutil").copytree(aside.parent / "kept", aside)),
}


@pytest.mark.parametrize("what", AFTER_A_CRASH)
def test_a_later_run_does_not_go_on_when_somebody_was_there(libraries, what):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside = cut_off(record)
    AFTER_A_CRASH[what](aside, folder)
    before = content(aside)
    done = hl.remove(record)
    assert not done["files"] and done["stopped"] and content(aside) == before and record.exists()


def test_a_mark_set_while_the_store_is_read_keeps_what_is_left(libraries, monkeypatch):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    before = content(cut_off(record))
    read = hl._all_there
    monkeypatch.setattr(hl, "_all_there", lambda *args: (read(*args), (folder.parent / ".housekeep-keep").write_text("")))
    assert not hl.remove(record)["files"]
    (folder.parent / ".housekeep-keep").unlink()
    assert content(next(iter(folder.parent.iterdir()))) == before


@pytest.mark.parametrize("where", [".", ARCH, ARCH + "/lib", ".."])
def test_a_mark_set_right_after_a_file_went_saves_the_next_one_beside_it(libraries, monkeypatch, where):
    """With the intervals housekeep really has."""
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside, real, gone = next(iter(folder.parent.iterdir())), hl.housekeep_delete.delete, []

    def delete(path, *args, **kwargs):
        real(path, *args, **kwargs)
        gone.append(path)
        if path.endswith("fmt.lib"):
            (aside / where / ".housekeep-keep").write_text("")
    monkeypatch.setattr(hl.housekeep_delete, "delete", delete)
    hl.remove(record)
    assert gone[-1].endswith("fmt.lib") and (aside / ARCH / "lib/z.lib").exists()


def test_a_mark_set_during_the_deletion_ends_it(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside, asked = next(iter(folder.parent.iterdir())), []

    def stop():
        asked.append(1)
        if len(asked) == 3:
            (aside / ARCH / "lib/.housekeep-keep").write_text("")
        return ""
    done = hl.remove(record, stop=stop, every=1)
    assert (aside / ARCH / "lib/z.lib").exists() and (aside / ARCH / "lib/fmt.lib").exists() and done["left"]


def test_a_rule_about_the_folder_by_its_own_name_holds_under_the_other_one_too(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    before = content(cut_off(record))
    mine = str(folder / ARCH / "lib" / "z.lib")
    assert "protected" in hl.remove(record, protected=lambda path: "protected_globs" if path == mine else "")["stopped"]
    assert content(next(iter(folder.parent.iterdir()))) == before


def test_a_foreign_file_in_the_way_of_a_restore_stays(libraries, monkeypatch):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    real, mine = hl._put, []

    def put(part, name, data, written):
        if not mine:
            mine.append(part / name)
            mine[0].parent.mkdir(parents=True, exist_ok=True)
            mine[0].write_text("mine")
        return real(part, name, data, written)
    monkeypatch.setattr(hl, "_put", put)
    with pytest.raises(OSError):
        hl.restore(record)
    assert mine[0].read_text() == "mine" and not folder.exists()


def test_a_file_that_took_the_place_of_a_restored_one_stays_when_the_restore_fails(libraries, monkeypatch):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    real, mine = hl._put, []

    def put(part, name, data, written):
        if mine:
            raise OSError("no space left")
        path = real(part, name, data, written)
        mine.append(part / name)
        mine[0].unlink()
        mine[0].write_text("mine")
        return path
    monkeypatch.setattr(hl, "_put", put)
    with pytest.raises(OSError, match="no space"):
        hl.restore(record)
    assert mine[0].read_text() == "mine" and not folder.exists()


def test_a_later_run_does_not_go_on_outside_the_folders_it_was_given(libraries, place):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    before = content(cut_off(record))
    assert "no longer works" in hl.remove(record, roots=[str(place / "other")])["stopped"]
    assert content(next(p for p in folder.parent.iterdir())) == before
    assert hl.remove(record, roots=[str(place)])["files"] == len(before)


def test_a_rule_made_while_the_store_is_read_keeps_what_is_left(libraries, monkeypatch):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    before, read, rule = content(cut_off(record)), hl._all_there, []
    monkeypatch.setattr(hl, "_all_there", lambda *args: (read(*args), rule.append("a note links to it")))
    done = hl.remove(record, protected=lambda path: rule[0] if rule and path.endswith("fmt.dll") else "")
    assert "a note links to it" in done["stopped"] and content(next(iter(folder.parent.iterdir()))) == before


def test_a_rule_about_where_it_is_now_holds(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside = cut_off(record)
    before = content(aside)
    assert "protected" in hl.remove(record, protected=lambda path: "protected_globs" if path.startswith(str(aside)) else "")["stopped"]
    assert content(aside) == before


class PutOff(RuntimeError):
    """As the daily run says that a game began."""


@pytest.mark.parametrize("how", ["unreadable", "put off"])
def test_outside_the_folders_nothing_is_renamed_whatever_goes_wrong_first(libraries, place, monkeypatch, how):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside, before = next(iter(folder.parent.iterdir())), content(place)
    if how == "unreadable":
        monkeypatch.setattr(hl.os, "scandir", lambda path: (_ for _ in ()).throw(PermissionError("closed")))
    done = hl.remove(record, roots=[str(place / "other")], check=lambda: (_ for _ in ()).throw(PutOff("a game")))
    monkeypatch.undo()
    assert "no longer works" in done["stopped"] and aside.is_dir() and not folder.exists() and record.exists() and content(place) == before


def test_a_run_that_is_put_off_says_so_and_leaves_the_folder_as_it_was(libraries, place):
    folder, store, records = libraries
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    with pytest.raises(PutOff):
        hl.remove(record, roots=[str(place)], check=lambda: (_ for _ in ()).throw(PutOff("a game")))
    assert content(folder) == before and not record.exists()


def test_a_run_put_off_after_the_first_deletion_keeps_the_record(libraries, place):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    before = content(cut_off(record))
    with pytest.raises(PutOff):
        hl.remove(record, check=lambda: (_ for _ in ()).throw(PutOff("a game")))
    assert record.exists() and not folder.exists() and content(next(iter(folder.parent.iterdir()))) == before


def test_a_later_run_asks_the_rules_about_every_file_again(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    before = content(cut_off(record))
    done = hl.remove(record, protected=lambda path: "a note links to it" if path.endswith("fmt.dll") else "")
    assert "a note links to it" in done["stopped"] and len(before) and content(next(iter(folder.parent.iterdir()))) == before


@pytest.mark.parametrize("name", ["zlib.h", "z.lib", "status", "include", "vcpkg_installed"])
def test_one_protected_file_or_folder_keeps_all_of_it(libraries, name):
    folder, store, _ = libraries
    with pytest.raises(hl.Stays, match="tracked"):
        hl.prove(folder, store, protected=lambda path: "tracked" if os.path.basename(path) == name else "")


def test_the_rest_stays_when_the_store_lost_something_that_is_deleted_already(libraries):
    """What is left is still all in the store, but nobody could make the folder whole again."""
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    aside = cut_off(record)                                 # two of vcpkg's lists
    reasons = iter(["", "", "a game is running"])
    hl.remove(record, stop=lambda: next(reasons), every=1)
    gone = set(hl._read(record)["files"]) - set(content(aside))
    abi = hl._read(record)["files"][gone.pop()][3]
    left, zips = content(aside), hl._read(record)["zips"]
    with zipfile.ZipFile(zips[abi]) as old:
        kept = {name: old.read(name) for name in old.namelist() if "{}/{}".format(ARCH, name) in left}
    with zipfile.ZipFile(zips[abi], "w") as new:
        for name, data in kept.items():
            new.writestr(name, data)
    assert kept, "one library of this package is still there"
    done = hl.remove(record)
    assert not done["files"] and "store" in done["stopped"] and content(aside) == left


def test_a_damaged_last_library_is_found_before_the_first_deletion(libraries):
    folder, store, records = libraries
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    row = hl._read(record)["files"][max(hl._read(record)["files"])]
    path = hl._read(record)["zips"][row[3]]
    with zipfile.ZipFile(path) as old:
        kept = {name: old.read(name) for name in old.namelist()}
    with zipfile.ZipFile(path, "w") as new:
        for name, data in kept.items():
            new.writestr(name, b"other" if name == row[4] else data)
    assert not hl.remove(record)["files"] and content(folder) == before


def altered(record, change):
    told = hl._read(record)
    change(told)
    hl._write(record, told)


UNSOUND = {
    "a way out": lambda told: told["files"].update({"../../outside.txt": next(iter(told["files"].values()))}),
    "a drive": lambda told: told["files"].update({"C:/outside.txt": next(iter(told["files"].values()))}),
    "a list that is none": lambda told: told["lists"].update({"vcpkg/notes.txt": [1, 1, "bm8="]}),
    "a folder outside": lambda told: told["folders"].append("../outside"),
    "another folder to delete": lambda told: told.update(aside=str(Path(told["folder"]).parent)),
    "a missing part": lambda told: told.pop("zips"),
}


@pytest.mark.parametrize("what", UNSOUND)
def test_a_record_that_was_altered_deletes_and_writes_nothing(libraries, place, what):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    altered(record, UNSOUND[what])
    before = content(place)
    for act in (hl.remove, hl.restore):
        with pytest.raises(OSError, match="record"):
            act(record)
    assert content(place) == before and hl.unfinished(records) == []


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps others from writing to an open file")
def test_nobody_can_write_into_the_store_during_the_deletion(libraries):
    folder, store, records = libraries
    record, tried = hl.set_aside(hl.prove(folder, store), records), []

    def stop():
        for archive in store.rglob("*.zip"):
            try:
                with open(archive, "r+b"):
                    pass
            except OSError as error:
                tried.append(error)
        return ""
    hl.remove(record, stop=stop)
    assert len(tried) == len(PACKAGES)


def test_libraries_get_their_name_back_when_the_store_lost_one_meanwhile(libraries):
    folder, store, records = libraries
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    next(store.rglob("*.zip")).unlink()
    done = hl.remove(record)
    assert "store" in done["stopped"] and content(folder) == before


def test_a_later_run_deletes_nothing_the_store_no_longer_holds(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    reasons = iter(["", "", "a game is running"])
    hl.remove(record, stop=lambda: next(reasons), every=1)
    aside, = folder.parent.iterdir()
    left = content(aside / ARCH)
    for archive in store.rglob("*.zip"):
        with zipfile.ZipFile(archive, "w") as out:
            out.writestr("lib/other.lib", b"another package under the same name")
    done = hl.remove(record)
    assert content(aside / ARCH) == left and len(left) == 4 and done["stopped"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps an open file from being deleted")
def test_nobody_can_empty_the_store_during_the_deletion(libraries):
    folder, store, records = libraries
    record, tried = hl.set_aside(hl.prove(folder, store), records), []

    def stop():
        try:
            next(store.rglob("*.zip")).unlink()
        except OSError as error:
            tried.append(error)
        return ""
    done = hl.remove(record, stop=stop, every=1)
    assert tried and not done["left"] and len(list(store.rglob("*.zip"))) == len(PACKAGES)


def test_a_run_that_was_cut_off_halfway_is_finished_by_the_next(libraries):
    folder, store, records = libraries
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    reasons = iter(["", "", "a game is running"])
    done = hl.remove(record, stop=lambda: next(reasons), every=1)
    assert done["files"] and done["stopped"]
    assert hl.unfinished(records) == [record]
    hl.remove(record)
    assert not hl.unfinished(records) and not [p for p in folder.parent.iterdir()]
    hl.restore(record)
    assert content(folder) == before


LOOKED_UP = b'{"https://example.org/registry.git": {"HEAD": "5"}}'


@pytest.fixture
def with_lookup(libraries):
    """The libraries of a project whose ports come from a registry: vcpkg wrote down where that stood."""
    (libraries[0] / "vcpkg/vcpkg-lock.json").write_bytes(LOOKED_UP)
    os.utime(libraries[0] / "vcpkg/vcpkg-lock.json", (1_700_000_000,) * 2)
    return libraries


def test_what_vcpkg_looked_up_stays_so_that_the_next_build_needs_no_network(with_lookup):
    folder, store, records = with_lookup
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    assert not hl.remove(record)["left"]
    assert [p.name for p in folder.parent.iterdir()] == [folder.name]
    assert content(folder) == {"vcpkg/vcpkg-lock.json": before["vcpkg/vcpkg-lock.json"]} and not hl.unfinished(records)
    (folder / "vcpkg/info").mkdir()                         # as a build leaves it that could not reach its registry
    hl.restore(record)
    assert content(folder) == before and [p.name for p in folder.parent.iterdir()] == [folder.name]


def test_a_new_build_keeps_its_own_lookup(with_lookup, monkeypatch):
    folder, store, records = with_lookup
    record, real = hl.set_aside(hl.prove(folder, store), records), os.rmdir

    def rmdir(path):
        real(path)
        if hl.ASIDE in Path(path).name:                     # a build starts at the very moment the old folder is gone
            (folder / "vcpkg").mkdir(parents=True)
            (folder / "vcpkg/vcpkg-lock.json").write_bytes(b"new")
    monkeypatch.setattr(os, "rmdir", rmdir)
    hl.remove(record)
    assert content(folder).keys() == {"vcpkg/vcpkg-lock.json"} and (folder / "vcpkg/vcpkg-lock.json").read_bytes() == b"new"
    assert [p.name for p in folder.parent.iterdir()] == [folder.name]
    with pytest.raises(OSError, match="is there"):
        hl.restore(record)


@pytest.mark.parametrize("name", ["vcpkg/status", "mine.txt", "mine/"])
def test_restoring_over_the_lookup_replaces_nothing_else(with_lookup, name):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    (folder / name).mkdir() if name.endswith("/") else (folder / name).write_text("mine")
    with pytest.raises(OSError, match="is there"):
        hl.restore(record)
    assert (folder / name).exists() and (folder / "vcpkg/vcpkg-lock.json").read_bytes() == LOOKED_UP


def test_a_restore_that_fails_leaves_the_lookup_where_it_was(with_lookup):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    left = content(folder)
    spoil_store(folder, store)
    with pytest.raises(OSError):
        hl.restore(record)
    assert content(folder) == left and [p.name for p in folder.parent.iterdir()] == [folder.name]


def test_a_restore_that_fails_at_the_last_step_puts_the_lookup_back(with_lookup, monkeypatch):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    left, real = content(folder), os.rename

    def rename(source, goal):
        if ".restoring-" in str(source):
            raise PermissionError("a program looks at it")
        return real(source, goal)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(hl.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError):
        hl.restore(record)
    assert content(folder) == left and [p.name for p in folder.parent.iterdir()] == [folder.name]


@pytest.mark.parametrize("fixture", ["libraries", "with_lookup"])
def test_a_restore_waits_for_a_virus_scanner_that_looks_at_the_new_files(request, fixture, monkeypatch):
    folder, store, records = request.getfixturevalue(fixture)
    before = content(folder)
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    real, refused, slept = os.rename, [], []

    def rename(source, goal):
        if ".restoring-" in str(source) and len(refused) < 3:
            refused.append(source)
            raise PermissionError(5, "Access is denied")
        return real(source, goal)
    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(hl.time, "sleep", slept.append)
    hl.restore(record)
    assert content(folder) == before and len(refused) == len(slept) == 3 and [p.name for p in folder.parent.iterdir()] == [folder.name]


def link_to_folder(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        os.symlink(target, link)


@pytest.mark.parametrize("what", ["the folder is a link", "the build is reached through a link", "the file has a second name", "read-only"])
def test_a_lookup_with_something_of_its_own_is_not_replaced(with_lookup, place, what):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    elsewhere, file = place / "elsewhere", folder / "vcpkg/vcpkg-lock.json"
    if what == "the folder is a link":
        os.rename(folder, elsewhere)
        link_to_folder(folder, elsewhere)
    elif what == "the build is reached through a link":
        os.rename(folder.parent, elsewhere)
        link_to_folder(folder.parent, elsewhere)
    elif what == "the file has a second name":
        os.link(file, place / "second name")
    else:
        os.chmod(file, 0o444)
    try:
        with pytest.raises(OSError, match="is there"):
            hl.restore(record)
        assert [p.name for p in folder.parent.iterdir()] == [folder.name] and file.read_bytes() == LOOKED_UP
        assert what != "the folder is a link" or os.path.realpath(folder) == os.path.realpath(elsewhere)
        assert what != "the file has a second name" or os.path.samefile(file, place / "second name")
    finally:
        os.chmod(file, 0o666)


def while_unpacking(monkeypatch, happens):
    """HAPPENS once, after restore() looked at the place and before the folder is complete."""
    real, waiting = hl._put, [happens]

    def put(*args):
        if waiting:
            waiting.pop()()
        return real(*args)
    monkeypatch.setattr(hl, "_put", put)


@pytest.mark.parametrize("name", ["mine.txt", "mine/"])
def test_what_a_new_build_begins_during_a_restore_stays(with_lookup, monkeypatch, name):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    while_unpacking(monkeypatch, lambda: (folder / name).mkdir() if name.endswith("/") else (folder / name).write_text("mine"))
    with pytest.raises(OSError, match="is there"):
        hl.restore(record)
    assert (folder / name).exists() and (folder / "vcpkg/vcpkg-lock.json").read_bytes() == LOOKED_UP
    assert [p.name for p in folder.parent.iterdir()] == [folder.name]


def test_a_lookup_somebody_moved_away_during_a_restore_is_not_made_again(with_lookup, monkeypatch):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    moved = folder.with_name("moved")
    while_unpacking(monkeypatch, lambda: os.rename(folder, moved))
    with pytest.raises(OSError):
        hl.restore(record)
    assert [p.name for p in folder.parent.iterdir()] == ["moved"]


def test_a_new_folder_that_wins_the_race_stays_and_the_lookup_is_named(with_lookup, monkeypatch):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    real = os.rename

    def rename(source, goal):
        if ".restoring-" in str(source):
            folder.mkdir()
            (folder / "mine.txt").write_text("mine")
        return real(source, goal)
    monkeypatch.setattr(os, "rename", rename)
    with pytest.raises(OSError, match="before-restore"):
        hl.restore(record)
    aside = next(p for p in folder.parent.iterdir() if p != folder)
    assert content(folder).keys() == {"mine.txt"} and content(aside).keys() == {"vcpkg/vcpkg-lock.json"}


def test_at_another_place_a_restore_replaces_nothing_not_even_the_same_lookup(with_lookup, place):
    folder, store, records = with_lookup
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    other = place / "other project/vcpkg_installed"
    shutil.copytree(folder, other)
    with pytest.raises(OSError, match="is there"):
        hl.restore(record, other)
    assert content(other) == content(folder)


def test_no_folder_is_made_again_for_the_lookup(with_lookup, monkeypatch):
    folder, store, records = with_lookup
    record, real = hl.set_aside(hl.prove(folder, store), records), os.rmdir

    def rmdir(path):
        real(path)
        if hl.ASIDE in Path(path).name:
            real(folder.parent)                             # somebody deletes the build at that moment
    monkeypatch.setattr(os, "rmdir", rmdir)
    hl.remove(record)
    assert not folder.parent.exists()


def test_restoring_replaces_nothing(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    (folder / ARCH).mkdir(parents=True)
    (folder / ARCH / "new.txt").write_text("a new build")
    with pytest.raises(OSError, match="is there"):
        hl.restore(record)
    assert [p.name for p in folder.parent.iterdir()] == ["vcpkg_installed"]
    elsewhere = folder.parent.parent / "old libraries"
    hl.restore(record, elsewhere)
    assert (elsewhere / ARCH / "lib/z.lib").read_bytes() == b"z" * 500


def test_restoring_from_a_store_that_changed_makes_no_half_folder(libraries):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    hl.remove(record)
    spoil_store(folder, store)
    with pytest.raises(OSError):
        hl.restore(record)
    assert not [p for p in folder.parent.iterdir()]


def test_a_record_of_another_folder_cannot_be_used_to_delete(libraries, place):
    folder, store, records = libraries
    record = hl.set_aside(hl.prove(folder, store), records)
    os.rename(next(folder.parent.iterdir()), folder)
    mine = place / "build" / "vcpkg_installed" / ARCH / "lib/z.lib"
    hl.remove(record)
    assert mine.exists()                                    # the set-aside name is gone, so there is nothing to delete
