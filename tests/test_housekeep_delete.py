"""Deleting exactly the file that was looked at: whatever else gets its name in the meantime stays."""
import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import housekeep_delete as hd  # noqa: E402

windows = pytest.mark.skipif(os.name != "nt", reason="Windows keeps others away from an opened file")


@pytest.fixture
def folder(tmp_path):
    return Path(os.path.realpath(tmp_path))


def made(path, text="object"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    info = os.lstat(path)
    return str(path), info.st_size, info.st_mtime_ns


def test_the_file_that_was_looked_at_goes(folder):
    hd.delete(*made(folder / "a.obj"))
    assert not (folder / "a.obj").exists()


@pytest.mark.parametrize("change", ["size", "time"])
def test_a_file_that_changed_since_the_look_stays(folder, change):
    path, size, written = made(folder / "a.obj")
    if change == "size":
        Path(path).write_text("something longer")
        os.utime(path, ns=(written, written))
    else:
        os.utime(path, ns=(written, written + 1_000_000))
    with pytest.raises(OSError, match="not what was planned"):
        hd.delete(path, size, written)
    assert Path(path).exists()


def test_a_file_with_other_content_stays_although_size_and_time_are_the_same(folder):
    path, size, written = made(folder / "a.h", "// good")
    digest = hashlib.sha256(b"// good").hexdigest()
    Path(path).write_text("// hot!")
    os.utime(path, ns=(written, written))
    with pytest.raises(OSError, match="not what was planned"):
        hd.delete(path, size, written, digest=digest)
    Path(path).write_text("// good")
    os.utime(path, ns=(written, written))
    hd.delete(path, size, written, digest=digest)
    assert not Path(path).exists()


@windows
def test_a_file_with_something_attached_to_it_stays(folder):
    path, size, written = made(folder / "a.h")
    with open(path + ":notes", "w") as out:
        out.write("the only copy")
    os.utime(path, ns=(written, written))
    with pytest.raises(OSError, match="attached"):
        hd.delete(path, size, written)
    assert open(path + ":notes").read() == "the only copy"
    assert hd.attached(path) and not hd.attached(folder)
    with open(str(folder) + ":notes", "w") as out:
        out.write("on a folder")
    assert hd.attached(folder)


def test_a_reason_that_comes_up_last_keeps_the_file(folder):
    with pytest.raises(OSError, match="pinned"):
        hd.delete(*made(folder / "a.obj"), still=lambda: "pinned")
    assert (folder / "a.obj").exists()


@windows
def test_nobody_can_put_another_file_there_between_the_last_check_and_the_deletion(folder):
    file, tried = made(folder / "a.obj"), []
    new = folder / "new.obj"
    new.write_text("just compiled, and longer")

    def replace():
        try:
            os.replace(new, file[0])
        except OSError as error:
            tried.append(error)
        return ""
    hd.delete(*file, still=replace)
    assert tried and new.read_text() == "just compiled, and longer"


@windows
def test_nobody_can_write_into_the_file_between_the_last_check_and_the_deletion(folder):
    file, tried = made(folder / "a.obj"), []

    def write():
        # As compilers and git open files: whoever else has it open may go on. Python's own open() refuses that by itself.
        kernel = hd.C.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype, kernel.CreateFileW.argtypes = hd._kernel.CreateFileW.restype, hd._kernel.CreateFileW.argtypes
        kernel.CloseHandle.argtypes = hd._kernel.CloseHandle.argtypes
        handle = kernel.CreateFileW(file[0], 0x40000000, 7, None, 3, 0, None)
        if handle == hd.W.HANDLE(-1).value:
            tried.append(hd.C.get_last_error())
        else:
            kernel.CloseHandle(handle)
        return ""
    hd.delete(*file, still=write)
    assert tried == [32]                                    # a sharing violation


@windows
def test_a_file_somebody_is_writing_stays(folder):
    file = made(folder / "a.obj")
    with open(file[0], "r+b"), pytest.raises(OSError):
        hd.delete(*file)
    assert Path(file[0]).exists()


def test_a_folder_that_became_a_link_leads_to_no_deletion(folder):
    path, size, written = made(folder / "build" / "a.obj")
    os.rename(folder / "build", folder / "elsewhere")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "build"), str(folder / "elsewhere")], check=True,
                       capture_output=True, creationflags=0x08000000)
    else:
        (folder / "build").symlink_to(folder / "elsewhere", target_is_directory=True)
    with pytest.raises(OSError, match="link"):
        hd.delete(path, size, written)
    assert (folder / "elsewhere" / "a.obj").exists()


def test_a_read_only_file_goes_when_it_has_one_name_and_stays_when_it_has_two(folder):
    one, two = made(folder / "one.obj"), made(folder / "two.obj")
    os.link(two[0], folder / "kept copy.obj")
    for file in (one, two):
        os.chmod(file[0], stat.S_IREAD)
    try:
        hd.delete(*one)
        with pytest.raises(OSError, match="second name"):
            hd.delete(*two)
        assert not Path(one[0]).exists() and Path(two[0]).exists()
        assert not os.stat(two[0]).st_mode & stat.S_IWRITE
    finally:
        os.chmod(two[0], stat.S_IREAD | stat.S_IWRITE)


@windows
def test_a_path_longer_than_windows_programs_usually_take(folder):
    deep = folder
    while len(str(deep)) < 270:
        deep = deep / ("d" * 40)
    long = "\\\\?\\" + str(deep / "a.obj")
    os.makedirs(os.path.dirname(long))
    with open(long, "w") as out:
        out.write("object")
    info = os.lstat(long)
    hd.delete(str(deep / "a.obj"), info.st_size, info.st_mtime_ns)
    assert not os.path.exists(long)
