"""How fast the background run may work.

The shared brake (modding_harness/housekeep_budget.py) holds it to 400 disk operations and 4 MiB a second. One look through
300,000 folders takes over an hour at that speed, and an archive of a few GiB never gets done in a day's share. So while
nobody is at the PC and no game runs it works ten times faster, and at the old speed again within a second of the first
touch (user, 2026-12-27)."""
import ctypes as c
import os
import threading
import time
from contextlib import contextmanager

FASTER = 10
LOOK_EVERY_S = 1
ASK_FOR_GAMES_EVERY_S = 10
ASK_AGAIN_BESIDE_A_GAME_S = 60         # each question starts a program, and housekeep may wait for the game for hours


class _LastInput(c.Structure):
    _fields_ = [("size", c.c_uint), ("tick", c.c_uint)]


def idle_seconds() -> float:
    """Seconds since anybody touched mouse or keyboard; 0 (somebody is there) wherever that cannot be asked."""
    if os.name != "nt":
        return 0
    last = _LastInput(c.sizeof(_LastInput))
    if not c.windll.user32.GetLastInputInfo(c.byref(last)):
        return 0
    return _seconds_between(last.tick, c.windll.kernel32.GetTickCount())


def _seconds_between(touch, now) -> float:
    idle = (now - touch) & 0xFFFFFFFF                   # both wrap after 49 days
    return idle / 1000 if idle < 1 << 31 else 0         # a touch in this very moment can lie a tick ahead


def full_screen() -> bool:
    """A film, a presentation or a game that no list names: nobody touches anything, and somebody is there."""
    state = c.c_int(0)
    return os.name == "nt" and c.windll.shell32.SHQueryUserNotificationState(c.byref(state)) == 0 and state.value in (2, 3, 4)


def away(cfg, games) -> bool:
    """In VR nobody touches mouse or keyboard for hours, so a running game counts as somebody being there."""
    minutes = cfg["fast_while_away_minutes"]
    if not isinstance(minutes, (int, float)) or not minutes > 0 or idle_seconds() < minutes * 60 or full_screen():
        return False
    try:
        return not games()
    except Exception:                                   # not known: then somebody may be playing
        return False


@contextmanager
def faster_while_away(cfg, budget, games):
    """BUDGET is the brake's module; it reads its two rates at every step. GAMES() lists the running games."""
    slow, over, known = (budget.BYTE_RATE, budget.OPERATION_RATE), threading.Event(), [float("-inf"), []]

    def running():
        if time.monotonic() - known[0] >= (ASK_AGAIN_BESIDE_A_GAME_S if known[1] else ASK_FOR_GAMES_EVERY_S):
            known[1] = games()
            known[0] = time.monotonic()
        return known[1]

    def watch():
        while not over.wait(LOOK_EVERY_S):
            times = FASTER if away(cfg, running) and not over.is_set() else 1
            budget.BYTE_RATE, budget.OPERATION_RATE = (rate * times for rate in slow)
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield
    finally:
        over.set()
        watcher.join(15)                                # it may be waiting for Windows' list of programs
        budget.BYTE_RATE, budget.OPERATION_RATE = slow
