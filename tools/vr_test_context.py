"""VR test files under the shared rollback journal."""
from __future__ import annotations

import uuid
from pathlib import Path

from modding_harness.context_windows import WindowsPublisher
from modding_harness.test_context import ContextConflict, Journal, absolute, sha256


class VrTestContext:
    def __init__(self, home, record):
        self.record = record
        self.backend = WindowsPublisher()
        run = record["run"]
        if uuid.UUID(hex=run).hex != run:
            raise ContextConflict("invalid VR test context run identity")
        folder = absolute(home, missing=True) / "test-context-runs" / run
        changes = {Path(row["path"]): (row["ordinary"], row["temporary"]) for row in record["changes"]}
        self.journal = Journal(folder, record["owner"], run, changes, reset=[Path(x) for x in record.get("reset", ())])

    @classmethod
    def capture(cls, home, owner, operations, watched, authority, reset=()):
        """Build the candidate from the ordinary bytes observed under this turn. RESET: changed files the started
        program itself rewrites while it runs (SteamVR's settings): see Journal(reset=)."""
        turn = authority()
        record = {"owner": owner, "run": uuid.uuid4().hex, "changes": [],
                  "watched": [str(path) for path in sorted(set(watched) | operations.keys())]}
        backend = WindowsPublisher()
        baseline, captured, payloads = {}, {}, {}
        for raw in record["watched"]:
            target = Path(raw)
            row, data = backend.capture(target)
            baseline[raw] = row
            captured[target] = data
        for target, prepare in operations.items():
            row = baseline[str(target)]
            if row is None:
                raise ContextConflict(f"the ordinary VR input is missing: {target}")
            payload = prepare(captured[target], captured)
            digest = sha256(payload) if payload is not None else None
            if digest == row["sha256"]:
                continue
            payloads[target] = payload
            record["changes"].append({"path": str(target), "ordinary": row["sha256"], "temporary": digest})
        record["reset"] = [str(target) for target in reset if target in payloads and payloads[target] is not None]
        context = cls(home, record)
        for target, payload in payloads.items():
            if payload is None:
                backend.require_move_volume(context.journal.parking(target), target)
        if authority() != turn:
            raise ContextConflict("the VR test queue turn changed during baseline capture")
        context.journal.path.parent.mkdir(parents=True, exist_ok=True)
        context.journal.begin(backend, baseline)
        context.journal.record("queue-turn", turn)
        return context, baseline, payloads

    def observe(self):
        return {path: self.backend.capture(Path(path))[0] for path in self.record["watched"]}

    def publish(self, baseline, payloads, authority):
        expected = dict(baseline)
        for target, payload in payloads.items():
            self.check_turn(authority)
            if payload is None:
                self.journal.park(target, self.backend, baseline)
                expected[str(target)] = None
            else:
                expected[str(target)] = self.journal.publish(target, payload, self.backend, baseline)
        self.check_turn(authority)
        self.journal.prepare(expected, self.observe)

    def check_turn(self, authority):
        if authority() != self.journal.read("queue-turn"):
            raise ContextConflict("the VR test queue turn changed")

    def verify(self, owner, authority, running=False):
        """RUNNING: SteamVR is up, so the reset files (its own settings) are not compared."""
        if owner != self.record["owner"]:
            raise ContextConflict("the prepared VR test context belongs to another queue turn")
        self.check_turn(authority)
        self.journal.verify(self.observe, running=running)
        self.check_turn(authority)

    def restore(self, authority):
        def authorize(target, operation, destination):
            if target not in self.journal.rows:
                raise ContextConflict("the VR cleanup path is outside this test context")
            _, temporary = self.journal.rows[target]
            expected = ("unpark", self.journal.parking(target)) if temporary is None else ("write", None)
            if (operation, destination) != expected:
                raise ContextConflict("the VR cleanup operation is outside this test context")

        return self.journal.restore(self.backend, self.observe, lambda: self.check_turn(authority), authorize)
