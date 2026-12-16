"""Tier 0 tests. Run: python -m unittest discover -s tests -v   (from CodeHair/)"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from bench import fixtures  # noqa: E402
from codehair import cli, rules  # noqa: E402
from codehair.checks import REGISTRY  # noqa: E402


def run_cli(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cli.main(argv)
    return code, out.getvalue()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-test-")
        self.pkg = fixtures.build_clean(os.path.join(self.tmp, "pkg"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def verify(self, *extra):
        report = os.path.join(self.tmp, "report.json")
        code, out = run_cli(["verify", self.pkg, "--json", report, "-q"] + list(extra))
        with open(report, "r", encoding="utf-8") as f:
            return code, json.load(f), out


class CleanPackage(Fixture):
    def test_clean_package_passes_with_no_findings(self):
        code, report, _ = self.verify()
        self.assertEqual(code, 0)
        self.assertEqual(report["findings"], [], report["findings"])
        self.assertEqual(report["schema"], "codehair.report/2")
        self.assertEqual(report["result"]["scope"], "package")
        self.assertGreater(report["rules_run"], 20)

    def test_clean_package_reports_what_it_did_not_check(self):
        # Three honest gaps in the fixture: its .pex is not decompilable (CH-SCR-004), no script property was
        # compared against a plugin binding (CH-PAP-001), and no Papyrus log was given (CH-PAP-009/010).
        code, report, _ = self.verify("--strict")
        self.assertEqual(code, 3)
        self.assertEqual(sorted(n["rule"] for n in report["not_checked"]),
                         ["CH-PAP-001", "CH-PAP-009", "CH-SCR-004"])
        self.assertEqual(report["result"]["label"], "could_not_check")

    def test_terminal_report_names_the_denominators(self):
        code, out = run_cli(["verify", self.pkg])
        self.assertEqual(code, 0)
        self.assertIn("rules ran", out)
        self.assertIn("could not check", out)
        self.assertIn("RESULT: PASS", out)


class Registry(unittest.TestCase):
    def test_every_rule_has_a_check_and_every_check_has_a_rule(self):
        self.assertEqual(sorted(REGISTRY), sorted(rules.RULES),
                         "a rule with no check is a promise; a check with no rule is undocumented")

    def test_generated_rule_doc_matches_the_catalogue(self):
        path = os.path.join(ROOT, "docs", "RULES.md")
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), rules.render_markdown(),
                             "docs/RULES.md is stale: python -m codehair rules --markdown -o docs/RULES.md")


class Baseline(Fixture):
    def test_manifest_round_trip_is_clean(self):
        manifest = os.path.join(self.tmp, "SHIPPED-MANIFEST.json")
        self.assertEqual(run_cli(["manifest", self.pkg, "-o", manifest, "--version", "1.0.0"])[0], 0)
        code, report, _ = self.verify("--baseline", manifest)
        self.assertEqual(code, 0)
        self.assertEqual(report["diff"]["missing"], [])
        self.assertEqual(report["baseline"]["version"], "1.0.0")

    def test_a_file_the_baseline_had_but_the_package_dropped_is_major(self):
        manifest = os.path.join(self.tmp, "SHIPPED-MANIFEST.json")
        run_cli(["manifest", self.pkg, "-o", manifest])
        fixtures.remove(self.pkg, "meshes/test.nif")
        code, report, _ = self.verify("--baseline", manifest)
        self.assertEqual(code, 1)  # the default gate is major: a dropped file stops the release
        self.assertIn("CH-BL-001", [f["rule"] for f in report["findings"]])
        code, _, _ = self.verify("--baseline", manifest, "--fail-on", "blocker")
        self.assertEqual(code, 0)  # blocker is the explicit, looser gate
        self.assertEqual(report["diff"]["missing"], ["meshes/test.nif"])


class Archive(Fixture):
    def test_unsafe_zip_path_is_a_blocker(self):
        out = os.path.join(self.tmp, "evil.zip")
        with zipfile.ZipFile(out, "w") as z:
            for base, _, files in os.walk(self.pkg):
                for name in files:
                    full = os.path.join(base, name)
                    z.write(full, os.path.relpath(full, self.pkg).replace(os.sep, "/"))
            z.writestr("../escape.txt", b"x")
        report = os.path.join(self.tmp, "r.json")
        code, _ = run_cli(["verify", out, "--json", report, "-q"])
        self.assertEqual(code, 1)
        with open(report, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("CH-PKG-001", [f["rule"] for f in data["findings"]])


class RealWorldFalsePositives(Fixture):
    """Each of these was a false positive found by running against installed mods."""

    def rules(self, report):
        return {f["rule"]: f["severity"] for f in report["findings"]}

    def test_creation_club_master_is_official_content(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "ccBGSSSE001-Fish.esm", "ccQDRSSE001-SurvivalMode.esl"),
            records=[(0x02000800, "TestSword")]))
        code, report, _ = self.verify()
        self.assertNotIn("CH-PLG-002", self.rules(report))

    def test_third_party_master_is_still_flagged(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "SomeOtherMod.esp"), records=[(0x02000800, "TestSword")]))
        code, report, _ = self.verify()
        self.assertIn("CH-PLG-002", self.rules(report))

    def test_scripts_inside_a_bsa_are_not_claimed_missing(self):
        fixtures.write(self.pkg, "TestMod - Scripts.bsa", b"BSA\0" + b"\0" * 32)
        fixtures.remove(self.pkg, "Scripts/TestScript.pex")
        code, report, _ = self.verify()
        self.assertNotIn("CH-SCR-001", self.rules(report))
        self.assertIn("CH-SCR-001", [n["rule"] for n in report["not_checked"]])

    def test_esl_object_ids_below_0x800_are_info(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            flags=0x200, records=[(0x02000001, "LowId")]))
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PLG-005"), "info")
        self.assertNotIn("CH-PLG-003", self.rules(report))

    def test_esl_id_wider_than_12_bits_is_major(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            flags=0x200, records=[(0x02001234, "Wide")]))
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PLG-003"), "major")

    def test_installed_profile_drops_release_hygiene(self):
        fixtures.remove(self.pkg, "readme.txt")
        fixtures.remove(self.pkg, "License.txt")
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-009"), "minor")
        code, report, _ = self.verify("--profile", "installed")
        self.assertNotIn("CH-PKG-009", self.rules(report))
        self.assertIn("CH-PKG-009", [n["rule"] for n in report["not_checked"]])

    def test_installed_profile_drops_source_tree_noise(self):
        fixtures.write(self.pkg, "source/main.cpp", b"int main(){}")
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-003"), "blocker")
        code, report, _ = self.verify("--profile", "installed")
        self.assertNotIn("CH-PKG-003", self.rules(report))
        self.assertIn("CH-PKG-003", [n["rule"] for n in report["not_checked"]])

    def test_source_dump_orphan_is_minor_and_scripts_source_is_major(self):
        fixtures.write(self.pkg, "Source/Scripts/TIF__040008D2.psc", b"Scriptname X\n")
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-SCR-001"), "minor")
        fixtures.write(self.pkg, "Scripts/Source/Orphan.psc", b"Scriptname Orphan\n")
        code, report, _ = self.verify()
        severities = {(f["rule"], f["severity"]) for f in report["findings"]}
        self.assertIn(("CH-SCR-001", "major"), severities)
        self.assertIn(("CH-SCR-001", "minor"), severities)

    def test_fomod_sources_resolve_from_the_package_root_not_from_fomod(self):
        # Measured on real releases: README.txt / LICENSE.txt sit at the zip root and a FOMOD names them as
        # source="README.txt". Resolving against fomod/ made every such source a false BLOCKER.
        xml = fixtures.MODULE_XML.replace(b"options\optional.esp", b"README.txt")
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", xml)
        fixtures.write(self.pkg, "README.txt", b"read me")
        code, report, _ = self.verify()
        self.assertNotIn("CH-PKG-005", self.rules(report))
        # A file that exists only INSIDE fomod/ is not where the installer looks.
        fixtures.write(self.pkg, "fomod/OnlyHere.txt", b"x")
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", xml.replace(b"README.txt", b"OnlyHere.txt"))
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-005"), "blocker")

    def test_fomod_schema_order_and_required_children_are_blockers(self):
        # Missives 2026 0.5.7: Vortex refused the installer with Sch_InvalidElementContentExpecting; MO2 did not care.
        good = fixtures.MODULE_XML
        code, report, _ = self.verify()
        self.assertNotIn("CH-PKG-017", self.rules(report))
        flipped = good.replace(b"<description>core</description>",
                               b'<conditionFlags><flag name="a">1</flag></conditionFlags><description>core</description>')
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", flipped)
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-017"), "blocker")
        # a plugin with neither <files> nor <conditionFlags> is invalid; either one alone is valid
        bare = good.split(b"<files>")[0] + (b'<typeDescriptor><type name="Optional"/></typeDescriptor></plugin>'
                                            b"</plugins></group></optionalFileGroups></installStep></installSteps></config>")
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", bare)
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-017"), "blocker")
        flags_only = bare.replace(b"<typeDescriptor>",
                                  b'<conditionFlags><flag name="a">1</flag></conditionFlags><typeDescriptor>', 1)
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", flags_only)
        code, report, _ = self.verify()
        self.assertNotIn("CH-PKG-017", self.rules(report))
        # an empty <files/> is legal in the schema (lxml agrees), so it must not be reported
        empty = good.replace(b'<file source="options\\optional.esp" destination=""/>', b"")
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", empty)
        code, report, _ = self.verify()
        self.assertNotIn("CH-PKG-017", self.rules(report))

    def test_fomod_flag_dependency_on_a_flag_nothing_sets(self):
        xml = fixtures.MODULE_XML.replace(
            b'<installStep name="Main">',
            b'<installStep name="Main"><visible><flagDependency flag="ghost" value="On"/></visible>')
        fixtures.write(self.pkg, "fomod/ModuleConfig.xml", xml)
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-018"), "major")
        self.assertNotIn("CH-PKG-017", self.rules(report))

    def test_fomod_inside_a_source_tree_is_not_an_installer(self):
        fixtures.write(self.pkg, "source/Mod/installer/fomod/ModuleConfig.xml",
                       fixtures.MODULE_XML.replace(b"options\\optional.esp", b"options\\gone.esp"))
        code, report, _ = self.verify()
        self.assertNotIn("CH-PKG-005", self.rules(report))
        # Deliberately not checked must never read as checked.
        self.assertIn("CH-PKG-005", [n["rule"] for n in report["not_checked"]])

    def test_master_installed_in_another_package_is_info_not_major(self):
        other = os.path.join(self.tmp, "other-mods", "Some Other Mod")
        os.makedirs(other)
        with open(os.path.join(other, "SomeOtherMod.esp"), "wb") as f:
            f.write(fixtures.plugin(records=[(0x02000800, "Other")]))
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "SomeOtherMod.esp"), records=[(0x02000800, "TestSword")]))
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PLG-002"), "major")
        code, report, _ = self.verify("--mods-root", os.path.join(self.tmp, "other-mods"))
        self.assertEqual(self.rules(report).get("CH-PLG-002"), "info")

    def test_pdb_is_minor_and_cpp_is_still_a_blocker(self):
        fixtures.write(self.pkg, "SKSE/Plugins/Thing.pdb", b"\0" * 8)
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-012"), "minor")
        self.assertNotIn("CH-PKG-003", self.rules(report))
        fixtures.write(self.pkg, "Source/main.cpp", b"int main(){}")
        code, report, _ = self.verify()
        self.assertEqual(self.rules(report).get("CH-PKG-003"), "blocker")


class Claims(Fixture):
    def test_version_mismatch_is_major_and_gates_by_default(self):
        code, report, _ = self.verify("--expect-version", "9.9.9")
        self.assertEqual(code, 1)
        self.assertIn("CH-CLM-001", [f["rule"] for f in report["findings"]])
        code, report, _ = self.verify("--expect-version", "9.9.9", "--fail-on", "blocker")
        self.assertEqual(code, 0)


class DiffScope(Fixture):
    """Tier 1, file level: a baseline narrows the gate without hiding anything."""

    def manifest(self):
        path = os.path.join(self.tmp, "shipped.json")
        code, out = run_cli(["manifest", self.pkg, "-o", path, "--version", "1.0"])
        self.assertEqual(code, 0, out)
        return path

    def test_finding_on_an_unchanged_file_does_not_gate(self):
        fixtures.write(self.pkg, "Old.log", b"leftover\n")
        baseline = self.manifest()
        # Control: without a baseline this minor fails a --fail-on minor run.
        code, report, _ = self.verify("--fail-on", "minor")
        self.assertEqual(code, 1)
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "minor")
        self.assertEqual(code, 0, report["findings"])
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["pre_existing"]["count"], 1)
        self.assertEqual(report["pre_existing"]["findings"][0]["rule"], "CH-PKG-004")

    def test_finding_on_a_changed_file_still_fails(self):
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Missing.esp"), flags=0x200, records=[(0x02000800, "TestSword")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertEqual(code, 1)
        # Update.esm dropped out of the master list too: that is a save-compat change (CH-BL-003).
        self.assertEqual(sorted((f["rule"], f["scope"]) for f in report["findings"]),
                         [("CH-BL-003", "in-diff"), ("CH-PLG-002", "in-diff")])

    def test_a_file_removed_since_the_baseline_stays_loud(self):
        fixtures.write(self.pkg, "Old.log", b"x\n")
        baseline = self.manifest()
        fixtures.remove(self.pkg, "Old.log")
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertEqual(code, 1)
        self.assertIn(("CH-BL-001", "in-diff"),
                      [(f["rule"], f["scope"]) for f in report["findings"]])

    def test_a_release_level_claim_stays_in_scope_when_the_file_is_unchanged(self):
        # Info.xml is byte-identical; the mismatch is created by this release's --expect-version.
        baseline = self.manifest()
        code, report, _ = self.verify("--baseline", baseline, "--expect-version", "9.9.9",
                                      "--fail-on", "minor")
        self.assertEqual(report["result"]["scope"], "diff")
        self.assertIn("CH-CLM-001", [f["rule"] for f in report["findings"]],
                      "a new version claim must not be filed as pre-existing")
        self.assertEqual(code, 1)

    def test_a_case_only_rename_is_not_a_removal(self):
        baseline = self.manifest()
        os.rename(os.path.join(self.pkg, "readme.txt"), os.path.join(self.pkg, "README.txt"))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertEqual(report["diff"]["missing"], [])
        self.assertEqual(report["diff"]["new"], [])
        self.assertNotIn("CH-BL-001", [f["rule"] for f in report["findings"]])
        self.assertEqual(code, 0)

    def test_without_a_baseline_the_report_says_the_package_is_in_scope(self):
        code, out = run_cli(["verify", self.pkg])
        self.assertIn("whole package in scope", out)

    def test_fail_on_none_does_not_print_pass_next_to_a_blocker(self):
        fixtures.write(self.pkg, "Source/main.cpp", b"int main(){}")
        code, out = run_cli(["verify", self.pkg, "--fail-on", "none"])
        self.assertEqual(code, 0)
        self.assertIn("RESULT: NOT GATED", out)
        self.assertNotIn("RESULT: PASS", out)

    def test_json_dash_is_stdout_and_creates_no_file(self):
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            code, out = run_cli(["verify", self.pkg, "--json", "-", "-q"])
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "-")))
            self.assertEqual(json.loads(out)["schema"], "codehair.report/2")
        finally:
            os.chdir(cwd)


class RecordScope(Fixture):
    """Tier 1, record level: a changed record gates, its neighbours stay pre-existing."""

    def esl(self, wide_name="WideOne", low_name="LowOne"):
        # One record with bits 12-23 set (CH-PLG-003, major) and one below 0x800 (CH-PLG-005, info).
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=(), flags=0x200,
            records=[(0x001234, wide_name), (0x000005, low_name)]))

    def manifest(self):
        path = os.path.join(self.tmp, "shipped.json")
        code, out = run_cli(["manifest", self.pkg, "-o", path, "--version", "1.0"])
        self.assertEqual(code, 0, out)
        return path

    def test_manifest_carries_record_fingerprints(self):
        self.esl()
        with open(self.manifest(), "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["schema"], "codehair.manifest/2")
        records = data["plugins"]["TestMod.esp"]["records"]
        self.assertTrue(any(r.startswith("00001234:WEAP:") for r in records), records)
        self.assertTrue(any(r.startswith("00000005:WEAP:") for r in records), records)

    def test_editing_one_record_gates_only_that_record(self):
        self.esl()
        baseline = self.manifest()
        self.esl(wide_name="WideOneEdited")          # one record's body changes, nothing else
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertEqual(report["diff"]["records"]["TestMod.esp"]["changed"], ["00001234:WEAP"])
        self.assertIn("CH-PLG-003", [f["rule"] for f in report["findings"]])
        self.assertIn("CH-PLG-005", [f["rule"] for f in report["pre_existing"]["findings"]])
        self.assertEqual(code, 1)

    def test_editing_the_other_record_leaves_the_major_pre_existing(self):
        self.esl()
        baseline = self.manifest()
        self.esl(low_name="LowOneEdited")
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertIn("CH-PLG-005", [f["rule"] for f in report["findings"]])
        self.assertIn("CH-PLG-003", [f["rule"] for f in report["pre_existing"]["findings"]])
        self.assertEqual(code, 0, "the wide record did not change; it must not gate")

    def test_a_deleted_record_gates(self):
        self.esl()
        baseline = self.manifest()
        # 0x000005 is gone: the diff knows, and CH-BL-002 must say so.
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=(), flags=0x200, records=[(0x001234, "WideOne")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertIn("CH-BL-002", [f["rule"] for f in report["findings"]])
        self.assertEqual(code, 1)

    def test_a_master_addition_is_a_renumbering_not_a_deletion(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",), records=[(0x01000800, "Thing")]))
        baseline = self.manifest()
        # Same body, one more master: every own FormID shifts up a byte.
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm"), records=[(0x02000800, "Thing")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertEqual(code, 0, [f["rule"] for f in report["findings"]])
        self.assertTrue(report["diff"]["records"]["TestMod.esp"].get("renumbered"))
        self.assertNotIn("CH-BL-002", [f["rule"] for f in report["findings"]])

    def test_a_master_addition_with_new_content_reports_only_the_new_record(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",), records=[(0x01000800, "Thing")]))
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm"),
            records=[(0x02000800, "Thing"), (0x02000801, "BrandNew")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        entry = report["diff"]["records"]["TestMod.esp"]
        self.assertTrue(entry.get("renumbered"))
        self.assertEqual(entry["removed"], [])
        self.assertEqual(entry["new"], ["02000801:WEAP"])
        self.assertNotIn("CH-BL-002", [f["rule"] for f in report["findings"]])
        self.assertEqual(code, 0)

    def test_a_master_addition_with_a_deletion_reports_that_one_record(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",),
            records=[(0x01000800, "Kept"), (0x01000801, "Dropped")]))
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm"), records=[(0x02000800, "Kept")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        entry = report["diff"]["records"]["TestMod.esp"]
        self.assertTrue(entry.get("renumbered"))
        self.assertEqual(entry["removed"], ["01000801:WEAP"])
        self.assertIn("CH-BL-002", [f["rule"] for f in report["findings"]])
        self.assertEqual(code, 1)

    def test_a_record_edited_while_the_master_is_added_is_a_change(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",), records=[(0x01000800, "Before")]))
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm"), records=[(0x02000800, "After")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        entry = report["diff"]["records"]["TestMod.esp"]
        self.assertTrue(entry.get("renumbered"))
        self.assertEqual(entry["removed"], [])
        self.assertEqual(entry["changed"], ["02000800:WEAP"])
        self.assertNotIn("CH-BL-002", [f["rule"] for f in report["findings"]])

    def test_a_deletion_is_not_swallowed_without_a_master_change(self):
        # An override removed and an own record added share a low 24-bit id and nothing else. With
        # no master added or removed, no FormID index can legitimately have moved, so pairing them
        # would hide a real deletion behind an unrelated record.
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm"), records=[(0x00000800, "Thing")]))
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm"), records=[(0x02000800, "Thing")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        entry = report["diff"]["records"]["TestMod.esp"]
        self.assertNotIn("renumbered", entry)
        self.assertEqual(entry["removed"], ["00000800:WEAP"])
        self.assertEqual(entry["new"], ["02000800:WEAP"])
        self.assertIn("CH-BL-002", [f["rule"] for f in report["findings"]])
        self.assertEqual(code, 1)

    def test_the_same_body_at_a_different_object_id_is_a_delete_and_add(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",), records=[(0x01000800, "Thing")]))
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",), records=[(0x01000900, "Thing")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        entry = report["diff"]["records"]["TestMod.esp"]
        self.assertNotIn("renumbered", entry)
        self.assertEqual(entry["removed"], ["01000800:WEAP"])
        self.assertEqual(entry["new"], ["01000900:WEAP"])

    def test_a_manifest_without_records_says_what_it_cannot_check(self):
        path = os.path.join(self.tmp, "norec.json")
        code, out = run_cli(["manifest", self.pkg, "-o", path, "--no-records"])
        self.assertEqual(code, 0)
        self.assertIn("no record fingerprints", out)
        code, report, _ = self.verify("--baseline", path)
        self.assertIn("CH-BL-002", [n["rule"] for n in report["not_checked"]])

    def test_a_new_record_is_in_scope_and_a_removed_one_is_listed(self):
        self.esl()
        baseline = self.manifest()
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            masters=(), flags=0x200, records=[(0x001234, "WideOne"), (0x001235, "BrandNew")]))
        code, report, _ = self.verify("--baseline", baseline, "--fail-on", "major")
        self.assertEqual(report["diff"]["records"]["TestMod.esp"]["new"], ["00001235:WEAP"])
        self.assertEqual(report["diff"]["records"]["TestMod.esp"]["removed"], ["00000005:WEAP"])


class SpriggitLines(unittest.TestCase):
    """The line layer's parsing, tested on the shape Spriggit 0.41.0 actually wrote."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-spriggit-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_index_dir_reads_one_yaml_per_record(self):
        from codehair import spriggit
        os.makedirs(os.path.join(self.tmp, "Perks"))
        with open(os.path.join(self.tmp, "Perks", "_SK_KnockPerk - 001828_Mod.esp.yaml"), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write("FormKey: 001828:Mod.esp\nEditorID: _SK_KnockPerk\nName:\n  Value: Knock\n")
        with open(os.path.join(self.tmp, "RecordData.yaml"), "w", encoding="utf-8") as f:
            f.write("ModKey: Mod.esp\n")
        index = spriggit.index_dir(self.tmp)
        self.assertEqual(list(index), [0x1828])
        self.assertEqual(index[0x1828]["line"], 1)
        self.assertEqual(index[0x1828]["file"], "Perks/_SK_KnockPerk - 001828_Mod.esp.yaml")

    def test_lookup_matches_a_short_form_only_when_unique(self):
        from codehair import spriggit
        entry = {"file": "x.yaml", "line": 1, "fields": {}}
        # An override's key carries a master index; Spriggit writes the record's own short FormID.
        self.assertIs(spriggit.lookup({0x1828: entry}, "03001828:PERK"), entry)
        self.assertIsNone(spriggit.lookup({0x1828: entry}, "03999999:PERK"))
        # 0x001828 and 0x1001828 share their low 24 bits, so a short-form match is ambiguous.
        two = {0x1828: entry, 0x1001828: entry}
        self.assertIsNone(spriggit.lookup(two, "03001828:PERK"), "ambiguous low 24 bits")

    def test_the_tool_is_detected(self):
        from codehair import spriggit
        exe, reason = spriggit.available()
        if exe:
            self.assertTrue(exe)
        else:
            self.assertIn("spriggit", reason)


class AnnotateStubbed(unittest.TestCase):
    """annotate() end to end with the serialize step stubbed: the line path runs without Spriggit."""

    class Ctx:
        def __init__(self):
            self.package = None
            self.cfg = {}
            self._cache = {}

        def cache(self, key, build):
            if key not in self._cache:
                self._cache[key] = build()
            return self._cache[key]

    def setUp(self):
        from codehair import spriggit
        self.spriggit = spriggit
        self.index = {0x1828: {"file": "Perks/_SK - 001828_Mod.esp.yaml", "line": 1}}
        self.calls = []
        self._real = spriggit.serialize
        self.failure = None

        def fake(package, path, cfg, workdir):
            self.calls.append(path)
            return self.failure if self.failure else (self.index, "")

        spriggit.serialize = fake

    def tearDown(self):
        self.spriggit.serialize = self._real

    def finding(self, records=("03001828:PERK",), path="Mod.esp"):
        from codehair.model import Finding
        return Finding("CH-PLG-003", "major", "title", "detail", path, "MEASURED", records=records)

    def test_a_record_finding_gets_its_yaml_line(self):
        out, warnings = self.spriggit.annotate(self.Ctx(), [self.finding()])
        self.assertEqual(out[0].line, 1)
        self.assertEqual(warnings, [])
        self.assertEqual(self.calls, ["Mod.esp"])

    def test_one_serialization_per_plugin(self):
        self.spriggit.annotate(self.Ctx(), [self.finding(), self.finding()])
        self.assertEqual(self.calls, ["Mod.esp"])

    def test_a_finding_without_records_or_not_on_a_plugin_is_left_alone(self):
        from codehair.model import Finding
        plain = Finding("CH-PKG-004", "minor", "t", "d", "Mod.esp", "MEASURED")
        script = self.finding(path="Scripts/X.pex")
        out, _ = self.spriggit.annotate(self.Ctx(), [plain, script])
        self.assertEqual([f.line for f in out], [0, 0])
        self.assertEqual(self.calls, [])

    def test_a_failed_serialization_warns_and_keeps_the_finding(self):
        self.failure = (None, "nope")
        out, warnings = self.spriggit.annotate(self.Ctx(), [self.finding()])
        self.assertEqual(out[0].line, 0)
        self.assertEqual(warnings, ["Mod.esp: nope"])

    def test_a_record_absent_from_the_yaml_is_reported(self):
        out, warnings = self.spriggit.annotate(self.Ctx(), [self.finding(records=("03009999:PERK",))])
        self.assertEqual(out[0].line, 0)
        self.assertIn("no YAML for record 03009999:PERK", warnings[0])


class NestedInstallerXml(Fixture):
    def test_version_claim_reads_only_the_installer_info_xml(self):
        # Root claim is 1.0.0; a build tree claims 0.1. Only the installer's claim is the mod's.
        fixtures.write(self.pkg, "source/Mod/installer/fomod/Info.xml",
                       fixtures.INFO_XML.replace(b"1.0.0", b"0.1"))
        code, report, _ = self.verify("--expect-version", "1.0.0", "--fail-on", "minor")
        self.assertEqual(code, 0, report["findings"])
        self.assertNotIn("CH-CLM-001", [f["rule"] for f in report["findings"]])


if __name__ == "__main__":
    unittest.main()


class HeaderAndLightPlugins(Fixture):
    """CH-PLG-006 (header version), CH-PLG-007 (light Next Object ID), CH-PLG-008 (light candidates)."""

    def rules(self, report):
        return {f["rule"]: f["severity"] for f in report["findings"]}

    def put(self, name="TestMod.esp", **kw):
        fixtures.write(self.pkg, name, fixtures.plugin(**kw))
        return self.verify()[1]

    def test_header_below_1_7_is_major(self):
        for version in (0.85, 0.94):
            report = self.put(flags=0x200, version=version, records=[(0x02000800, "A")])
            self.assertEqual(self.rules(report).get("CH-PLG-006"), "major", version)

    def test_header_1_7_and_1_71_are_clean(self):
        for version in (1.7, 1.71):
            report = self.put(flags=0x200, version=version, records=[(0x02000800, "A")])
            self.assertNotIn("CH-PLG-006", self.rules(report), version)

    def test_le_header_does_not_get_se_conversion_advice(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(version=0.94))
        self.assertNotIn("CH-PLG-006", self.rules(self.verify("--target", "le")[1]))
        self.assertIn("CH-PLG-006", self.rules(self.verify("--target", "se")[1]))

    def test_header_finding_names_the_value_and_the_fix(self):
        report = self.put(flags=0x200, version=0.85, records=[(0x02000800, "A")])
        finding = [f for f in report["findings"] if f["rule"] == "CH-PLG-006"][0]
        self.assertIn("0.85", finding["title"])
        self.assertIn("Stats.Version", finding["detail"])

    def test_esl_named_file_without_the_flag_is_checked_as_light(self):
        # The game forces a .esl file light whatever its header says.
        fixtures.remove(self.pkg, "TestMod.esp")
        report = self.put("TestMod.esl", records=[(0x02001234, "Wide")])
        self.assertEqual(self.rules(report).get("CH-PLG-003"), "major")

    def test_light_next_object_id_above_fff_is_minor(self):
        report = self.put(flags=0x200, next_id=0x1000, records=[(0x02000800, "A")])
        self.assertEqual(self.rules(report).get("CH-PLG-007"), "minor")
        finding = [f for f in report["findings"] if f["rule"] == "CH-PLG-007"][0]
        self.assertIn("set to 801", finding["detail"])          # highest own id 800 -> next 801

    def test_next_object_id_in_range_or_on_a_normal_plugin_is_not_flagged(self):
        report = self.put(flags=0x200, next_id=0xFFF, records=[(0x02000800, "A")])
        self.assertNotIn("CH-PLG-007", self.rules(report))
        report = self.put(next_id=0x1234, records=[(0x02000800, "A")])      # not light: any id is fine
        self.assertNotIn("CH-PLG-007", self.rules(report))

    def test_candidate_with_ids_already_in_range_needs_only_the_flag(self):
        report = self.put(records=[(0x02000800, "A"), (0x02000900, "B")])
        self.assertEqual(self.rules(report).get("CH-PLG-008"), "info")
        finding = [f for f in report["findings"] if f["rule"] == "CH-PLG-008"][0]
        self.assertIn("as it is", finding["title"])

    def test_candidate_with_wide_ids_needs_compacting(self):
        report = self.put(records=[(0x02001234, "A"), (0x0200A000, "B")])
        finding = [f for f in report["findings"] if f["rule"] == "CH-PLG-008"][0]
        self.assertIn("compacting", finding["title"])

    def test_candidate_with_no_own_records_needs_no_renumbering(self):
        report = self.put(records=[(0x00012345, "Override")])        # index 0 = Skyrim.esm: an override
        finding = [f for f in report["findings"] if f["rule"] == "CH-PLG-008"][0]
        self.assertIn("no records of its own", finding["title"])

    def test_plugin_with_more_than_2048_own_records_is_not_a_candidate(self):
        records = [(0x02000000 + i, "R{}".format(i)) for i in range(2049)]
        report = self.put(records=records)
        self.assertNotIn("CH-PLG-008", self.rules(report))

    def test_light_plugin_and_vr_target_are_not_candidates(self):
        report = self.put(flags=0x200, records=[(0x02000800, "A")])
        self.assertNotIn("CH-PLG-008", self.rules(report))
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(records=[(0x02000800, "A")]))
        report = self.verify("--target", "vr")[1]
        self.assertNotIn("CH-PLG-008", self.rules(report))

    def test_candidate_names_a_plugin_in_the_package_that_depends_on_it(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(records=[(0x02000800, "A")]))
        fixtures.write(self.pkg, "Addon.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm", "TestMod.esp"), flags=0x200,
            records=[(0x03000800, "B")]))
        report = self.verify()[1]
        finding = [f for f in report["findings"]
                   if f["rule"] == "CH-PLG-008" and f["file"].endswith("TestMod.esp")][0]
        self.assertIn("Addon.esp", finding["detail"])


class StandardChecks(Fixture):
    """0.8.0: CH-PLG-009..012, CH-PKG-013..016, CH-NIF-003, CH-BL-003/004."""

    def rules(self, report):
        return {f["rule"]: f["severity"] for f in report["findings"]}

    def put(self, name, data, *extra):
        fixtures.write(self.pkg, name, data)
        return self.verify(*extra)[1]

    def manifest(self):
        path = os.path.join(self.tmp, "SHIPPED-MANIFEST.json")
        self.assertEqual(run_cli(["manifest", self.pkg, "-o", path, "--version", "1.0"])[0], 0)
        return path

    # ---- plugins
    def test_next_object_id_at_or_below_the_highest_own_id(self):
        report = self.put("TestMod.esp", fixtures.plugin(
            flags=0x200, next_id=0x800, records=[(0x02000800, "A")]))
        self.assertEqual(self.rules(report).get("CH-PLG-009"), "minor")
        report = self.put("TestMod.esp", fixtures.plugin(
            flags=0x200, next_id=0x801, records=[(0x02000800, "A")]))
        self.assertNotIn("CH-PLG-009", self.rules(report))

    def test_esm_with_a_non_esm_master_in_the_package(self):
        fixtures.write(self.pkg, "Base.esp", fixtures.plugin(records=[(0x02000800, "Base")]))
        report = self.put("Addon.esm", fixtures.plugin(
            masters=("Skyrim.esm", "Base.esp"), flags=0x1, records=[(0x03000800, "Addon")]))
        self.assertEqual(self.rules(report).get("CH-PLG-010"), "major")
        # an ESP on an ESP is fine; an ESM on an ESM is fine
        fixtures.write(self.pkg, "Base.esp", fixtures.plugin(flags=0x1, records=[(0x02000800, "Base")]))
        report = self.verify()[1]
        self.assertNotIn("CH-PLG-010", self.rules(report))

    def test_deleted_placed_reference(self):
        report = self.put("TestMod.esp", fixtures.plugin(
            flags=0x200, records=[(0x02000800, "A")], deleted=[0x00012345, 0x00012346]))
        finding = [f for f in report["findings"] if f["rule"] == "CH-PLG-011"][0]
        self.assertEqual(finding["severity"], "minor")
        self.assertIn("2 deleted", finding["title"])

    def test_localized_plugin_needs_string_tables(self):
        data = fixtures.plugin(flags=0x200 | 0x80, records=[(0x02000800, "A")])
        report = self.put("TestMod.esp", data)
        self.assertEqual(self.rules(report).get("CH-PLG-012"), "major")
        fixtures.write(self.pkg, "Strings/TestMod_English.STRINGS", b"\0" * 8)
        self.assertNotIn("CH-PLG-012", self.rules(self.verify()[1]))

    def test_localized_plugin_with_an_archive_is_a_note_not_a_finding(self):
        fixtures.write(self.pkg, "TestMod.bsa", fixtures.bsa())
        report = self.put("TestMod.esp", fixtures.plugin(flags=0x200 | 0x80, records=[(0x02000800, "A")]))
        self.assertNotIn("CH-PLG-012", self.rules(report))
        self.assertIn("CH-PLG-012", [n["rule"] for n in report["not_checked"]])

    # ---- archives and names
    def test_bsa_version_and_size(self):
        report = self.put("TestMod.bsa", fixtures.bsa(version=104))
        self.assertEqual(self.rules(report).get("CH-PKG-013"), "major")
        report = self.put("TestMod.bsa", fixtures.bsa(version=105))
        self.assertNotIn("CH-PKG-013", self.rules(report))
        report = self.put("TestMod.bsa", b"NOPE" + b"\0" * 60)
        self.assertEqual(self.rules(report).get("CH-PKG-013"), "major")

    def test_bsa_format_matches_the_target(self):
        for version in (104, 105):
            fixtures.write(self.pkg, "TestMod.bsa", fixtures.bsa(version=version))
            report = self.verify("--target", "le")[1]
            self.assertEqual("CH-PKG-013" in self.rules(report), version != 104, version)

    def test_bsa_named_after_its_plugin_or_not(self):
        for ok in ("TestMod.bsa", "TestMod - Textures.bsa"):
            report = self.put(ok, fixtures.bsa())
            self.assertNotIn("CH-PKG-014", self.rules(report), ok)
        report = self.put("Elsewhere.bsa", fixtures.bsa())
        self.assertEqual(self.rules(report).get("CH-PKG-014"), "minor")

    def test_windows_illegal_and_long_paths(self):
        out = os.path.join(self.tmp, "illegal.zip")
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("TestMod.esp", fixtures.plugin(flags=0x200, records=[(0x02000800, "A")]))
            z.writestr("textures/aux.dds", b"DDS ")
            z.writestr("meshes/" + "d" * 210 + ".nif", fixtures.NIF)
            z.writestr("readme.txt", b"x")
            z.writestr("License.txt", b"x")
        report = os.path.join(self.tmp, "r.json")
        run_cli(["verify", out, "--json", report, "-q"])
        with open(report, encoding="utf-8") as fh:
            findings = [f for f in json.load(fh)["findings"] if f["rule"] == "CH-PKG-015"]
        self.assertEqual(sorted(f["severity"] for f in findings), ["major", "minor"])

    def test_zip_entry_compression(self):
        out = os.path.join(self.tmp, "bz.zip")
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("TestMod.esp", fixtures.plugin(flags=0x200, records=[(0x02000800, "A")]),
                       compress_type=zipfile.ZIP_BZIP2)
            z.writestr("readme.txt", b"x")
            z.writestr("License.txt", b"x")
        report = os.path.join(self.tmp, "r.json")
        run_cli(["verify", out, "--json", report, "-q"])
        with open(report, encoding="utf-8") as fh:
            findings = [f for f in json.load(fh)["findings"] if f["rule"] == "CH-PKG-016"]
        self.assertEqual([f["severity"] for f in findings], ["minor"])

    # ---- meshes
    def test_oldrim_meshes_are_one_minor_finding_and_an_se_mesh_is_not(self):
        fixtures.write(self.pkg, "meshes/old2.nif", fixtures.nif(bs_version=83))
        report = self.put("meshes/old.nif", fixtures.nif(bs_version=83))
        found = [f for f in report["findings"] if f["rule"] == "CH-NIF-003"]
        self.assertEqual(len(found), 1, "one finding for the format, not one per file")
        self.assertEqual(found[0]["severity"], "minor")
        self.assertIn("2 mesh(es)", found[0]["title"])
        self.assertIn("Oldrim", found[0]["detail"])
        fixtures.remove(self.pkg, "meshes/old.nif")
        fixtures.remove(self.pkg, "meshes/old2.nif")
        self.assertNotIn("CH-NIF-003", self.rules(self.verify()[1]))

    def test_another_games_mesh_is_major(self):
        report = self.put("meshes/fo4.nif", fixtures.nif(bs_version=130))
        self.assertEqual(self.rules(report).get("CH-NIF-003"), "major")

    # ---- baseline save compatibility
    def test_master_removed_or_reordered_is_major_and_a_new_master_is_minor(self):
        baseline = self.manifest()
        report = self.put("TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm",), flags=0x200, records=[(0x01000800, "TestSword")]), "--baseline", baseline)
        self.assertEqual(self.rules(report).get("CH-BL-003"), "major")           # Update.esm removed
        report = self.put("TestMod.esp", fixtures.plugin(
            masters=("Update.esm", "Skyrim.esm"), flags=0x200, records=[(0x02000800, "TestSword")]),
            "--baseline", baseline)
        self.assertEqual(self.rules(report).get("CH-BL-003"), "major")           # reordered
        report = self.put("TestMod.esp", fixtures.plugin(
            masters=("Skyrim.esm", "Update.esm", "Dawnguard.esm"), flags=0x200,
            records=[(0x03000800, "TestSword")]), "--baseline", baseline)
        self.assertEqual(self.rules(report).get("CH-BL-003"), "minor")           # appended

    def test_toggling_the_light_flag_is_major(self):
        baseline = self.manifest()
        report = self.put("TestMod.esp", fixtures.plugin(records=[(0x02000800, "TestSword")]),
                          "--baseline", baseline)
        finding = [f for f in report["findings"] if f["rule"] == "CH-BL-004"][0]
        self.assertEqual(finding["severity"], "major")
        self.assertIn("light", finding["title"])

    def test_an_old_baseline_without_flags_is_a_note(self):
        baseline = self.manifest()
        with open(baseline, encoding="utf-8") as fh:
            data = json.load(fh)
        for meta in data["plugins"].values():
            meta.pop("flags")
        with open(baseline, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        report = self.verify("--baseline", baseline)[1]
        self.assertNotIn("CH-BL-004", self.rules(report))
        self.assertIn("CH-BL-004", [n["rule"] for n in report["not_checked"]])


class PapyrusCommand(Fixture):
    """0.9.0: `codehair papyrus`, verify --suppress, verify --only."""

    def test_papyrus_command_runs_the_engine_self_test(self):
        import subprocess
        run = subprocess.run([sys.executable, "-B", "-m", "codehair", "papyrus", "--self-test"],
                             cwd=ROOT, capture_output=True, text=True, timeout=300)
        # 2 = the real-mod fixtures are not installed on this machine: the engine's own "not a clean result"
        self.assertIn(run.returncode, (0, 2), run.stdout[-600:] + run.stderr[-300:])
        self.assertNotIn("FAIL ", run.stdout)
        self.assertIn("PASS  suppression", run.stdout)
        self.assertIn("PASS  baseline diff", run.stdout)

    def test_papyrus_help_is_the_engines_help_and_lists_the_survey_options(self):
        import subprocess
        run = subprocess.run([sys.executable, "-B", "-m", "codehair", "papyrus", "--help"],
                             cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0)
        for option in ("--profile", "--limit", "--suppress", "--write-suppress", "--baseline", "--only-new"):
            self.assertIn(option, run.stdout)

    def test_papyrus_command_is_listed_in_the_main_help(self):
        import subprocess
        run = subprocess.run([sys.executable, "-B", "-m", "codehair", "--help"],
                             cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertIn("papyrus", run.stdout)

    def test_suppress_file_reaches_the_finder(self):
        from codehair.checks import papyrus
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            raise OSError("no finder in this test")

        real = papyrus.subprocess.run
        papyrus.subprocess.run = fake_run
        try:
            self.verify("--suppress", os.path.join(self.tmp, "accepted.json"))
        finally:
            papyrus.subprocess.run = real
        self.assertTrue(seen, "the finder was not started")
        cmd = seen[0]
        self.assertEqual(cmd[cmd.index("--suppress") + 1], os.path.join(self.tmp, "accepted.json"))

    def test_suppress_must_be_a_path_in_the_config(self):
        cfg = os.path.join(self.tmp, "codehair.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            fh.write('{"papyrus_suppress": 5}')
        code, out = run_cli(["verify", self.pkg, "--config", cfg, "-q"])
        self.assertEqual(code, 2)

    def test_only_limits_the_rules_that_run(self):
        fixtures.write(self.pkg, "TestMod.esp", fixtures.plugin(
            flags=0x200, version=0.85, records=[(0x02000800, "A")]))
        fixtures.remove(self.pkg, "readme.txt")
        code, report, _ = self.verify("--only", "CH-PLG")
        rules_hit = {f["rule"] for f in report["findings"]}
        self.assertIn("CH-PLG-006", rules_hit)
        self.assertTrue(all(r.startswith("CH-PLG") for r in rules_hit), rules_hit)
        self.assertLess(report["rules_run"], 20)
        # a full id works too, and a baseline still compares bytes with --only
        code, report, _ = self.verify("--only", "CH-PLG-006,CH-PKG-009")
        self.assertEqual({f["rule"] for f in report["findings"]}, {"CH-PLG-006", "CH-PKG-009"})
