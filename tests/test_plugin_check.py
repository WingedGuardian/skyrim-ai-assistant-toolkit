"""plugin-check: every finding kind goes red on a fixture built for it, and a clean fixture stays clean."""
import importlib.util
import struct
import sys

import pytest

from conftest import REPO

sys.path.insert(0, str(REPO / "tools"))
spec = importlib.util.spec_from_file_location("plugin_check", REPO / "tools" / "plugin-check.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def header(masters=(), flags=0, version=None):
    body = b"".join(b"MAST" + struct.pack("<H", len(m) + 1) + m.encode() + b"\0"
                    + b"DATA" + struct.pack("<H", 8) + b"\0" * 8 for m in masters)
    if version is not None:
        body = b"HEDR" + struct.pack("<HfII", 12, version, 0, 0) + body
    return b"TES4" + struct.pack("<II", len(body), flags) + b"\0" * 12 + body


@pytest.fixture
def game(tmp_path):
    data = tmp_path / "game" / "Data"
    data.mkdir(parents=True)
    for name in ("Skyrim.esm", "Update.esm"):
        (data / name).write_bytes(header(flags=1))
    return tmp_path / "game", data


def run(game, lines, folders=()):
    root, data = game
    txt = root / "plugins.txt"
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [(f["kind"], f["plugin"], f.get("master")) for f in pc.check(txt, data, root, list(folders))["findings"]]


def test_a_clean_order_has_no_findings(game):
    (game[1] / "A.esp").write_bytes(header(["Skyrim.esm"]))
    (game[1] / "B.esp").write_bytes(header(["Skyrim.esm", "A.esp"]))
    assert run(game, ["*A.esp", "*B.esp"]) == []


@pytest.mark.parametrize(("runtime", "support", "expected"), [
    ("1.6.640.0", None, "header-unsupported"),
    ("1.6.640.0", pc.SE_ESL_BACKPORT, None),
    ("1.6.1130.0", None, None),
    ("1.6.1126.0", None, "header-runtime-unknown"),
    ("unknown", None, "header-runtime-unknown"),
    ("VR", None, "header-unsupported"),
    ("VR", pc.VR_ESL_SUPPORT, None),
])
def test_header_171_warning_respects_runtime_and_support(game, tmp_path, runtime, support, expected):
    root, data = game
    exe = root / ("SkyrimVR.exe" if runtime == "VR" else "SkyrimSE.exe")
    exe.write_bytes(pc.skyrim_paths.PRODUCT_VERSION_KEY + runtime.encode("utf-16-le") + b"\0\0")
    names = ["Full.esp", "Light.esl"]
    for name in names:
        (data / name).write_bytes(header(version=1.71))
    (data / "Old.esp").write_bytes(header(version=1.70))
    mod = tmp_path / "enabled-mod"
    if support:
        dll = mod / support
        dll.parent.mkdir(parents=True)
        dll.write_bytes(b"fixture")
    txt = root / "plugins.txt"
    txt.write_text("*Full.esp\n*Light.esl\n*Old.esp\n")
    report = pc.check(txt, data, root, [mod])
    findings = [finding for finding in report["findings"] if finding["kind"].startswith("header-")]
    if expected is None:
        assert findings == []
    else:
        [finding] = findings
        assert finding["kind"] == expected
        assert finding["plugins"] == names


def test_each_finding_kind(game):
    data = game[1]
    (data / "A.esp").write_bytes(header(["Skyrim.esm"]))
    (data / "Off.esp").write_bytes(header())
    (data / "NeedsOff.esp").write_bytes(header(["Off.esp"]))
    (data / "NeedsGone.esp").write_bytes(header(["Gone.esm"]))
    (data / "Early.esp").write_bytes(header(["A.esp"]))
    (data / "Broken.esp").write_bytes(b"NOTAPLUGIN" * 4)
    found = run(game, ["*Early.esp", "*A.esp", "Off.esp", "*NeedsOff.esp", "*NeedsGone.esp", "*Broken.esp", "*Absent.esp"])
    assert ("master-order", "Early.esp", "A.esp") in found
    assert ("master-inactive", "NeedsOff.esp", "Off.esp") in found
    assert ("master-missing", "NeedsGone.esp", "Gone.esm") in found
    assert ("unreadable", "Broken.esp", None) in found
    assert ("missing", "Absent.esp", None) in found
    assert len(found) == 5, found


def test_unowned_dlc_masters_are_not_missing_but_a_listed_one_is(game):
    assert run(game, []) == []                                   # Dawnguard etc. not owned, not listed: fine
    assert ("missing", "Dawnguard.esm", None) in run(game, ["*Dawnguard.esm"])


def test_a_plugin_in_an_enabled_mo2_folder_is_on_disk(game, tmp_path):
    mod = tmp_path / "mods" / "Thing"
    mod.mkdir(parents=True)
    (mod / "T.esp").write_bytes(header(["Skyrim.esm"]))
    assert run(game, ["*T.esp"], [mod]) == []
    assert run(game, ["*T.esp"]) == [("missing", "T.esp", None)]


def test_the_cli_exit_codes(game, capsys, monkeypatch):
    root, data = game
    (data / "A.esp").write_bytes(header(["Missing.esm"]))
    (root / "plugins.txt").write_text("*A.esp\n", encoding="utf-8")
    monkeypatch.setattr(pc, "mo2_folders", lambda environ: ([], None))
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(root))
    assert pc.main(["--plugins-txt", str(root / "plugins.txt"), "--data", str(data)]) == 1
    assert "master-missing" in capsys.readouterr().out
    (data / "A.esp").write_bytes(header(["Skyrim.esm"]))
    assert pc.main(["--plugins-txt", str(root / "plugins.txt"), "--data", str(data)]) == 0
    assert pc.main(["--plugins-txt", str(root / "nope.txt"), "--data", str(data)]) == 2
    assert "not a clean result" in capsys.readouterr().err


def test_master_order_is_judged_in_the_engines_order(game):
    """4.1 review: master-flagged plugins load before the rest whatever plugins.txt says."""
    data = game[1]
    (data / "Flagged.esp").write_bytes(header(["Skyrim.esm"], flags=1))     # ESM-flagged .esp: loads with masters
    (data / "Patch.esp").write_bytes(header(["Flagged.esp"]))
    assert run(game, ["*Patch.esp", "*Flagged.esp"]) == []                  # listed later, still loads first
    (data / "NeedsEsp.esm").write_bytes(header(["Plain.esp"], flags=1))
    (data / "Plain.esp").write_bytes(header())
    assert ("master-order", "NeedsEsp.esm", "Plain.esp") in run(game, ["*Plain.esp", "*NeedsEsp.esm"])


# --------------------------------------------------------------------------- slots and light plugins

def many(data, prefix, count, flags=0, ext=".esp"):
    names = ["%s%04d%s" % (prefix, i, ext) for i in range(count)]
    for n in names:
        (data / n).write_bytes(header(flags=flags))
    return ["*" + n for n in names]


@pytest.mark.parametrize("extra, flagged", [(252, False), (253, True)])   # + Skyrim.esm, Update.esm
def test_more_than_254_full_plugins_is_over_limit(game, extra, flagged):
    found = run(game, many(game[1], "F", extra))
    assert (("over-limit", "(load order)", None) in found) is flagged, found[:3]


@pytest.mark.parametrize("esl_support, extra, flagged", [(False, 252, False), (False, 253, True), (True, 252, True)])
def test_vr_without_esl_support_has_255_full_slots(game, esl_support, extra, flagged):
    """Without ESL support VR reserves no FE slot, so 255 full plugins fit; with it, 254 as on SE/AE."""
    root, data = game
    (data / "SkyrimVR.esm").write_bytes(header(flags=1))
    if esl_support:
        dll = data / "SKSE" / "Plugins" / "skyrimvresl.dll"
        dll.parent.mkdir(parents=True)
        dll.write_bytes(b"MZ")
    found = run(game, ["*SkyrimVR.esm"] + many(data, "F", extra))      # + Skyrim.esm, Update.esm: 255 at 252
    assert (("over-limit", "(load order)", None) in found) is flagged, found[:3]


def test_light_plugins_take_full_slots_on_vr_without_esl_support(game):
    """4.5.0 review S1: VR without ESL support ignores the light flag, so 250 full + 10 light is 263 in 255 slots."""
    root, data = game
    (data / "SkyrimVR.esm").write_bytes(header(flags=1))
    lines = ["*SkyrimVR.esm"] + many(data, "F", 250) + many(data, "L", 10, flags=0x200)
    assert ("over-limit", "(load order)", None) in run(game, lines)
    dll = data / "SKSE" / "Plugins" / "skyrimvresl.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"MZ")
    assert ("over-limit", "(load order)", None) not in run(game, lines)     # with support: 253 full + 10 light


@pytest.mark.parametrize("count, flagged", [(4096, False), (4097, True)])
def test_more_than_4096_light_plugins_is_over_limit(game, count, flagged):
    found = run(game, many(game[1], "L", count, flags=0x200))
    assert (("over-limit", "(load order)", None) in found) is flagged, found[:3]
    assert len(found) == int(flagged), found[:3]                            # SE/AE: lights alone are fine


def test_light_plugins_by_flag_and_by_extension_are_not_full(game):
    """300 light plugins with 2 full ones: no full-slot finding (a light plugin counted as full would be 302)."""
    lines = many(game[1], "L", 150, flags=0x200) + many(game[1], "E", 150, flags=1, ext=".esl")
    assert run(game, lines) == []


def test_light_plugins_on_vr_need_esl_support(game):
    root, data = game
    (data / "SkyrimVR.esm").write_bytes(header(flags=1))
    (data / "Light.esp").write_bytes(header(flags=0x200))
    (data / "Full.esp").write_bytes(header())
    assert run(game, ["*Full.esp"]) == []                                   # VR with no light plugin: nothing
    assert run(game, ["*Full.esp", "*Light.esp"]) == [("light-unsupported", "Light.esp", None)]
    dll = data / "SKSE" / "Plugins" / "skyrimvresl.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b"MZ")
    assert run(game, ["*Full.esp", "*Light.esp"]) == []


def test_esl_support_in_an_mo2_folder_counts_on_vr(game, tmp_path):
    root, data = game
    (root / "SkyrimVR.exe").write_bytes(b"")
    (data / "Light.esl").write_bytes(header(flags=1))
    mod = tmp_path / "mods" / "VR ESL Support"
    (mod / "SKSE" / "Plugins").mkdir(parents=True)
    (mod / "SKSE" / "Plugins" / "skyrimvresl.dll").write_bytes(b"MZ")
    assert run(game, ["*Light.esl"]) == [("light-unsupported", "Light.esl", None)]
    assert run(game, ["*Light.esl"], [mod]) == []


def test_light_plugins_on_se_ae_are_not_a_finding(game):
    root, data = game
    (root / "SkyrimSE.exe").write_bytes(b"")
    (data / "Light.esp").write_bytes(header(flags=0x200))
    assert run(game, ["*Light.esp"]) == []


def test_over_limit_sets_exit_1(game, capsys, monkeypatch):
    root, data = game
    lines = many(data, "F", 253)
    (root / "plugins.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(pc, "mo2_folders", lambda environ: ([], None))
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(root))
    assert pc.main(["--plugins-txt", str(root / "plugins.txt"), "--data", str(data)]) == 1
    assert "over-limit" in capsys.readouterr().out
