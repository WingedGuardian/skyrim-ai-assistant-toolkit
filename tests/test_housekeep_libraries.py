"""The libraries vcpkg installed for an old build go only when this PC holds every byte of them elsewhere, and they can come back."""
import hashlib
import os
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
