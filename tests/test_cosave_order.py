"""The DLC master order Skyrim VR used, read from a synthetic SKSE co-save. No real save is opened."""
import asyncio
import json
import os
from pathlib import Path
import runpy
import struct
import sys

import pytest

from test_housecarl import only_synthetic_saves, plugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from housecarl_integration import Refusal, cosave_order, gateway, order

VR, SE = 0x010400F1, 0x01061700
OFFICIAL = ["Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm", "SkyrimVR.esm"]
# The engine order the co-saves below record: deliberately not the order the toolkit assumes by default.
ENGINE = ["Skyrim.esm", "Update.esm", "HearthFires.esm", "Dragonborn.esm", "Dawnguard.esm", "SkyrimVR.esm"]
ACTIVE = ENGINE + ["LateMaster.esp", "Sword.esp"]
DAY = 86400
MASTERS_DATE = 1_700_000_000


def text(name):
    return struct.pack("<H", len(name)) + name.encode("ascii")


def plgn(names, light=()):
    """Skyrim VR ESL Support's list: a light plugin has index FE and a second, light index."""
    rows, full, small = b"", 0, 0
    for name in names:
        if name in light:
            rows += struct.pack("<BH", 0xFE, small) + text(name)
            small += 1
        else:
            rows += struct.pack("<B", full) + text(name)
            full += 1
    return b"PLGN", struct.pack("<H", len(names)) + rows


def mods(names):
    """Plain SKSEVR's list: the position is the load index."""
    return b"MODS", struct.pack("<B", len(names)) + b"".join(text(n) for n in names)


def block(uid, *chunks):
    body = b"".join(struct.pack("<III", int.from_bytes(tag, "big"), 0, len(data)) + data for tag, data in chunks)
    return struct.pack("<III", uid, len(chunks), len(body)) + body


def write_cosave(path, *chunks, runtime=VR, days=1, before=b""):
    """`days` after the official masters' file date; `before` is another SKSE plugin's block."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<4sIIII", b"SKSE", 1, 0x0200000C, runtime, 2 if before else 1)
                     + before + block(0, (b"REGS", b"\1\2\3"), *chunks))
    stamp = MASTERS_DATE + days * DAY
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def vr(tmp_path, monkeypatch):
    """A Skyrim VR install with all DLC masters, and a Documents folder that is not this machine's."""
    only_synthetic_saves(tmp_path, monkeypatch)
    monkeypatch.setattr(gateway, "reopen_candidate", lambda *_args: {"ok": True})
    data, ini = tmp_path / "Data", tmp_path / "ini"
    data.mkdir()
    ini.mkdir()
    (tmp_path / "plugins.txt").write_text("*Sword.esp\n*LateMaster.esp\n", encoding="cp1252")
    for name in OFFICIAL:
        plugin(data / name, 1, [] if name == "Skyrim.esm" else ["Skyrim.esm"])
        os.utime(data / name, (MASTERS_DATE, MASTERS_DATE))
    plugin(data / "LateMaster.esp", 1, ["Skyrim.esm"])
    plugin(data / "Sword.esp", 0, ["Skyrim.esm"])
    return {"root": str(tmp_path), "state_dir": str(tmp_path / ".skyguard/housecarl"), "data_dir": str(data),
            "plugins_txt": str(tmp_path / "plugins.txt"), "edition": "VR", "config_dir": str(ini),
            "authority": "wrye-bash", "asset_provider": "deployed-data"}


@pytest.fixture
def saves(tmp_path):
    folder = tmp_path / "home/Documents/My Games/Skyrim VR/Saves"
    folder.mkdir(parents=True)
    return folder


def reach_writer(config, monkeypatch):
    """Whether a write got past the DLC order check."""
    reached = []

    async def write(_self, name, _arguments, _snap):
        reached.append(name)
    monkeypatch.setattr(gateway.Gateway, "write", write)
    asyncio.run(gateway.Gateway(config).call("housecarl_create_plugin", {"patch": "New.esp"}))
    return reached == ["housecarl_create_plugin"]


# ---- the co-save's plugin list ------------------------------------------------------------------------------------

def test_a_list_with_light_plugins_gives_both_indexes(tmp_path):
    other = block(0x12345678, (b"PLGN", b"not SKSE's own list"))
    path = write_cosave(tmp_path / "a.skse", plgn(["Skyrim.esm", "Small.esl", "Update.esm", "Tiny.esl"],
                                                  light=("Small.esl", "Tiny.esl")), before=other)
    saved = cosave_order.saved_plugins(path)
    assert (saved.runtime, saved.chunk) == (VR, "PLGN")
    assert saved.plugins == [(0, None, "Skyrim.esm"), (0xFE, 0, "Small.esl"), (1, None, "Update.esm"),
                             (0xFE, 1, "Tiny.esl")]


def test_a_list_from_plain_sksevr_gives_position_as_index(tmp_path):
    saved = cosave_order.saved_plugins(write_cosave(tmp_path / "a.skse", mods(["Skyrim.esm", "Update.esm"])))
    assert (saved.chunk, saved.plugins) == ("MODS", [(0, None, "Skyrim.esm"), (1, None, "Update.esm")])


def test_a_cosave_without_a_plugin_list_gives_none(tmp_path):
    assert cosave_order.saved_plugins(write_cosave(tmp_path / "a.skse")).plugins is None


@pytest.mark.parametrize("tag", [b"PLGN", b"MODS"])
@pytest.mark.parametrize("damage", [lambda data: data[:-1], lambda data: data + b"\0"])
def test_a_plugin_list_that_does_not_fill_its_chunk_is_an_error(tmp_path, tag, damage):
    _tag, data = (plgn if tag == b"PLGN" else mods)(["Skyrim.esm", "Update.esm"])
    with pytest.raises(ValueError):
        cosave_order.saved_plugins(write_cosave(tmp_path / "a.skse", (tag, damage(data))))


@pytest.mark.parametrize("keep", [3, 19, 25, 40, -4])
def test_a_cosave_cut_short_is_an_error(tmp_path, keep):
    path = write_cosave(tmp_path / "a.skse", plgn(ENGINE))
    path.write_bytes(path.read_bytes()[:keep])
    with pytest.raises(ValueError):
        cosave_order.saved_plugins(path)


# ---- reading ------------------------------------------------------------------------------------------------------

def test_reads_use_the_dlc_order_of_the_newest_cosave_and_name_it(vr, saves):
    write_cosave(saves / "Old.skse", plgn(OFFICIAL + ACTIVE[6:]), days=1)
    write_cosave(saves / "New.skse", plgn(ACTIVE), days=2)
    snap = order.capture(vr)
    assert snap.names == ACTIVE
    assert snap.uncertain_dlc == []
    seen = gateway.context(vr, snap)
    assert seen["dlc_order"]["from"] == "co-save"
    assert seen["dlc_order"]["save"] == "New.skse"
    assert seen["dlc_order"]["saved"].startswith("2023-11-1")
    assert seen["dlc_order"]["order"] == ["HearthFires.esm", "Dragonborn.esm", "Dawnguard.esm"]
    assert "New.skse" in " ".join(seen["limits"])


def test_a_cosave_of_another_plugin_list_still_gives_the_dlc_order_for_reads(vr, saves):
    write_cosave(saves / "Save.skse", plgn(ENGINE + ["Removed.esp"]))
    assert order.capture(vr).names == ACTIVE


def test_the_cosave_of_plain_sksevr_gives_the_dlc_order_for_reads(vr, saves):
    write_cosave(saves / "Save.skse", mods(ACTIVE))
    assert order.capture(vr).names == ACTIVE


def _se_runtime(saves):
    write_cosave(saves / "Save.skse", plgn(ACTIVE), runtime=SE)


def _older_than_a_master(saves):
    write_cosave(saves / "Save.skse", plgn(ACTIVE), days=-1)


def _flat_save_older_than_a_master(saves):
    write_cosave(saves / "Flat.skse", plgn(ACTIVE), runtime=SE, days=-1)


def _flat_save_newer_than_the_masters_and_a_vr_save_older(saves):
    write_cosave(saves / "Flat.skse", plgn(ACTIVE), runtime=SE, days=1)
    _older_than_a_master(saves)


def _a_vr_save_behind_more_flat_saves_than_are_opened(saves):
    write_cosave(saves / "Vr.skse", plgn(ACTIVE), days=1)
    for i in range(cosave_order.MOST_TRIED):
        write_cosave(saves / f"Flat{i}.skse", plgn(ACTIVE), runtime=SE, days=2)


def _missing_a_dlc(saves):
    write_cosave(saves / "Save.skse", plgn([n for n in ACTIVE if n != "Dragonborn.esm"]))


def _dlc_after_another_plugin(saves):
    write_cosave(saves / "Save.skse", plgn(ENGINE[:4] + ["LateMaster.esp"] + ENGINE[4:] + ["Sword.esp"]))


def _vr_master_before_a_dlc(saves):
    write_cosave(saves / "Save.skse", plgn(ENGINE[:4] + ["SkyrimVR.esm", "Dawnguard.esm"] + ACTIVE[6:]))


def _a_dlc_listed_twice(saves):
    write_cosave(saves / "Save.skse", plgn(ENGINE[:3] + ["Dawnguard.esm", "Dawnguard.esm"] + ACTIVE[5:]))


def _unreadable(saves):
    (saves / "Save.skse").write_bytes(b"SKSE")


UNUSABLE = [(lambda _saves: None, "no Skyrim VR co-save"), (_se_runtime, "no Skyrim VR co-save"),
            (_older_than_a_master, "no Skyrim VR co-save newer than the official master files"),
            (_flat_save_older_than_a_master, "no Skyrim VR co-save newer than the official master files"),
            (_flat_save_newer_than_the_masters_and_a_vr_save_older,
             "no Skyrim VR co-save newer than the official master files"),
            (_a_vr_save_behind_more_flat_saves_than_are_opened,
             "none of the newest 50 co-saves was made by Skyrim VR"),
            (_missing_a_dlc, "first load slots"),
            (_dlc_after_another_plugin, "first load slots"), (_vr_master_before_a_dlc, "first load slots"),
            (_a_dlc_listed_twice, "twice"), (_unreadable, "cannot be read")]


@pytest.mark.parametrize("make, reason", UNUSABLE, ids=lambda v: getattr(v, "__name__", None))
def test_without_a_usable_cosave_the_dlc_order_stays_unknown_and_the_reason_is_given(vr, saves, monkeypatch, make,
                                                                                    reason):
    make(saves)
    snap = order.capture(vr)
    assert snap.names == OFFICIAL + ACTIVE[6:]
    assert snap.uncertain_dlc == ["Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"]
    limits = " ".join(gateway.context(vr, snap)["limits"])
    assert reason in limits and "save once, or set SKYRIM_RUNTIME_ORDER" in limits
    monkeypatch.setattr(gateway, "Backend", lambda *_a: pytest.fail("a write reached the backend"))
    with pytest.raises(Refusal, match=reason):
        asyncio.run(gateway.Gateway(vr).call("housecarl_create_plugin", {"patch": "New.esp"}))


def test_an_unusable_newer_cosave_is_skipped(vr, saves):
    write_cosave(saves / "Good.skse", plgn(ACTIVE), days=1)
    write_cosave(saves / "Flat.skse", plgn(OFFICIAL + ACTIVE[6:]), runtime=SE, days=2)
    (saves / "HalfWritten.skse").write_bytes(b"SKSE\1")
    snap = order.capture(vr)
    assert (snap.names, snap.dlc_order["save"]) == (ACTIVE, "Good.skse")


def test_a_damaged_paths_file_leaves_the_order_unknown_instead_of_failing_the_read(vr, saves):
    write_cosave(saves / "Save.skse", plgn(ACTIVE))
    (Path(vr["root"]) / "skyrim-paths.env").write_bytes(b"\xff\xfe\xff")
    snap = order.capture(vr)
    assert snap.uncertain_dlc and "save folders" in snap.dlc_problem


# ---- writing ------------------------------------------------------------------------------------------------------

def test_a_write_proceeds_when_the_cosave_has_exactly_the_active_plugins(vr, saves, monkeypatch):
    write_cosave(saves / "Save.skse", plgn(ENGINE + ["Sword.esp", "latemaster.ESP"]))
    assert reach_writer(vr, monkeypatch)


@pytest.mark.parametrize("listed", [ACTIVE + ["Removed.esp"], ACTIVE[:-1]], ids=["one-more", "one-less"])
def test_a_write_is_refused_when_the_cosave_has_other_plugins_than_the_active_ones(vr, saves, monkeypatch, listed):
    write_cosave(saves / "Save.skse", plgn(listed))
    with pytest.raises(Refusal, match=r"Save\.skse.*save once, or set SKYRIM_RUNTIME_ORDER"):
        reach_writer(vr, monkeypatch)
    assert not (Path(vr["state_dir"]) / "transactions").exists()
    assert "Writes are refused" in " ".join(gateway.context(vr, order.capture(vr))["limits"])


def test_an_older_cosave_with_the_active_plugins_does_not_open_writes(vr, saves, monkeypatch):
    write_cosave(saves / "Match.skse", plgn(ACTIVE), days=1)
    write_cosave(saves / "Later.skse", plgn(ACTIVE[:-1]), days=2)
    with pytest.raises(Refusal, match=r"Later\.skse"):
        reach_writer(vr, monkeypatch)


@pytest.mark.parametrize("twice", ["a name", "a full slot", "a light slot"])
def test_a_list_that_names_a_plugin_or_slot_twice_opens_no_write(vr, saves, monkeypatch, twice):
    """As a set such a list equals the active plugins, but the engine cannot have loaded it like that."""
    names = ACTIVE + (["SWORD.esp"] if twice == "a name" else [])
    tag, data = plgn(names, light=("LateMaster.esp", "Sword.esp") if twice == "a light slot" else ())
    if twice == "a full slot":
        data = data.replace(struct.pack("<B", 7) + text("Sword.esp"), struct.pack("<B", 6) + text("Sword.esp"))
    elif twice == "a light slot":
        data = data.replace(struct.pack("<BH", 0xFE, 1), struct.pack("<BH", 0xFE, 0))
    write_cosave(saves / "Save.skse", (tag, data))
    with pytest.raises(Refusal, match=r"Save\.skse.*twice"):
        reach_writer(vr, monkeypatch)


@pytest.mark.parametrize("other, may_write", [(ACTIVE + ["Extra.esp"], False), (None, False), (ACTIVE, True)],
                         ids=["another-list", "damaged", "a-copy"])
def test_saves_of_the_very_same_time_open_a_write_only_when_they_agree(vr, saves, monkeypatch, other, may_write):
    """Which of them is the newest cannot be told, and the name must not decide it."""
    write_cosave(saves / "B.skse", plgn(ACTIVE))
    tied = write_cosave(saves / "A.skse", plgn(other or ACTIVE))
    if other is None:
        stamp = tied.stat().st_mtime_ns
        tied.write_bytes(tied.read_bytes()[:-3])
        os.utime(tied, ns=(stamp, stamp))
    if may_write:
        assert reach_writer(vr, monkeypatch)
    else:
        with pytest.raises(Refusal, match=r"A\.skse"):
            reach_writer(vr, monkeypatch)


@pytest.mark.parametrize("what", ["folder", "save", "a save that is gone"])
def test_a_save_folder_that_cannot_be_read_opens_no_write(vr, saves, monkeypatch, tmp_path, what):
    """The newest save may be in it. Reads still use the order that was found."""
    write_cosave(saves / "Save.skse", plgn(ACTIVE))
    other = tmp_path / "More saves"
    write_cosave(other / "Later.skse", plgn(ACTIVE + ["Extra.esp"]), days=2)
    monkeypatch.setenv("SKYRIM_SAVE_DIRS", str(other))
    real = os.scandir

    class Closed:
        name, path = "Later.skse", str(other / "Later.skse")

        def is_file(self):
            return True

        def stat(self):
            raise (FileNotFoundError if what == "a save that is gone" else PermissionError)("no access")

    def scandir(folder):
        if Path(folder) != other:
            return real(folder)
        if what == "folder":
            raise PermissionError("no access")
        import contextlib
        with real(folder) as entries:                            # and the newest save, which comes after it
            return contextlib.nullcontext([Closed(), *([] if what == "save" else entries)])
    monkeypatch.setattr(cosave_order.os, "scandir", scandir)
    with pytest.raises(Refusal, match=r"Later\.skse" if what == "a save that is gone" else r"More saves.*SKYRIM_SAVE_DIRS"):
        reach_writer(vr, monkeypatch)
    assert order.capture(vr).dlc_order["save"] == ("Later.skse" if what == "a save that is gone" else "Save.skse")
    monkeypatch.setenv("SKYRIM_SAVE_DIRS", str(tmp_path / "not there"))
    assert reach_writer(vr, monkeypatch), "a folder that does not exist holds no save"


def test_a_save_that_vanishes_while_the_folder_is_read_opens_no_write(vr, saves, monkeypatch):
    """It was the newest one, or it was just replaced by it."""
    write_cosave(saves / "Save.skse", plgn(ACTIVE))
    real = os.scandir

    class Gone:
        name, path = "Gone.skse", str(saves / "Gone.skse")

        def is_file(self):
            return True

        def stat(self):
            raise FileNotFoundError("gone")

    def scandir(folder):
        import contextlib
        if Path(folder) != saves:
            return real(folder)
        with real(folder) as entries:
            return contextlib.nullcontext([Gone(), *entries])
    monkeypatch.setattr(cosave_order.os, "scandir", scandir)
    with pytest.raises(Refusal, match="try again"):
        reach_writer(vr, monkeypatch)


def test_more_saves_of_one_time_than_are_opened_open_no_write(vr, saves, monkeypatch):
    monkeypatch.setattr(cosave_order, "MOST_TRIED", 3)
    for number in range(5):
        write_cosave(saves / f"Save{number}.skse", plgn(ACTIVE))
    with pytest.raises(Refusal, match="same time"):
        reach_writer(vr, monkeypatch)


def test_a_save_made_while_a_patch_is_checked_stops_it_before_the_file_is_replaced(vr, saves, monkeypatch):
    """The new save has the same DLC order and one plugin more, so nothing else of the captured inputs differs."""
    from types import SimpleNamespace
    write_cosave(saves / "Save.skse", plgn(ACTIVE))
    target = Path(vr["data_dir"]) / "Sword.esp"
    before = target.read_bytes()

    class Writer:
        def __init__(self, _config, _snapshot, work):
            self.work = work

        async def __aenter__(self):
            (self.work / "profile").mkdir()
            (self.work / "profile/modlist.txt").write_text("")
            return self

        async def __aexit__(self, *_exc):
            return False

        async def call(self, _name, _args):
            plugin(self.work / "mods/Target/Sword.esp", flags=0, masters=["Skyrim.esm"])
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps({"ok": True, "verify_ran": True}))])

    def check(_config, _candidate, _snapshot, baseline=None, _allowed=None):
        if baseline is not None:
            write_cosave(saves / "Later.skse", plgn(ACTIVE + ["Extra.esp"]), days=2)
        return {"records": {}, "errors": [], "complete": True}
    monkeypatch.setattr(gateway, "Backend", Writer)
    monkeypatch.setattr(gateway, "independent_check", check)
    published = []
    monkeypatch.setattr(gateway, "publish", lambda *args, **_kwargs: published.append(args) or "0")
    with pytest.raises(Refusal, match=r"Later\.skse.*nothing published"):
        asyncio.run(gateway.Gateway(vr).call("housecarl_apply", {
            "in_place": "Sword.esp", "ops": [{"formid": "000800:Sword.esp", "field_path": "Name", "value": "new"}]}))
    assert not published and target.read_bytes() == before


def _cut_short(path):
    write_cosave(path, plgn(ACTIVE))
    path.write_bytes(path.read_bytes()[:-3])
    stamp = MASTERS_DATE + 2 * DAY
    os.utime(path, (stamp, stamp))


def _without_a_dlc(path):
    write_cosave(path, plgn([n for n in ACTIVE if n != "Dragonborn.esm"]), days=2)


def _with_a_dlc_before_update(path):
    write_cosave(path, plgn(["Skyrim.esm", "HearthFires.esm", "Update.esm"] + ACTIVE[3:]), days=2)


@pytest.mark.parametrize("newer", [_cut_short, _without_a_dlc, _with_a_dlc_before_update])
def test_a_write_is_refused_when_the_newest_vr_cosave_does_not_confirm_the_order(vr, saves, monkeypatch, newer):
    write_cosave(saves / "Old.skse", plgn(ACTIVE), days=1)
    newer(saves / "New.skse")
    with pytest.raises(Refusal, match=r"New\.skse.*save once, or set SKYRIM_RUNTIME_ORDER"):
        reach_writer(vr, monkeypatch)
    snap = order.capture(vr)
    assert (snap.names, snap.dlc_order["save"]) == (ACTIVE, "Old.skse")          # reads still use the older one


def test_a_newer_save_of_flat_skyrim_does_not_hold_up_a_write(vr, saves, monkeypatch):
    write_cosave(saves / "Vr.skse", plgn(ACTIVE), days=1)
    write_cosave(saves / "Flat.skse", plgn(OFFICIAL[:5]), runtime=SE, days=2)
    assert reach_writer(vr, monkeypatch)


def test_a_write_is_refused_on_the_cosave_of_plain_sksevr(vr, saves, monkeypatch):
    write_cosave(saves / "Save.skse", mods(ACTIVE))
    with pytest.raises(Refusal, match=r"without Skyrim VR ESL Support.*Set SKYRIM_RUNTIME_ORDER") as refusal:
        reach_writer(vr, monkeypatch)
    assert "save once" not in str(refusal.value)          # another save would not help here


# ---- where the co-saves are looked for, and when ---------------------------------------------------------------------

def _mo2(vr, tmp_path, settings):
    profile = tmp_path / "profiles/Default"
    (tmp_path / "mods").mkdir()
    profile.mkdir(parents=True)
    (profile / "plugins.txt").write_bytes((tmp_path / "plugins.txt").read_bytes())
    (profile / "loadorder.txt").write_text("\n".join(OFFICIAL + ["Sword.esp", "LateMaster.esp"]), encoding="utf-8")
    (profile / "modlist.txt").write_text("", encoding="utf-8")
    (profile / "settings.ini").write_text(settings, encoding="utf-8")
    vr.update(asset_provider="mo2", mods_dir=str(tmp_path / "mods"), plugins_txt=str(profile / "plugins.txt"),
              config_dir=str(profile))
    return profile


def test_an_mo2_profile_with_its_own_saves_ignores_the_documents_saves(vr, saves, tmp_path):
    profile = _mo2(vr, tmp_path, "[General]\nLocalSaves=true\n")
    write_cosave(saves / "Documents.skse", plgn(ACTIVE), days=2)
    assert order.capture(vr).uncertain_dlc
    write_cosave(profile / "saves/Profile.skse", plgn(ACTIVE), days=1)
    assert order.capture(vr).dlc_order["save"] == "Profile.skse"


def test_an_mo2_profile_without_its_own_saves_uses_the_documents_saves(vr, saves, tmp_path):
    _mo2(vr, tmp_path, "[General]\nLocalSaves=false\n")
    write_cosave(saves / "Documents.skse", plgn(ACTIVE))
    assert order.capture(vr).dlc_order["save"] == "Documents.skse"


def test_saves_beside_the_configured_inis_and_in_declared_folders_are_found(vr, tmp_path, monkeypatch):
    write_cosave(tmp_path / "ini/Saves/Ini.skse", plgn(ACTIVE), days=1)
    assert order.capture(vr).dlc_order["save"] == "Ini.skse"
    write_cosave(tmp_path / "elsewhere/Declared.skse", plgn(ACTIVE), days=2)
    monkeypatch.setenv("SKYRIM_SAVE_DIRS", str(tmp_path / "elsewhere"))
    assert order.capture(vr).dlc_order["save"] == "Declared.skse"


def test_many_newer_saves_of_flat_skyrim_do_not_hide_the_vr_save(vr, saves):
    write_cosave(saves / "Vr.skse", plgn(ACTIVE), days=1)
    flat = saves.parents[1] / "Skyrim Special Edition/Saves"
    for i in range(cosave_order.MOST_TRIED + 5):
        write_cosave(flat / f"Flat{i}.skse", plgn(ACTIVE), runtime=SE, days=2)
    assert order.capture(vr).dlc_order["save"] == "Vr.skse"


@pytest.mark.parametrize("edition", ["SE", "AE"])
def test_flat_skyrim_never_looks_for_a_cosave(vr, saves, monkeypatch, edition):
    vr["edition"] = edition
    monkeypatch.setattr(cosave_order, "find_order", lambda *_a, **_k: pytest.fail("looked for a co-save"))
    slots, *_ = order.read_order(vr)
    assert slots["names"][:5] == OFFICIAL[:5]
    assert (slots["uncertain"], slots["dlcOrder"], slots["dlcProblem"]) == ([], None, "")
    assert "dlc_order" not in gateway.context(vr, order.capture(vr))


def test_a_configured_runtime_order_wins_over_the_cosave(vr, saves, monkeypatch):
    write_cosave(saves / "Save.skse", plgn(OFFICIAL + ACTIVE[6:]))
    evidence = Path(vr["root"]) / "runtime-order.json"
    evidence.write_text(json.dumps({"edition": "VR", "plugins": ACTIVE}), encoding="utf-8")
    monkeypatch.setenv("SKYRIM_RUNTIME_ORDER", str(evidence))
    snap = order.capture(vr)
    assert (snap.names, snap.dlc_order) == (ACTIVE, None)
    assert reach_writer(vr, monkeypatch)


def test_skyrim_winners_order_export_carries_the_cosave_it_used(vr, saves, tmp_path, monkeypatch, capsys):
    write_cosave(saves / "Save.skse", plgn(ENGINE + ["Removed.esp"]))
    tool = Path(order.__file__).parents[1] / "skyrim-order.py"
    # The tool reads skyrim-paths.env of the toolkit folder order.py lies in; on an installed toolkit that file names
    # the player's real save folders. So run it in this process, with order.py placed in the temporary install.
    monkeypatch.setattr(order, "__file__", str(tmp_path / "tools/housecarl_integration/order.py"))
    monkeypatch.setattr(sys, "argv", [str(tool), "VR", vr["root"], vr["plugins_txt"]])
    with pytest.raises(SystemExit) as finished:
        runpy.run_path(str(tool), run_name="__main__")
    out, err = capsys.readouterr()
    assert finished.value.code == 0, err
    slots = json.loads(out)
    assert (slots["names"], slots["uncertain"]) == (ACTIVE, [])
    assert slots["dlcOrder"]["save"] == "Save.skse"
