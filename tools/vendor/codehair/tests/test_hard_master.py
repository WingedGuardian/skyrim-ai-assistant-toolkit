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

    def a5_for_othermod(self, masters, patch_masters=None, attach_to=None):
        """HmMod.esp with `masters`; optionally an optional HmPatch.esp with `patch_masters`; `attach_to` names the
        plugin ("HmMod.esp" or "HmPatch.esp") whose record runs HmUser, else the script is attached to nothing."""
        mod = self.tmp / "mod"
        (mod / "Scripts" / "Source").mkdir(parents=True)
        (mod / "Scripts" / "Source" / "HmUser.psc").write_text(SCRIPT, encoding="utf-8", newline="\n")

        def records(name, count):
            if attach_to != name:
                return ()
            return ((count << 24 | 0x800, "HmRecord", fixtures.vmad([("HmUser", [])])),)
        (mod / "HmMod.esp").write_bytes(fixtures.plugin(masters=masters, records=records("HmMod.esp", len(masters))))
        if patch_masters is not None:
            (mod / "HmPatch.esp").write_bytes(fixtures.plugin(
                masters=patch_masters, records=records("HmPatch.esp", len(patch_masters))))
        out = self.tmp / "out"
        mif._selftest_run(["--mod", str(mod), "--out", str(out), "--quiet"])
        data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
        return [f for f in data.get("findings", []) if "othermod.esp" in json.dumps(f).lower()]

    def test_a_soft_dependency_is_still_reported(self):
        self.assertTrue(self.a5_for_othermod(("Skyrim.esm", "Update.esm")))

    def test_a_hard_master_is_not_a_soft_dependency(self):
        self.assertEqual(self.a5_for_othermod(("Skyrim.esm", "Update.esm", "OtherMod.esp")), [])

    # A package can hold an optional patch plugin whose masters the main plugin does not have: a script the main
    # plugin runs still loads without OtherMod.esp, so its call stays a soft dependency.
    BASE = ("Skyrim.esm", "Update.esm")
    PATCH = ("Skyrim.esm", "Update.esm", "HmMod.esp", "OtherMod.esp")

    def test_a_master_of_only_the_optional_plugin_is_still_soft_for_an_unattached_script(self):
        self.assertTrue(self.a5_for_othermod(self.BASE, self.PATCH))

    def test_a_master_of_only_the_optional_plugin_is_still_soft_for_the_main_plugins_script(self):
        self.assertTrue(self.a5_for_othermod(self.BASE, self.PATCH, attach_to="HmMod.esp"))

    def test_a_script_only_the_patch_runs_may_rely_on_the_patchs_master(self):
        self.assertEqual(self.a5_for_othermod(self.BASE, self.PATCH, attach_to="HmPatch.esp"), [])

    def test_same_named_variants_need_to_share_a_hard_master(self):
        mod = self.tmp / "mod"
        (mod / "Scripts" / "Source").mkdir(parents=True)
        (mod / "Scripts" / "Source" / "HmUser.psc").write_text(SCRIPT, encoding="utf-8", newline="\n")
        candidates = []
        for option, masters in (("basic", self.BASE), ("enhanced", self.BASE + ("OtherMod.esp",))):
            plugin = mod / option / "HmMod.esp"
            plugin.parent.mkdir()
            vmad = fixtures.vmad([("HmUser", [])])
            plugin.write_bytes(fixtures.plugin(masters=masters, records=[(len(masters) << 24 | 0x800, "Quest", vmad)]))
            candidates.extend(["--plugin", str(plugin)])
        out = self.tmp / "out"
        mif._selftest_run(["--mod", str(mod), "--out", str(out), "--quiet", *candidates])
        data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
        soft = [f for f in data["findings"] if f.get("check") == "A5"]
        self.assertTrue(any("othermod.esp" in json.dumps(f).lower() for f in soft), data)

    def test_a_logged_missing_hard_master_keeps_its_call_site(self):
        """Skipping the A5 report must not hide the call from the log join: the log proves the plugin was absent."""
        mod = self.tmp / "mod"
        (mod / "Scripts" / "Source").mkdir(parents=True)
        (mod / "Scripts" / "Source" / "HmUser.psc").write_text(SCRIPT, encoding="utf-8", newline="\n")
        (mod / "HmMod.esp").write_bytes(fixtures.plugin(masters=("Skyrim.esm", "Update.esm", "OtherMod.esp")))
        log = self.tmp / "Papyrus.0.log"
        log.write_text("[12/14/2026 - 10:00:00PM] Papyrus log opened (PC)\n"
                       '[12/14/2026 - 10:00:01PM] error: File "OtherMod.esp" does not exist or is not currently loaded.\n'
                       "stack:\n\t<unknown self>.Game.GetFormFromFile() - \"<native>\" Line ?\n"
                       "\t[HmQuest (02000800)].HmUser.Fetch() - \"HmUser.psc\" Line 4\n", encoding="utf-8")
        out = self.tmp / "out"
        mif._selftest_run(["--mod", str(mod), "--out", str(out), "--quiet", "--log", str(log)])
        data = json.loads((out / "findings.json").read_text(encoding="utf-8"))
        d3 = [f for f in data.get("findings", []) if f.get("check") == "D3"]
        self.assertEqual([(f["tier"], f["line"]) for f in d3], [("DEFINITE", 4)], d3)


if __name__ == "__main__":
    unittest.main()
