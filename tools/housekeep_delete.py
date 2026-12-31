"""Delete the very file that was looked at, not whatever has its name by then.

os.unlink(path) looks the name up again. A build that starts at that moment has put a new file there, and the new one is what
goes. On Windows the file is therefore opened first, so that nobody can write to it, replace it or rename it; what was opened is
compared with what was planned; and that opened file is marked for deletion. A file somebody else has open for writing cannot be
opened this way and stays.

Other systems have no such lock. There the file is compared once more right before it goes, which leaves a moment in between.
"""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager

NOT_PLANNED = "not what was planned"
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
            ("SetFileInformationByHandle", W.BOOL, [W.HANDLE, C.c_int, W.LPVOID, W.DWORD]),
            ("CloseHandle", W.BOOL, [W.HANDLE])):
        function = getattr(_kernel, name)
        function.restype, function.argtypes = result, arguments

    _DELETE, _READ_ATTRIBUTES, _SHARE_READ, _OPEN_EXISTING = 0x10000, 0x80, 0x1, 3
    _OPEN_LINK_ITSELF = 0x00200000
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
    def _opened(path):
        handle = _kernel.CreateFileW(_long(path), _DELETE | _READ_ATTRIBUTES, _SHARE_READ, None, _OPEN_EXISTING,
                                     _OPEN_LINK_ITSELF, None)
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

    def delete(path, size, written, still=lambda: "") -> None:
        """Delete PATH if it is a plain file of SIZE bytes, WRITTEN then (ns), reached through no link. STILL() is asked last, while
        nobody else can change the file: a reason keeps it. Raises OSError, and the file stays."""
        with _opened(path) as handle:
            info = _Info()
            if not _kernel.GetFileInformationByHandle(handle, C.byref(info)):
                raise _error(path)
            if info.attributes & REPARSE_POINT or _where(handle, path) != os.path.normcase(_long(path)):
                _refuse("reached through a link", path)
            ticks = (info.written.dwHighDateTime << 32 | info.written.dwLowDateTime) - EPOCH
            _compare(path, (info.size_high << 32 | info.size_low, ticks * 100), size, written, info.attributes, info.names)
            why = still()
            if why:
                _refuse(why, path)
            flags, yes = W.DWORD(_GO_NOW), W.BOOL(True)
            if not _kernel.SetFileInformationByHandle(handle, _DISPOSITION_EX, C.byref(flags), C.sizeof(flags)) and \
                    not _kernel.SetFileInformationByHandle(handle, _DISPOSITION, C.byref(yes), C.sizeof(yes)):
                raise _error(path)                          # a drive that knows neither, or a program that maps the file
else:
    def delete(path, size, written, still=lambda: "") -> None:
        """As on Windows, without the lock."""
        if os.path.realpath(os.path.dirname(path)) != os.path.normpath(os.path.dirname(os.path.abspath(path))) or os.path.islink(path):
            _refuse("reached through a link", path)
        why, info = still(), os.lstat(path)
        if why:
            _refuse(why, path)
        if not stat.S_ISREG(info.st_mode):
            _refuse(NOT_PLANNED, path)
        _compare(path, (info.st_size, info.st_mtime_ns), size, written, 0 if info.st_mode & stat.S_IWRITE else READ_ONLY, info.st_nlink)
        os.unlink(path)
