"""Tests for the Papyrus family (CH-PAP-*) and the .pex-versus-.psc comparison (CH-SCR-004)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from bench import fixtures, mutation  # noqa: E402
from codehair import config, inventory  # noqa: E402
from codehair.checks import Context, papyrus, run_all  # noqa: E402


def verify(path, **opts):
    package = inventory.open_package(path)
    cfg = config.load(None, {"champollion": opts.pop("champollion", None), "papyrus": opts.pop("papyrus", None)})
    return run_all(Context(package, cfg, None, opts))


class Declarations(unittest.TestCase):
    def test_event_and_function_are_one_kind(self):
        # Champollion prints an event handler as `Function OnX`: the same handler must compare equal.
        source = "Scriptname A\nEvent OnInit()\nEndEvent\n"
        compiled = "ScriptName A\nFunction OnInit()\nEndFunction\n"
        self.assertEqual(papyrus.declarations(source), papyrus.declarations(compiled))

    def test_compiler_made_state_events_are_ignored(self):
        compiled = "Scriptname A\nEvent OnBeginState()\nEndEvent\nEvent OnEndState()\nEndEvent\nFunction Real()\nEndFunction\n"
        self.assertEqual(papyrus.declarations(compiled), {("callable", "real")})

    def test_comments_do_not_declare_anything(self):
        text = "Scriptname A\n; Function Fake()\n;/ Event OnFake() /;\nInt Property Count Auto\n"
        self.assertEqual(papyrus.declarations(text), {("property", "count")})

    def test_a_typed_function_and_an_array_property_are_read(self):
        text = "Scriptname A\nForm[] Property Items Auto\nInt Function Add(Int x)\nEndFunction\n"
        self.assertEqual(papyrus.declarations(text), {("property", "items"), ("callable", "add")})


class Extraction(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-papyrus-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_zip_is_extracted_only_for_plugins_scripts_and_archives_and_never_outside(self):
        clean = fixtures.build_clean(os.path.join(self.tmp, "pkg"))
        out = os.path.join(self.tmp, "p.zip")
        with zipfile.ZipFile(out, "w") as z:
            for base, _, files in os.walk(clean):
                for name in files:
                    full = os.path.join(base, name)
                    z.write(full, os.path.relpath(full, clean).replace(os.sep, "/"))
            z.writestr("../escape.psc", b"Scriptname Escape\n")
        package = inventory.open_package(out)
        ctx = Context(package, config.load(None), None, {})
        root, err = papyrus.workdir(ctx)
        self.assertIsNone(err)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(root), "escape.psc")))
        self.assertTrue(os.path.isfile(os.path.join(root, "TestMod.esp")))
        self.assertFalse(os.path.exists(os.path.join(root, "meshes")), "textures and meshes are never extracted")


class Family(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-papyrus-")
        self.pkg = fixtures.build_clean(os.path.join(self.tmp, "pkg"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_clean_fixture_has_no_papyrus_findings(self):
        findings, _, _ = verify(self.pkg)
        self.assertEqual([f.rule for f in findings if f.rule.startswith("CH-PAP")], [])

    def test_an_unbound_property_used_without_a_guard_is_major(self):
        mutation._m_pap002(self.pkg)
        findings, _, _ = verify(self.pkg)
        hit = [f for f in findings if f.rule == "CH-PAP-002"]
        self.assertEqual([f.severity for f in hit], ["major"])
        self.assertEqual(hit[0].evidence, "MEASURED")
        self.assertTrue(hit[0].file.endswith("PapUnguarded.psc"))

    def test_findings_are_grouped_per_script_and_message(self):
        body = "\n".join('Form function F{0}()\n    return Game.GetFormFromFile(0x80{0}, "Other.esp")\nendFunction'.format(i)
                         for i in range(4))
        mutation._psc(self.pkg, "ManyCalls", body)
        findings, _, _ = verify(self.pkg)
        hit = [f for f in findings if f.rule == "CH-PAP-004"]
        self.assertEqual(len(hit), 1)
        self.assertIn("x4", hit[0].title)

    def test_papyrus_can_be_switched_off_and_the_family_stays_quiet(self):
        mutation._m_pap005(self.pkg)
        findings, _, _ = verify(self.pkg, papyrus=False)
        self.assertEqual([f.rule for f in findings if f.rule.startswith("CH-PAP")], [])

    def test_a_package_without_scripts_has_nothing_to_review_and_no_note(self):
        os.remove(os.path.join(self.pkg, "Scripts", "TestScript.pex"))
        os.remove(os.path.join(self.pkg, "Scripts", "Source", "TestScript.psc"))
        findings, notes, _ = verify(self.pkg)
        self.assertEqual([n for n in notes if n.rule.startswith("CH-PAP")], [])

    def test_engine_log_rules_say_so_when_no_log_was_given(self):
        mutation._m_pap009(self.pkg)
        _, notes, _ = verify(self.pkg)
        self.assertIn("CH-PAP-009", {n.rule for n in notes})


class CompiledVersusSource(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-papyrus-")
        self.pkg = fixtures.build_clean(os.path.join(self.tmp, "pkg"))
        self.real = papyrus._decompile
        self.real_asm = papyrus._assemble

    def tearDown(self):
        papyrus._decompile = self.real
        papyrus._assemble = self.real_asm
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_matching_declarations_are_quiet(self):
        papyrus._decompile = lambda exe, pex, out: "ScriptName TestScript\n"
        findings, _, _ = verify(self.pkg, champollion=sys.executable)
        self.assertEqual([f for f in findings if f.rule == "CH-SCR-004"], [])

    def test_a_difference_is_major_and_names_it(self):
        papyrus._decompile = lambda exe, pex, out: "ScriptName TestScript\nFunction Extra()\nEndFunction\n"
        findings, _, _ = verify(self.pkg, champollion=sys.executable)
        hit = [f for f in findings if f.rule == "CH-SCR-004"]
        self.assertEqual([f.severity for f in hit], ["major"])
        self.assertIn("extra", hit[0].detail)

    def test_no_decompiler_is_a_note_never_a_pass(self):
        os.environ.pop("CHAMPOLLION", None)
        saved, papyrus.shutil.which = papyrus.shutil.which, lambda name: None
        try:
            findings, notes, _ = verify(self.pkg)
        finally:
            papyrus.shutil.which = saved
        self.assertEqual([f for f in findings if f.rule == "CH-SCR-004"], [])
        self.assertIn("CH-SCR-004", {n.rule for n in notes})

    # Champollion cannot rebuild some compiled control flow (a return inside an if/else followed by a jump that never
    # runs: "Orphaned nodes"), yet it still writes the assembly listing. The declarations are all there.
    ASM = (".object TestScript ActiveMagicEffect\n  .variableTable\n    .variable ::Foo_var int\n  .endVariableTable\n"
           "  .stateTable\n    .state\n      .function GetState\n      .endFunction ;GetState\n"
           "      .function GotoState\n      .endFunction ;GotoState\n{}    .endState\n  .endStateTable\n")

    def test_an_undecompilable_script_is_compared_through_its_assembly(self):
        papyrus._decompile = lambda exe, pex, out: None
        papyrus._assemble = lambda exe, pex, out: self.ASM.format("      .function Extra\n      .endFunction ;Extra\n")
        findings, notes, _ = verify(self.pkg, champollion=sys.executable)
        hit = [f for f in findings if f.rule == "CH-SCR-004"]
        self.assertEqual([f.severity for f in hit], ["major"])
        self.assertIn("extra", hit[0].detail)
        self.assertNotIn("CH-SCR-004", {n.rule for n in notes})

    def test_a_matching_assembly_is_quiet(self):
        papyrus._decompile = lambda exe, pex, out: None
        papyrus._assemble = lambda exe, pex, out: self.ASM.format("")
        findings, notes, _ = verify(self.pkg, champollion=sys.executable)
        self.assertEqual([f for f in findings if f.rule == "CH-SCR-004"], [])
        self.assertNotIn("CH-SCR-004", {n.rule for n in notes})

    def test_no_decompile_and_no_assembly_is_a_note_never_a_pass(self):
        papyrus._decompile = lambda exe, pex, out: None
        papyrus._assemble = lambda exe, pex, out: None
        findings, notes, _ = verify(self.pkg, champollion=sys.executable)
        self.assertEqual([f for f in findings if f.rule == "CH-SCR-004"], [])
        self.assertIn("CH-SCR-004", {n.rule for n in notes})

    def test_assembly_declarations_skip_compiler_made_and_variables(self):
        text = self.ASM.format("      .function OnBeginState\n      .endFunction ;OnBeginState\n"
                               "      .function OnEffectStart\n      .endFunction ;OnEffectStart\n")
        text = text.replace("  .stateTable", "  .propertyTable\n    .property Target actor auto\n"
                                              "  .endPropertyTable\n  .stateTable")
        self.assertEqual(papyrus.asm_declarations(text),
                         {("callable", "oneffectstart"), ("property", "target")})


if __name__ == "__main__":
    unittest.main()
