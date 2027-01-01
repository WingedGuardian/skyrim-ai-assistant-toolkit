"""One walk over all work folders that stops when its time is up and goes on the next day, for the space message and the
search for old builds."""
import itertools
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

hs, hb = hd.housekeep_space, hd.housekeep_builds
DAY, NOW = 86400, 2_000_000_000.0


@pytest.fixture(autouse=True)
def a_drive_with_room(monkeypatch):
    """Not the drive these tests happen to run on."""
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda path: SimpleNamespace(free=900 * 1024 ** 3, total=1000 * 1024 ** 3))


@pytest.fixture
def work(tmp_path):
    for i in range(12):
        folder = tmp_path / "work" / "t{}".format(i % 4) / "s{}".format(i)
        folder.mkdir(parents=True)
        (folder / "f").write_text("x" * (i + 1))
    return tmp_path / "work"


def after(times):
    """OVER(): false TIMES times, then true."""
    count = itertools.count()
    return lambda: next(count) >= times


def test_a_walk_cut_short_every_day_ends_with_the_same_as_one_in_one_go(monkeypatch, tmp_path, work):
    monkeypatch.setattr(hs, "SLICE", 3)
    days = 0
    while not hs.look(tmp_path / "diag", [work], NOW + days * DAY, after(1)):
        days += 1
        assert hs.last_look(tmp_path / "diag") is None, "half a look is not told as a whole one"
    assert days > 2
    look = hs.last_look(tmp_path / "diag")
    assert sorted(look["items"], key=str) == sorted(hs.measure([work]), key=str)
    assert look["began"] == NOW, "what it says was seen from its first day on"
    assert not (tmp_path / "diag" / hs.WALK_FILE).exists()


def test_what_a_game_stops_is_not_walked_again(monkeypatch, tmp_path, work):
    monkeypatch.setattr(hs, "SLICE", 3)
    real, seen, stop = hs._entries, [], [False]
    monkeypatch.setattr(hs, "_entries", lambda folder: seen.append(folder) or real(folder))

    def check():
        if len(seen) > 8 and not stop[0]:
            raise hd.DailyDeferred("game or VR runtime running: SkyrimVR.exe")
    with pytest.raises(hd.DailyDeferred):
        hs.look(tmp_path / "diag", [work], NOW, check=check)
    before, stop[0] = len(seen), True
    assert hs.look(tmp_path / "diag", [work], NOW)
    assert len(seen) - before < before + 6
    assert sum(item["bytes"] for item in hs.last_look(tmp_path / "diag")["items"]) == sum(range(1, 13))


def test_a_killed_run_loses_minutes_only(monkeypatch, tmp_path, work):
    monkeypatch.setattr(hs, "SLICE", 3)
    monkeypatch.setattr(hs, "SAVE_EVERY_S", 0)
    monkeypatch.setattr(hs, "_write", lambda folder, name, value, real=hs._write: saved.append(name) or real(folder, name, value))
    saved = []
    hs.look(tmp_path / "diag", [work], NOW)
    assert len(saved) > 3


def test_a_finished_look_is_good_for_the_day_and_then_a_new_one_begins(tmp_path, work):
    assert hs.look(tmp_path / "diag", [work], NOW)
    (work / "t0" / "new").write_text("y" * 1000)
    assert hs.look(tmp_path / "diag", [work], NOW + 3600)
    assert hs.last_look(tmp_path / "diag")["began"] == NOW
    assert hs.look(tmp_path / "diag", [work], NOW + DAY)
    assert max(item["bytes"] for item in hs.last_look(tmp_path / "diag")["items"]) > 1000


def test_other_folders_to_watch_or_a_damaged_or_very_old_file_start_it_over(monkeypatch, tmp_path, work):
    monkeypatch.setattr(hs, "SLICE", 3)
    other = tmp_path / "other" / "a"
    other.mkdir(parents=True)
    (other / "f").write_text("z" * 7)
    diag = tmp_path / "diag"
    assert not hs.look(diag, [work], NOW, after(1))
    assert hs.look(diag, [other.parent], NOW) and [i["bytes"] for i in hs.last_look(diag)["items"]] == [7]
    for text in ("{", "[]", '{"roots": 1}', json.dumps(dict(hs._start([work], NOW), left=[3])),
                 json.dumps(dict(hs._start([work], NOW), found={"a": 1}))):
        (diag / hs.WALK_FILE).write_text(text)
        assert hs.look(diag, [work], NOW + DAY) and len(hs.last_look(diag)["items"]) == 4
        (diag / hs.LOOK_FILE).unlink()
    assert not hs.look(diag, [work], NOW, after(1))
    assert hs.look(diag, [work], NOW + 40 * DAY) and hs.last_look(diag)["began"] == NOW + 40 * DAY


def test_the_walk_sees_the_same_builds_as_a_search_for_them(tmp_path):
    work = tmp_path / "work"
    for rel in ("p/build/CMakeCache.txt", "p/build/inner/CMakeCache.txt", "q/node_modules/x/CMakeCache.txt", "q/.git/y/CMakeCache.txt",
                "r/out/CMakeCache.txt", "r/installed/vcpkg/status", "r/installed/x64/tool/CMakeCache.txt", "s/buildtrees/z/CMakeCache.txt",
                "t/a/b/c/build2/CMakeCache.txt", "u/buildx/CMakeCache.txt", "outside.txt"):
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text("x")
    elsewhere = tmp_path / "temp" / "build"
    elsewhere.mkdir(parents=True)
    (elsewhere / "CMakeCache.txt").write_text("x")
    assert hs.look(tmp_path / "diag", [work, work / "t", elsewhere.parent], NOW)
    look = hs.last_look(tmp_path / "diag")
    found = hb.among(look["cmake"], look["vcpkg"], [str(work), str(work / "t")])
    assert found == hb.find([str(work), str(work / "t")]) and len(found) == 4
    (work / "p/build/CMakeCache.txt").unlink()
    assert (work / "p/build") not in [path for path, _ in hb.among(look["cmake"], look["vcpkg"], [str(work)])], "gone since"


def test_a_walk_that_a_damaged_file_breaks_is_thrown_away(tmp_path, work):
    diag = tmp_path / "diag"
    diag.mkdir()
    for damage in ({"tops": [[1]]}, {"found": {str(work / "t0"): {"path": str(work / "t0"), "bytes": None, "written": 0}}}):
        (diag / hs.WALK_FILE).write_text(json.dumps(dict(hs._start([work], NOW), **damage)))
        with pytest.raises(TypeError):
            hs.look(diag, [work], NOW)
        assert hs.look(diag, [work], NOW), "the next run is not stopped by the same file"
        (diag / hs.LOOK_FILE).unlink()


@pytest.mark.parametrize("item", [3, {"path": "x", "bytes": None, "written": 0}, {"path": 1, "bytes": 1, "written": 0}, {"bytes": 1, "written": 0}])
def test_a_damaged_look_counts_as_none(tmp_path, work, item):
    assert hs.look(tmp_path / "diag", [work], NOW)
    path = tmp_path / "diag" / hs.LOOK_FILE
    path.write_text(json.dumps(dict(json.loads(path.read_text()), items=[item])))
    assert hs.last_look(tmp_path / "diag") is None


def test_the_size_of_one_folder_now_leaves_out_what_is_counted_elsewhere(tmp_path, work):
    (work / "loose").write_text("z" * 9)
    (work / "t0" / "own").mkdir()
    (work / "t0" / "own" / "f").write_text("q" * 50)
    assert hs.look(tmp_path / "diag", [work, work / "t0" / "own"], NOW)
    look = hs.last_look(tmp_path / "diag")
    for item in look["items"]:
        assert hs.bytes_now(look, item["path"]) == item["bytes"], item
    assert hs.bytes_now(look, str(work / "t0"), over=lambda: True) is None, "no time: not known"


def test_what_was_deleted_since_is_taken_off_the_look(tmp_path, work):
    assert hs.look(tmp_path / "diag", [work], NOW)
    before = {i["path"]: i["bytes"] for i in hs.last_look(tmp_path / "diag")["items"]}
    hs.freed(tmp_path / "diag", str(work / "t1" / "s1"), 2)
    after = {i["path"]: i["bytes"] for i in hs.last_look(tmp_path / "diag")["items"]}
    assert after == dict(before, **{str(work / "t1"): before[str(work / "t1")] - 2})


# --------------------------------------------------------------------------- inside the daily run

@pytest.fixture
def cfg(tmp_path, monkeypatch, work):
    monkeypatch.setattr(hd.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    subprocess.run(["git", "init", "-q", str(tmp_path / "game")], check=True, capture_output=True, **h.NO_WINDOW)
    return dict(h.DEFAULTS, root=tmp_path / "game", agent_output=[str(work)], limit_gib=0, builds={"roots": []})


def test_the_look_stops_at_its_minutes_and_says_so_until_the_first_is_done(monkeypatch, cfg):
    monkeypatch.setattr(hs, "SLICE", 3)
    clock = itertools.count(0, 25 * 60)
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: next(clock)))
    first = hd.look(dict(cfg, look_minutes=60))
    assert "first look" in first and "folders so far" in first
    assert hs.last_look(hd._diag(cfg)) is None
    for _ in range(20):
        if not hd.look(dict(cfg, look_minutes=60)):
            break
    assert hs.last_look(hd._diag(cfg))


def test_before_the_first_look_is_done_only_the_drive_itself_is_spoken_of(monkeypatch, cfg):
    monkeypatch.setattr(hs, "measure", lambda *a, **k: pytest.fail("walked everything in one go"))
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda p: SimpleNamespace(free=5 * 1024 ** 3, total=200 * 1024 ** 3))
    assert "only 5 GiB free" in hd.space_note(dict(cfg, limit_gib=1))


def test_a_look_that_goes_on_for_many_days_is_told(monkeypatch, cfg, work, tmp_path):
    monkeypatch.setattr(hs, "SLICE", 1)
    now = [NOW]
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: now[0], monotonic=itertools.count(0, 45 * 60).__next__))
    hd.look(cfg)
    assert hd.look_overdue(cfg) == ""
    now[0] += 11 * DAY
    hd.look(cfg)
    assert "11 days ago" in hd.look_overdue(cfg) and "look_minutes" in hd.look_overdue(cfg)
    now[0] += 25 * DAY                                   # too old to go on with: it starts over, and that is no fresh start
    hd.look(cfg)
    assert "36 days ago" in hd.look_overdue(cfg)
    monkeypatch.setattr(hs, "SLICE", 256)
    while not hs.look(hd._diag(cfg), [work, tmp_path / "temp"], now[0]):
        pass
    assert hd.look_overdue(cfg) == ""


@pytest.mark.parametrize("minutes", [0, -5, "60", None, float("nan"), True])
def test_look_minutes_that_cannot_be_meant_are_refused(cfg, minutes):
    with pytest.raises(ValueError, match="look_minutes"):
        hd.look(dict(cfg, look_minutes=minutes))


def test_a_folder_emptied_since_the_look_is_not_brought_up(monkeypatch, cfg, tmp_path):
    began, items = time.time() - 5 * DAY, []
    for name in ("cleared", "archived", "full"):
        (tmp_path / name).mkdir()
        items.append({"path": str(tmp_path / name), "bytes": 40 * 1024 ** 3, "written": began - 9 * DAY})
    (tmp_path / "archived" / "ARCHIVED.md").write_text("moved")
    monkeypatch.setattr(hs, "last_look", lambda folder: {"began": began, "items": [dict(i) for i in items], "cmake": [], "vcpkg": []})
    monkeypatch.setattr(hs, "bytes_now", lambda look, path, check, over: 45 * 1024 ** 3 if path.endswith("full") else 0)
    text = hd.space_note(dict(cfg, limit_gib=20))
    assert "cleared" not in text and "archived" not in text and "full (45.0 GiB" in text and "hold 45.0 GiB" in text
    assert time.strftime("%Y-%m-%d", time.localtime(began)) in text, "sizes of an older look carry its date"
    assert hd.space_note(dict(cfg, limit_gib=50)) == "", "within the limit by now"


def test_one_large_folder_does_not_use_up_the_time_for_the_others(monkeypatch, cfg, tmp_path):
    clock, items = [0.0], []
    for gib, name in ((90, "large"), (50, "archived"), (40, "cleared")):
        (tmp_path / name).mkdir()
        items.append({"path": str(tmp_path / name), "bytes": gib * 1024 ** 3, "written": 0.0})
    (tmp_path / "archived" / "ARCHIVED.md").write_text("moved")

    def bytes_now(look, path, check, over):
        clock[0] += 0 if path.endswith("cleared") else 3600     # no end in sight, for the archived one either
        return None if over() else 0
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock[0]))
    monkeypatch.setattr(hs, "bytes_now", bytes_now)
    monkeypatch.setattr(hs, "last_look", lambda folder: {"began": NOW, "items": items, "cmake": [], "vcpkg": []})
    text = hd.space_note(dict(cfg, limit_gib=20))
    assert "large (90.0 GiB" in text and "cleared" not in text and "archived" not in text


def test_a_link_in_the_place_of_a_folder_holds_nothing_here(monkeypatch, tmp_path, work):
    assert hs.look(tmp_path / "diag", [work], NOW)
    look = hs.last_look(tmp_path / "diag")
    monkeypatch.setattr(hs, "_is_link", lambda path: True)
    assert hs.bytes_now(look, str(work / "t0")) == 0
    assert hs.bytes_now(look, str(work)) == 0, "a root itself: only its loose files, and it has none"
    (work / "loose").write_text("12345")
    assert hs.bytes_now(look, str(work)) == 5, "a root given through a link is looked into"


def test_a_folder_deleted_since_the_look_is_not_brought_up(monkeypatch, cfg, tmp_path):
    big = {"path": str(tmp_path / "gone"), "bytes": 400 * 1024 ** 3, "written": time.time() - 9 * DAY}
    monkeypatch.setattr(hs, "last_look", lambda folder: {"began": time.time(), "items": [big], "cmake": [], "vcpkg": []})
    assert "gone" not in hd.space_note(dict(cfg, limit_gib=1))


def test_what_was_in_use_during_the_look_still_counts_as_in_use(monkeypatch, cfg, tmp_path):
    (tmp_path / "busy").mkdir()
    (tmp_path / "idle").mkdir()
    began = time.time() - 5 * DAY
    items = [{"path": str(tmp_path / name), "bytes": 40 * 1024 ** 3, "written": began - ago} for name, ago in (("busy", 3600), ("idle", 9 * DAY))]
    monkeypatch.setattr(hs, "last_look", lambda folder: {"began": began, "items": items, "cmake": [], "vcpkg": []})
    monkeypatch.setattr(hs, "bytes_now", lambda *args: 40 * 1024 ** 3)
    text = hd.space_note(dict(cfg, limit_gib=1))
    assert "idle" in text and str(tmp_path / "busy") not in text and "40.0 GiB more is in use" in text


def test_growth_is_not_told_from_one_and_the_same_look():
    records = [{"at": NOW - DAY, "free": 200 * 1024 ** 3, "look": 1, "items": {}},
               {"at": NOW, "free": 100 * 1024 ** 3, "look": 1, "items": {"a": 50 * 1024 ** 3}}]
    for first in (1, None):                              # None: before the first look, when no size was known
        records[0]["look"] = first
        text = hs.fast_loss(records, 30, NOW)
        assert "lost 100 GiB" in text and "not known yet" in text and "+" not in text


def test_old_builds_come_from_the_look_and_are_searched_for_again_before_anything_goes(monkeypatch, cfg, tmp_path):
    searched, plans = [], []
    monkeypatch.setattr(hb, "find", lambda roots, check=None, closed=None: searched.append(1) or [])
    (tmp_path / "projects").mkdir()
    cfg = dict(cfg, builds={"mode": "delete", "roots": [str(tmp_path / "projects")]}, approved_sha256=hd.code_sha256())
    assert "first look" in hd.clean_builds(cfg) and not searched
    monkeypatch.setattr(hs, "last_look", lambda folder: {"began": NOW, "roots": [hs._key(tmp_path / "projects")], "items": [], "cmake": [], "vcpkg": []})
    hd.clean_builds(cfg)
    assert not searched, "nothing to delete: no second walk"
    row = {"path": str(tmp_path / "projects" / "b"), "root": str(tmp_path / "projects"), "bytes": 1, "files": [["x", 1, 1]]}
    real = hb.plan
    monkeypatch.setattr(hb, "plan", lambda *a, **k: plans.append(k.get("places")) or
                        ({"clean": [row], "libraries": [], "kept": []} if k.get("places") is not None else real(*a, **k)))
    hd.f(cfg, "BUILDS").with_suffix(".json").write_text(json.dumps(
        {"listed": [str(tmp_path / "projects")], "is": {str(tmp_path / "projects"): hs.identity(tmp_path / "projects")}, "by": hd.code_sha256()}))
    assert "no longer an old build" in hd.clean_builds(cfg)
    assert plans == [[], None] and searched


def test_a_folder_the_look_did_not_cover_is_not_taken_for_listed(monkeypatch, cfg, tmp_path):
    for name in ("known", "new"):
        (tmp_path / name).mkdir()
    cfg = dict(cfg, builds={"mode": "delete", "roots": [str(tmp_path / "known"), str(tmp_path / "new")]}, approved_sha256=hd.code_sha256())
    seen = {"began": NOW, "roots": [hs._key(tmp_path / "known")], "items": [], "cmake": [], "vcpkg": []}
    monkeypatch.setattr(hs, "last_look", lambda folder: seen)
    row = {"path": str(tmp_path / "new" / "b"), "root": str(tmp_path / "new"), "bytes": 1, "files": [["x", 1, 1]]}
    monkeypatch.setattr(hb, "plan", lambda *a, **k: {"clean": [row] if len(seen["roots"]) > 1 else [], "libraries": [], "kept": []})
    monkeypatch.setattr(hb, "apply", lambda *a, **k: applied.append(1) or {"files": 1, "bytes": 1, "left": []})
    applied = []
    hd.clean_builds(cfg)                                 # nothing found there, because nobody has looked there
    old = dict(row, path=str(tmp_path / "known" / "b"), root=str(tmp_path / "known"))
    monkeypatch.setattr(hb, "plan", lambda *a, **k: {"clean": [old], "libraries": [], "kept": []})
    note = hd.clean_builds(cfg)
    assert str(tmp_path / "new") in note and "next run" not in note, "no promise for tomorrow"
    monkeypatch.setattr(hb, "plan", lambda *a, **k: {"clean": [row] if len(seen["roots"]) > 1 else [], "libraries": [], "kept": []})
    seen["roots"].append(hs._key(tmp_path / "new"))
    assert "next run" in hd.clean_builds(cfg) and not applied
    assert "deleted" in hd.clean_builds(cfg) and applied


def test_a_build_folder_that_does_not_exist_holds_nothing_up(monkeypatch, cfg, tmp_path):
    (tmp_path / "known").mkdir()
    cfg = dict(cfg, builds={"mode": "delete", "roots": [str(tmp_path / "known"), str(tmp_path / "unplugged")]}, approved_sha256=hd.code_sha256())
    monkeypatch.setattr(hs, "last_look", lambda folder: {"began": NOW, "roots": [hs._key(tmp_path / "known")], "items": [], "cmake": [], "vcpkg": []})
    row = {"path": str(tmp_path / "known" / "b"), "root": str(tmp_path / "known"), "bytes": 1, "files": [["x", 1, 1]]}
    monkeypatch.setattr(hb, "plan", lambda *a, **k: {"clean": [row], "libraries": [], "kept": []})
    monkeypatch.setattr(hb, "apply", lambda *a, **k: {"files": 1, "bytes": 1, "left": []})
    hd.clean_builds(cfg)
    assert "deleted" in hd.clean_builds(cfg)


def test_a_command_of_the_user_searches_now(monkeypatch, cfg, tmp_path):
    searched = []
    monkeypatch.setattr(hb, "find", lambda roots, check=None, closed=None: searched.append(1) or [])
    (tmp_path / "projects").mkdir()
    hd.clean_builds(dict(cfg, builds={"roots": [str(tmp_path / "projects")]}), dry=True)
    assert searched
