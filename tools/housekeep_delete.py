"""Delete the very file that was looked at, not whatever has its name by then.

os.unlink(path) looks the name up again. A build that starts at that moment has put a new file there, and the new one is what
goes. On Windows the file is therefore opened first, so that nobody can write to it, replace it or rename it; what was opened is
compared with what was planned; and that opened file is marked for deletion. A file somebody else has open for writing cannot be
opened this way and stays. So does one with data attached to it (a "named stream" of NTFS): no comparison of contents
shows that.

Other systems have no such lock. There the file is compared once more right before it goes, which leaves a moment in between.
"""
from __future__ import annotations

import hashlib
import os
import stat
from contextlib import contextmanager

NOT_PLANNED = "not what was planned"
BLOCK = 1 << 20
EPOCH = 116444736000000000                                  # 1970 in Windows' 100 ns since 1601
READ_ONLY, REPARSE_POINT = 0x1, 0x400


def _refuse(why, path):
    raise OSError("{}: {}".format(why, path))


def _compare(path, info, size, written, attributes, names):
    if (info[0], info[1]) != (size, written):
        _refuse(NOT_PLANNED, path)
    if attributes & READ_ONLY and names != 1:
        # The attribute belongs to every name of the file, and housekeep's own links are read-only on purpose.
        _refuse("read-only and with a second name", path)


if os.name == "nt":
    import ctypes as C
    import msvcrt
    from ctypes import wintypes as W

    _kernel = C.WinDLL("kernel32", use_last_error=True)

    class _Info(C.Structure):
        _fields_ = [("attributes", W.DWORD), ("created", W.FILETIME), ("read", W.FILETIME), ("written", W.FILETIME),
                    ("volume", W.DWORD), ("size_high", W.DWORD), ("size_low", W.DWORD), ("names", W.DWORD),
                    ("index_high", W.DWORD), ("index_low", W.DWORD)]

    for name, result, arguments in (
            ("CreateFileW", W.HANDLE, [W.LPCWSTR, W.DWORD, W.DWORD, W.LPVOID, W.DWORD, W.DWORD, W.HANDLE]),
            ("GetFileInformationByHandle", W.BOOL, [W.HANDLE, C.POINTER(_Info)]),
            ("GetFinalPathNameByHandleW", W.DWORD, [W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD]),
            ("GetFileInformationByHandleEx", W.BOOL, [W.HANDLE, C.c_int, W.LPVOID, W.DWORD]),
            ("ReadFile", W.BOOL, [W.HANDLE, W.LPVOID, W.DWORD, C.POINTER(W.DWORD), W.LPVOID]),
            ("SetFileInformationByHandle", W.BOOL, [W.HANDLE, C.c_int, W.LPVOID, W.DWORD]),
            ("GetCurrentProcess", W.HANDLE, []),
            ("DuplicateHandle", W.BOOL, [W.HANDLE, W.HANDLE, W.HANDLE, C.POINTER(W.HANDLE), W.DWORD, W.BOOL, W.DWORD]),
            ("CloseHandle", W.BOOL, [W.HANDLE])):
        function = getattr(_kernel, name)
        function.restype, function.argtypes = result, arguments

    _DELETE, _READ_ATTRIBUTES, _SHARE_READ, _OPEN_EXISTING = 0x10000, 0x80, 0x1, 3
    _GENERIC_READ, _SHARE_ALL = 0x80000000, 0x7
    _OPEN_LINK_ITSELF, _OPEN_FOLDERS = 0x00200000, 0x02000000
    _STREAMS, _MORE_DATA, _NO_STREAMS = 7, (122, 234), (38, 87)         # 38: a folder without any; 87: a drive that knows none
    _DISPOSITION, _DISPOSITION_EX = 4, 21
    _GO_NOW = 0x1 | 0x2 | 0x10                              # delete, free the name at once, also when read-only

    def _error(path):
        return C.WinError(C.get_last_error(), str(path))

    def _long(path):
        path = os.path.abspath(path)
        if path.startswith("\\\\?\\"):
            return path
        return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path

    @contextmanager
    def _opened(path, access, share, how):
        handle = _kernel.CreateFileW(_long(path), access, share, None, _OPEN_EXISTING, how, None)
        if handle in (None, W.HANDLE(-1).value):
            raise _error(path)
        try:
            yield handle
        finally:
            _kernel.CloseHandle(handle)

    def _where(handle, path):
        size = _kernel.GetFinalPathNameByHandleW(handle, None, 0, 0)
        text = C.create_unicode_buffer(size + 1)
        if not size or not _kernel.GetFinalPathNameByHandleW(handle, text, size + 1, 0):
            raise _error(path)
        return os.path.normcase(text.value)

    def _attached(handle, path) -> bool:
        """Something hangs on it besides its own content."""
        room = 1 << 16
        while True:
            data = C.create_string_buffer(room)
            if _kernel.GetFileInformationByHandleEx(handle, _STREAMS, data, room):
                break
            code = C.get_last_error()
            if code in _NO_STREAMS:
                return False
            if code not in _MORE_DATA or room > 1 << 24:
                raise _error(path)                          # not known: whoever asks keeps the file
            room *= 4
        at = 0
        while True:                                         # {next, length of the name, size, room taken, name}
            following, length = int.from_bytes(data.raw[at:at + 4], "little"), int.from_bytes(data.raw[at + 4:at + 8], "little")
            if data.raw[at + 24:at + 24 + length].decode("utf-16-le", "replace") != "::$DATA":
                return True
            if not following:
                return False
            at += following

    def attached(path) -> bool:
        """The file or folder PATH has a named stream. Raises OSError when nobody can tell."""
        with _opened(path, _READ_ATTRIBUTES, _SHARE_ALL, _OPEN_LINK_ITSELF | _OPEN_FOLDERS) as handle:
            return _attached(handle, path)

    @contextmanager
    def unchanged(path):
        """PATH open for reading, and nobody can write to it, replace it or delete it meanwhile."""
        with _opened(path, _GENERIC_READ, _SHARE_READ, 0) as handle:
            own = W.HANDLE()
            me = _kernel.GetCurrentProcess()
            if not _kernel.DuplicateHandle(me, handle, me, C.byref(own), 0, False, 2):      # Python closes the one it is given
                raise _error(path)
            with os.fdopen(msvcrt.open_osfhandle(own.value, os.O_RDONLY | os.O_BINARY), "rb") as stream:
                yield stream

    def _digest(handle, path) -> str:
        found, block, got = hashlib.sha256(), C.create_string_buffer(BLOCK), W.DWORD()
        while True:
            if not _kernel.ReadFile(handle, block, BLOCK, C.byref(got), None):
                raise _error(path)
            if not got.value:
                return found.hexdigest()
            found.update(block.raw[:got.value])

    def delete(path, size, written, still=lambda: "", digest=None) -> None:
        """Delete PATH if it is a plain file of SIZE bytes, WRITTEN then (ns), with the content of DIGEST (SHA-256) when that is given,
        nothing attached to it and reached through no link. STILL() is asked last, while nobody else can change the file: a reason
        keeps it. Raises OSError, and the file stays."""
        with _opened(path, _DELETE | _READ_ATTRIBUTES | (_GENERIC_READ if digest else 0), _SHARE_READ, _OPEN_LINK_ITSELF) as handle:
            info = _Info()
            if not _kernel.GetFileInformationByHandle(handle, C.byref(info)):
                raise _error(path)
            if info.attributes & REPARSE_POINT or _where(handle, path) != os.path.normcase(_long(path)):
                _refuse("reached through a link", path)
            ticks = (info.written.dwHighDateTime << 32 | info.written.dwLowDateTime) - EPOCH
            _compare(path, (info.size_high << 32 | info.size_low, ticks * 100), size, written, info.attributes, info.names)
            if _attached(handle, path):
                _refuse("something is attached to it", path)
            if digest and _digest(handle, path) != digest:
                _refuse(NOT_PLANNED, path)
            why = still()
            if why:
                _refuse(why, path)
            flags, yes = W.DWORD(_GO_NOW), W.BOOL(True)
            if not _kernel.SetFileInformationByHandle(handle, _DISPOSITION_EX, C.byref(flags), C.sizeof(flags)) and \
                    not _kernel.SetFileInformationByHandle(handle, _DISPOSITION, C.byref(yes), C.sizeof(yes)):
                raise _error(path)                          # a drive that knows neither, or a program that maps the file
else:
    @contextmanager
    def unchanged(path):
        with open(path, "rb") as stream:
            yield stream

    def attached(path) -> bool:
        return False                                        # extended attributes hold settings of the system, not work

    def delete(path, size, written, still=lambda: "", digest=None) -> None:
        """As on Windows, without the lock."""
        if os.path.realpath(os.path.dirname(path)) != os.path.normpath(os.path.dirname(os.path.abspath(path))) or os.path.islink(path):
            _refuse("reached through a link", path)
        if digest:
            found = hashlib.sha256()
            with open(path, "rb") as stream:
                for block in iter(lambda: stream.read(BLOCK), b""):
                    found.update(block)
            if found.hexdigest() != digest:
                _refuse(NOT_PLANNED, path)
        why, info = still(), os.lstat(path)
        if why:
            _refuse(why, path)
        if not stat.S_ISREG(info.st_mode):
            _refuse(NOT_PLANNED, path)
        _compare(path, (info.st_size, info.st_mtime_ns), size, written, 0 if info.st_mode & stat.S_IWRITE else READ_ONLY, info.st_nlink)
        os.unlink(path)
