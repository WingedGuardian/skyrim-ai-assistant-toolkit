"""Process-owned OS locks: a killed process cannot leave a stale ownership flag."""
import contextlib
import errno
import os
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl


HELD = (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK)


def is_held(busy):
    """Whether exclusive() raised BUSY because somebody holds the lock, and not because locks do not work there at all."""
    return getattr(busy.__cause__, "errno", None) in HELD


@contextlib.contextmanager
def exclusive(path, wait=5.0):
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise TimeoutError("preservation/cache lock is busy") from error      # a caller may look why (is_held)
                time.sleep(0.005)
        try:
            yield
        finally:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
