"""A5 (soft dependency): GetFormFromFile on a plugin the mod's own plugin already lists as a master is not soft."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from bench import fixtures  # noqa: E402
from codehair.vendor import mod_issue_finder as mif  # noqa: E402

SCRIPT = """scriptname HmUser extends Quest

function Fetch()
    Form f = Game.GetFormFromFile(0x800, "OtherMod.esp")
    Debug.Trace(f)
endFunction
"""


class HardMaster(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def a5_for_othermod(self, masters):
        mod = self.tmp / "mod"
        (mod / "Scripts" / "Source").mkdir(parents=True)
        (mod / "Scripts" / "Source" / "HmUser.psc").write_text(SCRIPT, encoding="utf-8", newline="\n")
        (mod / "HmMod.esp").write_bytes(fixtures.plugin(masters=masters))
        out = self.tmp / "out"
        mif._selftest_run(["--mod", str(mod), "--out", str(out), "--quiet"])
        data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
        return [f for f in data.get("findings", []) if "othermod.esp" in json.dumps(f).lower()]

    def test_a_soft_dependency_is_still_reported(self):
        self.assertTrue(self.a5_for_othermod(("Skyrim.esm", "Update.esm")))

    def test_a_hard_master_is_not_a_soft_dependency(self):
        self.assertEqual(self.a5_for_othermod(("Skyrim.esm", "Update.esm", "OtherMod.esp")), [])


if __name__ == "__main__":
    unittest.main()
