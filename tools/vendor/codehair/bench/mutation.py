"""The mutation gate: every rule must be able to fail.

For each Tier 0 rule, take a copy of the clean fixture, break exactly the thing that rule exists to
catch, and require that rule's id to appear. A rule with no case here is reported as UNCOVERED and
fails the gate -- a check nobody has seen go red is decoration.

The clean baseline runs first. If it is not green, no mutation result means anything.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from bench import fixtures  # noqa: E402
from codehair import config, inventory  # noqa: E402
from codehair.checks import Context, run_all  # noqa: E402
from codehair.checks import baseline as baseline_mod  # noqa: E402
from codehair.rules import RULES  # noqa: E402


def _zip(root, extra=None):
    """The package as a zip plus extra entries. A case-only collision and a `..` path can exist in
    an archive but never on an NTFS folder, where the two names are one file."""
    out = root + ".zip"
    with zipfile.ZipFile(out, "w") as z:
        for base, _, files in os.walk(root):
            for name in files:
                full = os.path.join(base, name)
                z.write(full, os.path.relpath(full, root).replace(os.sep, "/"))
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return out


def _zip_with_escape(root):
    return {"package": _zip(root, {"../escape.txt": b"x"})}


def _m_pkg001(root):
    return _zip_with_escape(root)


def _m_pkg002(root):
    return {"package": _zip(root, {"Textures/Test.DDS": b"DDS " + b"\0" * 8})}


def _m_pkg003(root):
    fixtures.write(root, "Source/main.cpp", b"int main(){return 0;}")


def _m_pkg004(root):
    fixtures.write(root, ".DS_Store", b"\0" * 8)


def _m_pkg005(root):
    xml = fixtures.MODULE_XML.replace(b"options\\optional.esp", b"options\\missing.esp")
    fixtures.write(root, "fomod/ModuleConfig.xml", xml)


def _m_pkg006(root):
    xml = fixtures.MODULE_XML.replace(b'destination=""', b'destination="..\\..\\evil"')
    fixtures.write(root, "fomod/ModuleConfig.xml", xml)


def _m_pkg007(root):
    empty = os.path.join(os.path.dirname(root), "empty")
    os.makedirs(empty, exist_ok=True)
    return {"package": empty}


def _m_pkg008(root):
    fixtures.write(root, "fomod/ModuleConfig.xml", b"<config><unclosed>")


def _m_pkg017(root):
    # the Missives 2026 0.5.7 shape: conditionFlags before description, which Vortex refuses
    xml = fixtures.MODULE_XML.replace(
        b"<description>core</description>",
        b'<conditionFlags><flag name="a">1</flag></conditionFlags><description>core</description>')
    fixtures.write(root, "fomod/ModuleConfig.xml", xml)


def _m_pkg018(root):
    xml = fixtures.MODULE_XML.replace(
        b"</installStep>", b'<visible><flagDependency flag="ghost" value="On"/></visible></installStep>', 1)
    # <visible> must come first in an installStep, so put it there
    xml = fixtures.MODULE_XML.replace(
        b'<installStep name="Main">',
        b'<installStep name="Main"><visible><flagDependency flag="ghost" value="On"/></visible>')
    fixtures.write(root, "fomod/ModuleConfig.xml", xml)


def _m_pkg009(root):
    fixtures.remove(root, "readme.txt")
    fixtures.remove(root, "License.txt")
    return {}


def _m_pkg011(root):
    fixtures.write(root, "DevOnly.esp", fixtures.plugin(records=[(0x02000A00, "Dev")]))
    return {"cfg": {"private_plugins": ["devonly.esp"]}}


def _m_pkg012(root):
    fixtures.write(root, "SKSE/Plugins/Test.pdb", b"\0" * 8)


def _m_plg001(root):
    fixtures.write(root, "TestMod.esp", b"NOTATES4" + b"\0" * 32)


def _m_plg002(root):
    fixtures.write(root, "TestMod.esp",
                   fixtures.plugin(masters=("Skyrim.esm", "UnknownMod.esp"),
                                   records=[(0x02000800, "TestSword")]))


def _m_plg003(root):
    fixtures.write(root, "TestMod.esp",
                   fixtures.plugin(flags=0x200, records=[(0x02001234, "BadRange")]))


def _m_plg004(root):
    fixtures.write(root, "TestMod.esp",
                   fixtures.plugin(records=[(0x02000800, "A"), (0x02000800, "B")]))


def _m_plg005(root):
    # Below 0x800 is legal in the 12-bit space (measured on shipped ESLs), so only info.
    fixtures.write(root, "TestMod.esp",
                   fixtures.plugin(flags=0x200, records=[(0x02000001, "LowId")]))


def _m_plg006(root):
    fixtures.write(root, "TestMod.esp",
                   fixtures.plugin(flags=0x200, version=0.85, records=[(0x02000800, "OldHeader")]))


def _m_plg007(root):
    # Records are all valid; only the header's next id is out of the light range.
    fixtures.write(root, "TestMod.esp",
                   fixtures.plugin(flags=0x200, next_id=0x1234, records=[(0x02000800, "Fine")]))


def _m_plg008(root):
    # The same plugin without the light flag: it fits, so it is a candidate.
    fixtures.write(root, "TestMod.esp", fixtures.plugin(records=[(0x02000800, "Candidate")]))


def _m_plg009(root):
    fixtures.write(root, "TestMod.esp", fixtures.plugin(
        flags=0x200, next_id=0x800, records=[(0x02000800, "Collides")]))


def _m_plg010(root):
    fixtures.write(root, "Base.esp", fixtures.plugin(records=[(0x02000800, "Base")]))
    fixtures.write(root, "Addon.esm", fixtures.plugin(
        masters=("Skyrim.esm", "Base.esp"), flags=0x1, records=[(0x03000800, "Addon")]))


def _m_plg011(root):
    fixtures.write(root, "TestMod.esp", fixtures.plugin(
        flags=0x200, records=[(0x02000800, "A")], deleted=[0x00012345]))


def _m_plg012(root):
    fixtures.write(root, "TestMod.esp", fixtures.plugin(flags=0x200 | 0x80, records=[(0x02000800, "A")]))


def _m_pkg013(root):
    fixtures.write(root, "TestMod.bsa", fixtures.bsa(version=104))


def _m_pkg014(root):
    fixtures.write(root, "Elsewhere.bsa", fixtures.bsa())


def _m_pkg015(root):
    # aux.dds cannot exist on an NTFS folder, only as an archive entry
    return {"package": _zip(root, {"textures/aux.dds": b"DDS "})}


def _m_pkg016(root):
    out = root + ".zip"
    with zipfile.ZipFile(out, "w") as z:
        for base, _, files in os.walk(root):
            for name in files:
                full = os.path.join(base, name)
                z.write(full, os.path.relpath(full, root).replace(os.sep, "/"))
        z.writestr("extra.txt", b"x" * 100, compress_type=zipfile.ZIP_BZIP2)
    return {"package": out}


def _m_nif003(root):
    fixtures.write(root, "meshes/test.nif", fixtures.nif(bs_version=83))


def _m_scr001(root):
    fixtures.remove(root, "Scripts/TestScript.pex")


def _m_scr002(root):
    fixtures.remove(root, "Scripts/Source/TestScript.psc")


def _m_scr003(root):
    fixtures.write(root, "Scripts/TestScript.pex", b"garbage!")


def _m_scr004(root):
    # No real compiled script ships in the fixture, so the decompiler is replaced by one that reports a
    # function the source does not declare: the comparison itself is what is under test.
    return {"decompiler": lambda exe, pex, out: "Scriptname TestScript\nFunction OnlyInTheCompiledScript()\nEndFunction\n",
            "cfg": {"champollion": sys.executable}}


# ---- Papyrus / plugin-binding rules (CH-PAP-*): real scripts and real VMAD bytes, run through the vendored finder.

def _psc(root, name, body, parent="Form"):
    head = "Scriptname {}{}".format(name, " extends " + parent if parent else "")
    fixtures.write(root, "Scripts/Source/{}.psc".format(name), "{}\n\n{}\n".format(head, body).encode("ascii"))


def _bind(root, script, props, extra=()):
    """Replace TestMod.esp with one that attaches `script` (with `props` = [(name, formid)]) to a record."""
    fixtures.write(root, "TestMod.esp", fixtures.plugin(
        records=[(0x02000800, "TestSword", fixtures.vmad([(script, list(props))] + list(extra)))]))


def _m_pap001(root):
    _psc(root, "PapUnbound", "Form property Chest auto\n\nfunction Use()\n    Debug.Trace(\"x\")\nendFunction")
    _bind(root, "PapUnbound", [("Chest", 0)])


def _m_pap002(root):
    # Use() is called from an event, so the unguarded call is reachable (a function nothing calls is only REVIEW).
    _psc(root, "PapUnguarded", "Form property Chest auto\n\nEvent OnInit()\n    Use()\nEndEvent\n\n"
                               "function Use()\n    Debug.Trace(Chest.GetName())\nendFunction")
    _bind(root, "PapUnguarded", [("Chest", 0)])


def _m_pap003(root):
    # No `extends`: A3 only speaks when the WHOLE extends chain is shipped, and a base type is not.
    _psc(root, "PapStale", "Form property Real auto\n\nfunction Use()\n    Debug.Trace(\"x\")\nendFunction", parent=None)
    _bind(root, "PapStale", [("Real", 0x02000800), ("Ghost", 0x02000800)])


def _m_pap004(root):
    _psc(root, "PapSoft", "Form function Fetch()\n    return Game.GetFormFromFile(0x800, \"SomeOtherMod.esp\")\nendFunction")


def _m_pap005(root):
    _psc(root, "PapWait", "bool flag = true\n\nfunction WaitForFlag()\n    int i = 0\n    while flag && i < 50\n"
                          "        Utility.Wait(0.1)\n        i += 1\n    endWhile\n    Debug.Trace(\"carried on\")\nendFunction")


def _m_pap006(root):
    _psc(root, "PapTight", "bool busy = false\n\nfunction Tight()\n    while busy\n    endWhile\nendFunction")


def _m_pap007(root):
    _psc(root, "PapTimer", "Event OnInit()\n    RegisterForSingleUpdate(5.0)\nEndEvent")


def _m_pap008(root):
    _psc(root, "PapStore", "function Remember()\n    StorageUtil.SetIntValue(none, \"PapKey\", 1)\nendFunction")


def _logged(root, line):
    log = os.path.join(os.path.dirname(root), "Papyrus.0.log")
    with open(log, "w", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")
    return {"papyrus_log": log}


def _m_pap009(root):
    _psc(root, "PapLogged", "Form property NeverBound auto\n\nfunction Use()\n    Debug.Trace(\"x\")\nendFunction")
    return _logged(root, "[12/03/2026 - 10:00:00AM] error: Property NeverBound on script PapLogged attached to  "
                         "(05001234) cannot be bound because <nullptr form> (05001299) is not the right type")


def _m_pap010(root):
    _psc(root, "PapSoft", "Form function Fetch()\n    return Game.GetFormFromFile(0x800, \"SomeOtherMod.esp\")\nendFunction")
    return _logged(root, "[12/03/2026 - 10:00:00AM] error: File \"SomeOtherMod.esp\" does not exist or is not "
                         "currently loaded.")


# ---- secrets: the "keys" are assembled at run time so this file holds no string a secret scanner would flag.

def fake_github_token():
    return "gh" + "p_" + "aB3dE5gH7jK9" * 3


def _m_sec001(root):
    fixtures.write(root, "config.ini", ("[Net]\nuser=me\ntoken=" + fake_github_token() + "\n").encode("ascii"))


def _m_sec002(root):
    fixtures.write(root, ".env", b"MODE=release\n")


def _m_sec003(root):
    fixtures.write(root, "readme.txt", b"Built in C:\\Users\\RealPerson\\Desktop\\build\r\n")


def _m_nif001(root):
    fixtures.write(root, "meshes/test.nif", fixtures.NIF + b"\x0aPreWEAPON" + b"\0" * 4)
    return {"cfg": {"target": "vr"}}


def _m_nif002(root):
    fixtures.write(root, "meshes/test.nif", b"NOT A NIF AT ALL")


def _m_clm001(root):
    return {"expect_version": "9.9.9"}


def _m_clm002(root):
    fixtures.write(root, "fomod/Info.xml",
                   b'<?xml version="1.0"?>\n<fomod><Name>Test Mod</Name></fomod>\n')
    return {"expect_version": "1.0.0"}


def _m_bl001(root):
    def with_extra_entry(package):
        data = baseline_mod.build_manifest(package)
        data["files"]["textures/gone.dds"] = {"sha256": "0" * 64, "size": 1}
        return data

    return {"baseline": with_extra_entry}


def _m_bl002(root):
    def with_removed_record(package):
        data = baseline_mod.build_manifest(package)
        data["plugins"]["TestMod.esp"]["records"].append("00009999:WEAP:" + "0" * 12)
        return data

    return {"baseline": with_removed_record}


def _m_bl003(root):
    def with_removed_master(package):
        data = baseline_mod.build_manifest(package)
        data["plugins"]["TestMod.esp"]["masters"].append("Gone.esm")
        return data

    return {"baseline": with_removed_master}


def _m_bl004(root):
    def with_other_flags(package):
        data = baseline_mod.build_manifest(package)
        data["plugins"]["TestMod.esp"]["flags"] = 0          # it was a full plugin; it is light now
        return data

    return {"baseline": with_other_flags}


CASES = {
    "CH-PKG-001": _m_pkg001, "CH-PKG-002": _m_pkg002, "CH-PKG-003": _m_pkg003,
    "CH-PKG-004": _m_pkg004, "CH-PKG-005": _m_pkg005, "CH-PKG-006": _m_pkg006,
    "CH-PKG-007": _m_pkg007, "CH-PKG-008": _m_pkg008, "CH-PKG-009": _m_pkg009,
    "CH-PKG-011": _m_pkg011, "CH-PKG-012": _m_pkg012,
    "CH-PKG-017": _m_pkg017, "CH-PKG-018": _m_pkg018,
    "CH-PLG-001": _m_plg001, "CH-PLG-002": _m_plg002, "CH-PLG-003": _m_plg003,
    "CH-PLG-004": _m_plg004, "CH-PLG-005": _m_plg005,
    "CH-PLG-006": _m_plg006, "CH-PLG-007": _m_plg007, "CH-PLG-008": _m_plg008,
    "CH-PLG-009": _m_plg009, "CH-PLG-010": _m_plg010, "CH-PLG-011": _m_plg011, "CH-PLG-012": _m_plg012,
    "CH-PKG-013": _m_pkg013, "CH-PKG-014": _m_pkg014, "CH-PKG-015": _m_pkg015, "CH-PKG-016": _m_pkg016,
    "CH-NIF-003": _m_nif003, "CH-BL-003": _m_bl003, "CH-BL-004": _m_bl004,
    "CH-SCR-001": _m_scr001, "CH-SCR-002": _m_scr002, "CH-SCR-003": _m_scr003,
    "CH-SCR-004": _m_scr004,
    "CH-SEC-001": _m_sec001, "CH-SEC-002": _m_sec002, "CH-SEC-003": _m_sec003,
    "CH-PAP-001": _m_pap001, "CH-PAP-002": _m_pap002, "CH-PAP-003": _m_pap003, "CH-PAP-004": _m_pap004,
    "CH-PAP-005": _m_pap005, "CH-PAP-006": _m_pap006, "CH-PAP-007": _m_pap007, "CH-PAP-008": _m_pap008,
    "CH-PAP-009": _m_pap009, "CH-PAP-010": _m_pap010,
    "CH-NIF-001": _m_nif001, "CH-NIF-002": _m_nif002,
    "CH-CLM-001": _m_clm001, "CH-CLM-002": _m_clm002,
    "CH-BL-001": _m_bl001, "CH-BL-002": _m_bl002,
}

# Rules whose expected outcome is a "could not check" Note, not a finding.
NOTE_RULES = set()


def _run(path, cfg_overrides=None, expect_version=None, baseline=None, papyrus_log=None, decompiler=None):
    from codehair.checks import papyrus
    package = inventory.open_package(path)
    overrides = dict(cfg_overrides or {})
    cfg = config.load(None, {"target": overrides.get("target"), "private_plugins": overrides.get("private_plugins"),
                             "champollion": overrides.get("champollion")})
    real = papyrus._decompile
    if decompiler is not None:
        papyrus._decompile = decompiler
    try:
        findings, notes, _ = run_all(Context(package, cfg, baseline, {"expect_version": expect_version,
                                                                      "papyrus_log": papyrus_log}))
    finally:
        papyrus._decompile = real
    return findings, notes


def run(verbose=False):
    base = tempfile.mkdtemp(prefix="codehair-mut-")
    clean = fixtures.build_clean(os.path.join(base, "clean"))
    green, green_notes = _run(clean)
    problems = []
    if green:
        problems.append("BASELINE: the clean fixture is not green ({} finding(s): {})".format(
            len(green), ", ".join(sorted({f.rule for f in green}))))
        print("  {:<12} BASELINE NOT GREEN -- mutation results below prove nothing".format("-"))

    tier0 = sorted(rid for rid, r in RULES.items() if r.tier == 0)
    for rid in tier0:
        case = CASES.get(rid)
        if case is None:
            problems.append("UNCOVERED: {} has no mutation case".format(rid))
            print("  {:<12} UNCOVERED".format(rid))
            continue
        root = os.path.join(base, "case-" + rid)
        shutil.copytree(clean, root)
        opts = case(root) or {}
        path = opts.get("package", root)
        baseline = opts.get("baseline")
        package = inventory.open_package(path)
        findings, notes = _run(path, opts.get("cfg"), opts.get("expect_version"),
                               baseline(package) if baseline else None, opts.get("papyrus_log"),
                               opts.get("decompiler"))
        hit = (rid in {n.rule for n in notes}) if rid in NOTE_RULES else (rid in {f.rule for f in findings})
        if not hit:
            problems.append("{} did not fire for its own mutation".format(rid))
        print("  {:<12} {}".format(rid, "red" if hit else "STAYED GREEN -- check is decoration"))
        shutil.rmtree(root, ignore_errors=True)
        if path != root and os.path.isfile(path):
            os.remove(path)

    shutil.rmtree(base, ignore_errors=True)
    print("")
    if problems:
        for p in problems:
            print("  !! " + p)
        print("MUTATION GATE: {} problem(s) across {} Tier 0 rule(s)".format(len(problems), len(tier0)))
        return 1
    print("MUTATION GATE: {} of {} Tier 0 rules went red for their own mutation".format(len(tier0), len(tier0)))
    if verbose:
        print("  (baseline notes: {})".format(", ".join(sorted({n.rule for n in green_notes})) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(run(verbose="-v" in sys.argv))
