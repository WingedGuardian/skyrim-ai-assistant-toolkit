"""W-/S-GAME-FILE-HELD: refuse an edit to a game file that a running test holds.

User ruling 2026-12-09: a queued test can list GAME files (`--game-file`, SkyrimNet settings): files its game rewrites
during the run. After the game closes they are reset to their original, whatever changed them, because nothing can
tell the test game's change from anyone else's. So an edit another session makes to one of them while the test runs
would be undone. It is not lost (the restore keeps the version the run left in the journal and names it), but nobody
would notice. This rule refuses such an edit while the file is held, with a reason the agent can act on: wait for
the test to finish, then edit.

NARROW by design: only the exact files a test listed as game files, only between its turn and its restore (the queue
ledger's turn details, `shared_claims.held_game_files`). Judged: an Edit/Write/patch of the file, and a shell write
primitive or copy onto it (writes.py's targets: redirects, tee, Set-Content, sed -i, cp/mv/Copy-Item destinations).
Not judged: the user's own edits outside an agent (Notepad++, the SkyrimNet dashboard), writes a test runner makes
from inside its own process (the guard sees `python runner.py`, not what it writes), and a path held in a variable
the parser cannot read. The test's own agent session is refused like any other: no session id reaches the queue.
Fail OPEN, never silently (like queue_launch.py): an unreadable ledger or journal allows the call and the engine
writes the error to the audit log, because this rule protects an edit from being undone later, not a file from loss.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path.replace("/", os.sep)))


def held() -> dict:
    """{normcased path: owner} from the machine's launch queue; {} when the queue holds no game files."""
    tools = str(Path(__file__).resolve().parents[1])
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import shared_claims
    return shared_claims.held_game_files()


def _hit(paths, holding):
    for path in paths:
        if path and _key(path) in holding:
            return path, holding[_key(path)]
    return None


def write_finding(req, holding):
    """(path, owner) for the first file a write request (Edit/Write/patch) changes that a test holds, else None."""
    from . import targets
    resolved = [targets.resolve_literal(p, req.cwd or "", os.environ) for p in req.paths]
    return _hit(resolved, holding)


def shell_finding(req, holding):
    """(path, owner) for the first held file a shell command writes or copies onto, else None."""
    from . import shellparse, targets, writes
    parsed = shellparse.parse(req.command, req.shell or "")
    found = []
    for e in parsed.execs:
        e = writes.substituted(e)
        words = list(writes.write_targets(e)) + [dst for dst, _ in writes.copy_targets(e)]
        found.extend(targets.resolve_operand(e, w, req.cwd or "", os.environ) for w in words)
    return _hit(found, holding)


def finding(req, holding=None):
    if req.kind not in ("write", "shell") or (req.kind == "shell" and not isinstance(req.command, str)):
        return None
    holding = held() if holding is None else holding
    if not holding:
        return None
    hit = write_finding(req, holding) if req.kind == "write" else None
    if hit is None and req.kind == "shell":
        hit = shell_finding(req, holding)
        if hit is None and req.paths:
            hit = write_finding(req, holding)
    return hit
