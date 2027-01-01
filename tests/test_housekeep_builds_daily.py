"""The build cleanup inside the daily run: when it only reports, when it deletes, and that no other failure stops it."""
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_housekeep_rules import h, hd

DAY, NOW, h_GIB = 86400, 2_000_000_000.0, 1024 ** 3


def drive(monkeypatch, free, total=1000, windows=0):
    """Every drive has TOTAL GiB, FREE of them free, and WINDOWS GiB of page file."""
    room = {"free": free * h_GIB}
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda path: SimpleNamespace(free=room["free"], total=total * h_GIB, used=0))
    monkeypatch.setattr(hd.housekeep_space, "system_files", lambda drive: windows * h_GIB)
    return room


def here(root):
    return {str(root): hd.housekeep_space.identity(root)}


def before_the_goal(monkeypatch):
    """The user said yes when housekeep had no goal for free space yet."""
    real = h.consent.may
    monkeypatch.setattr(h.consent, "may", lambda root, kind: kind != "space" and real(root, kind))


@pytest.fixture
def install(tmp_path, monkeypatch):
    cfg = dict(h.DEFAULTS, root=tmp_path, live_roots=["Data"], builds={"mode": "delete", "roots": ["projects"]})
    cfg["approved_sha256"] = hd.code_sha256()
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    subprocess.run(["git", "init", "-q", str(tmp_path / "projects")], check=True, capture_output=True, **h.NO_WINDOW)
    for name, days in (("one", 3), ("two", 4), ("old", 9)):
        source = tmp_path / "projects" / name
        cache = "CMAKE_PROJECT_NAME:STATIC=P\nCMAKE_HOME_DIRECTORY:INTERNAL={}\n".format(source.as_posix())
        for rel, text in (("CMakeLists.txt", "x"), ("build/CMakeCache.txt", cache), ("build/CMakeFiles/a.obj", "o" * 1000),
                          ("build/p.dll", name)):
            path = source / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            os.utime(path, (NOW - days * DAY,) * 2)
    hd.f(cfg, "BUILDS").parent.mkdir(parents=True)
    hd.f(cfg, "BUILDS").with_suffix(".json").write_text(json.dumps(
        {"listed": [str(tmp_path / "projects")], "is": here(tmp_path / "projects"), "by": hd.code_sha256()}))

    def look_now(folder):
        """The last look, as if it had ended this moment: these tests make and move builds after the start."""
        walk = hd.housekeep_space._start([h._abs(cfg, root) for root in cfg["builds"]["roots"]], NOW)
        hd.housekeep_space._go_on(walk, lambda: None)
        return dict(walk, items=hd.housekeep_space._items(walk))
    monkeypatch.setattr(hd.housekeep_space, "last_look", look_now)
    monkeypatch.setattr(hd.housekeep_builds, "EXPANDED", True)
    drive(monkeypatch, free=500)                            # never the drive these tests happen to run on
    return cfg, tmp_path / "projects/old/build/CMakeFiles/a.obj"


def test_a_folder_named_since_is_listed_once_before_anything_goes(install):
    cfg, old = install
    hd.f(cfg, "BUILDS").with_suffix(".json").unlink()
    note = hd.clean_builds(cfg)
    assert old.exists() and "next run" in note and str(old.parents[1]) in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()


def test_an_approved_run_deletes_and_says_how_much(install):
    cfg, old = install
    note = hd.clean_builds(cfg)
    assert not old.exists() and "deleted" in note
    assert (old.parents[1] / "p.dll").exists() and (cfg["root"] / "projects/two/build/CMakeFiles/a.obj").exists()
    assert str(old) in hd.f(cfg, "LOG").read_text(encoding="utf-8")


@pytest.mark.parametrize("change", [{"approved_sha256": ""}, {"approved_sha256": "0" * 64},
                                    {"builds": {"mode": "report", "roots": ["projects"]}}])
def test_without_your_approval_or_switch_it_only_lists_what_it_would_do(install, change):
    cfg, old = install
    cfg.update(change)
    note = hd.clean_builds(cfg)
    assert old.exists() and "would free" in note
    review = hd.f(cfg, "BUILDS").read_text(encoding="utf-8")
    assert str(old.parents[1]) in review and "newest 2" in review


@pytest.mark.parametrize("free, idle_days, goes", [(40, 0.5, True), (41, 0.5, False), (40, 0.2, False), (41, 3, True)])
def test_an_old_build_is_idle_sooner_when_no_more_than_the_page_or_hibernation_file_is_free(install, monkeypatch, free, idle_days, goes):
    """The user's rule of 2026-12-29: two days, but six hours once no more is free than the larger of the two files."""
    cfg, old = install
    before_the_goal(monkeypatch)
    drive(monkeypatch, free=free, windows=40)
    for name, days in (("one", 0.01), ("two", 0.02), ("old", idle_days)):
        for path in (cfg["root"] / "projects" / name).rglob("*"):
            os.utime(path, (NOW - days * DAY,) * 2)
    hd.clean_builds(cfg)
    assert old.exists() is not goes
    assert (cfg["root"] / "projects/two/build/CMakeFiles/a.obj").exists()                  # the newest two stay whole
    assert "{} hours".format(6 if free == 40 else 48) in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")


def test_the_shorter_time_is_for_the_full_drive_only_and_ends_when_there_is_room_again(install, monkeypatch):
    cfg, old = install
    builds = cfg["root"] / "projects"
    for name, days in (("one", 0.01), ("two", 0.02), ("old", 1), ("older", 1.2)):
        if name == "older":
            hd.shutil.copytree(builds / "old", builds / name)
            cache = builds / name / "build/CMakeCache.txt"
            cache.write_text(cache.read_text().replace("/old", "/older"))
        for path in (builds / name).rglob("*"):
            os.utime(path, (NOW - days * DAY,) * 2)
    older = builds / "older/build/CMakeFiles/a.obj"
    room = drive(monkeypatch, free=30, windows=40)
    delete = hd.housekeep_builds.housekeep_delete.delete

    def frees(path, *args, **kwargs):
        delete(path, *args, **kwargs)
        room["free"] = 500 * h_GIB
    monkeypatch.setattr(hd.housekeep_builds.housekeep_delete, "delete", frees)
    hd.clean_builds(cfg)
    assert [old.exists(), older.exists()].count(True) == 1                                # the first one made room enough


def test_a_run_that_could_delete_nothing_does_not_say_deleted(install, monkeypatch):
    cfg, old = install
    monkeypatch.setattr(hd.housekeep_builds.housekeep_delete, "delete", lambda *a, **kw: (_ for _ in ()).throw(PermissionError("in use")))
    note = hd.clean_builds(cfg)
    assert old.exists() and not note.startswith("deleted ") and "in use" in note
    assert json.loads(hd.f(cfg, "BUILDS").with_suffix(".json").read_text(encoding="utf-8"))["nothing"] is True


@pytest.mark.parametrize("free, idle_days, goes", [(99, 0.5, True), (101, 0.5, False), (99, 0.2, False), (101, 3, True)])
def test_below_the_goal_an_old_build_goes_after_six_hours(install, monkeypatch, free, idle_days, goes):
    """A tenth of 1000 GiB."""
    cfg, old = install
    drive(monkeypatch, free=free)
    for name, days in (("one", 0.01), ("two", 0.02), ("old", idle_days)):
        for path in (cfg["root"] / "projects" / name).rglob("*"):
            os.utime(path, (NOW - days * DAY,) * 2)
    hd.clean_builds(cfg)
    assert old.exists() is not goes
    assert (cfg["root"] / "projects/two/build/CMakeFiles/a.obj").exists()


def objects(cfg):
    return {name for name in ("one", "two", "old") if (cfg["root"] / "projects" / name / "build/CMakeFiles/a.obj").exists()}


@pytest.mark.parametrize("free, windows, own, stay", [(50, 16, 0, True), (50, 51, 0, False), (50, 90, 30, True), (20, 90, 30, False)])
def test_below_the_goal_the_newest_builds_stay_as_long_as_the_next_one_has_room(install, monkeypatch, free, windows, own, stay):
    """The goal is 100 GiB here or the user's OWN. On a large drive it can stay out of reach for good, and the newest builds would be
    compiled anew every day."""
    cfg, _ = install
    cfg["free_goal_gib"] = own
    drive(monkeypatch, free=free, windows=windows)
    hd.clean_builds(cfg)
    assert objects(cfg) == ({"one", "two"} if stay else set())


@pytest.mark.parametrize("missing, stay", [(0, True), (1, False)])
def test_exactly_enough_room_for_windows_and_the_largest_build_is_enough(install, monkeypatch, missing, stay):
    cfg, _ = install
    room = drive(monkeypatch, free=50, windows=16)
    hd.clean_builds(cfg)                                    # notes how large the largest build is
    need = 16 * h_GIB + hd.housekeep_space.largest_build(hd._diag(cfg), str(cfg["root"] / "projects"))
    assert need > 16 * h_GIB
    room["free"] = need - missing
    hd.clean_builds(cfg)
    assert objects(cfg) == ({"one", "two"} if stay else set())


def test_the_newest_builds_go_before_the_floor_is_reached(install, monkeypatch):
    cfg, _ = install
    cfg["free_floor_gib"] = 60
    drive(monkeypatch, free=50, windows=16)
    hd.clean_builds(cfg)
    assert objects(cfg) == set()


def test_the_newest_builds_go_as_well_only_until_there_is_room(install, monkeypatch):
    cfg, _ = install                                        # idle for 3, 4 and 9 days
    room, delete = drive(monkeypatch, free=50, windows=90), hd.housekeep_builds.housekeep_delete.delete

    def frees(path, *args, **kwargs):
        delete(path, *args, **kwargs)
        room["free"] += 30 * h_GIB
    monkeypatch.setattr(hd.housekeep_builds.housekeep_delete, "delete", frees)
    hd.clean_builds(cfg)
    assert objects(cfg) == {"one"}, "the old one, then the older of the newest two, and then 110 GiB are free: room for Windows and a build"


def test_an_old_builds_libraries_go_before_anything_of_the_newest(libraries, monkeypatch):
    cfg, folder = libraries
    cfg["builds"] = dict(cfg["builds"], libraries="delete")
    room, remove = drive(monkeypatch, free=50, windows=90), hd.housekeep_libraries.remove

    def frees(*args, **kwargs):
        room["free"] = 500 * h_GIB
        return remove(*args, **kwargs)
    monkeypatch.setattr(hd.housekeep_libraries, "remove", frees)
    hd.clean_builds(cfg)
    assert not folder.exists() and {"one", "two"} <= objects(cfg)


def test_a_yes_taken_back_during_the_run_ends_it_for_good(install, monkeypatch):
    cfg, _ = install
    drive(monkeypatch, free=50, windows=90)
    real, delete, gone = h.consent.may, hd.housekeep_builds.housekeep_delete.delete, []
    monkeypatch.setattr(h.consent, "may", lambda root, kind: (kind != "space" or not gone) and real(root, kind))
    monkeypatch.setattr(hd.housekeep_builds.housekeep_delete, "delete", lambda *a, **kw: (delete(*a, **kw), gone.append(1)))
    hd.clean_builds(cfg)
    assert objects(cfg) == {"one", "two"}, "the old one went, and then the user no longer agreed to the goal"


def test_the_newest_builds_stay_while_somebody_worked_there_today(install, monkeypatch):
    cfg, _ = install
    drive(monkeypatch, free=50, windows=90)
    for name, days in (("one", 0.5), ("two", 0.9)):
        for path in (cfg["root"] / "projects" / name).rglob("*"):
            os.utime(path, (NOW - days * DAY,) * 2)
    hd.clean_builds(cfg)
    assert objects(cfg) == {"one", "two"}


def test_the_newest_builds_stay_when_the_user_agreed_before_there_was_a_goal(install, monkeypatch):
    cfg, _ = install
    before_the_goal(monkeypatch)
    drive(monkeypatch, free=50, windows=60)
    hd.clean_builds(cfg)
    assert objects(cfg) == {"one", "two"}


def test_a_marked_build_stays_however_short_the_space_is(install, monkeypatch):
    cfg, _ = install
    drive(monkeypatch, free=0, windows=90)
    (cfg["root"] / "projects/two/.housekeep-keep").write_text("")
    hd.clean_builds(cfg)
    assert objects(cfg) == {"two"}


def test_the_goal_leaves_room_for_the_largest_build_as_it_was_before_it_was_cleaned(install, monkeypatch):
    cfg, _ = install
    drive(monkeypatch, free=500, total=100, windows=16)
    hd.clean_builds(cfg)
    _, aim = hd.free_and_goal(cfg, str(cfg["root"]))
    assert 16 * h_GIB + 1000 < aim < 16 * h_GIB + 2000, "the page file and a build of a thousand bytes and its cache"


@pytest.mark.parametrize("own, floor, aim", [(0, 0, 100), (30, 0, 30), (30, 50, 50), (0, 150, 150)])
def test_the_users_own_goal_counts_and_the_floor_stays_the_least(install, monkeypatch, own, floor, aim):
    cfg, _ = install
    drive(monkeypatch, free=1)
    assert hd.free_and_goal(dict(cfg, free_goal_gib=own, free_floor_gib=floor), str(cfg["root"])) == (h_GIB, aim * h_GIB)


def test_the_list_says_since_when_a_folder_is_on_it(install):
    cfg, _ = install
    record = hd.f(cfg, "BUILDS").with_suffix(".json")
    root = str(cfg["root"] / "projects")

    def since():
        return json.loads(record.read_text(encoding="utf-8"))["since"][root]
    hd.clean_builds(cfg)
    first = since()
    hd.clean_builds(cfg)
    assert since() == first == NOW
    record.write_text(json.dumps({"by": "0" * 64, "listed": [root], "since": {root: 5}}))
    hd.clean_builds(cfg)
    assert since() == NOW                                                   # another version's list counts for nothing
    record.unlink()
    cfg["approved_sha256"] = ""
    hd.clean_builds(cfg)
    assert since() == 0                                                     # the approval comes after this list


@pytest.mark.skipif(sys.platform != "win32", reason="it names drives by their letters")
def test_another_drive_that_is_nearly_full_changes_nothing_here(monkeypatch):
    monkeypatch.setattr(hd.housekeep_space, "system_files", lambda drive: 40 * h_GIB if drive.upper().startswith("C:") else 0)
    monkeypatch.setattr(hd.shutil, "disk_usage", lambda path: SimpleNamespace(free=(30 if path.startswith("C:") else 35) * h_GIB))
    before_the_goal(monkeypatch)
    hours = hd.idle_hours_by_drive({"idle_hours": 48, "low_space_idle_hours": 6}, hd.short_of_space({"root": "C:/"}))
    assert hours("C:/projects") == 6 and hours("D:/projects") == 48


def test_a_short_idle_time_of_ones_own_needs_no_second_setting(install):
    cfg, _ = install
    cfg["builds"]["idle_hours"] = 3
    assert hd.build_settings(cfg)["low_space_idle_hours"] == 3


@pytest.mark.parametrize("value", [0, "6", True, 49])
def test_the_shorter_idle_time_must_make_sense(install, value):
    cfg, old = install
    cfg["builds"]["low_space_idle_hours"] = value
    with pytest.raises(ValueError, match="low_space_idle_hours"):
        hd.clean_builds(cfg)
    assert old.exists()


def test_saying_off_stops_the_deleting(install, monkeypatch):
    cfg, old = install
    plan, consent = hd.housekeep_builds.plan, hd.housekeep.consent

    def then_off(*args, **kwargs):
        monkeypatch.setattr(consent, "read", lambda root: {"answer": "off", "kinds": []})
        return plan(*args, **kwargs)
    monkeypatch.setattr(hd.housekeep_builds, "plan", then_off)
    assert "switched" in hd.clean_builds(cfg) and old.exists()


def test_nothing_is_deleted_while_a_compiler_runs(install, monkeypatch):
    cfg, old = install
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [n for n in names if n.startswith("ninja")])
    with pytest.raises(hd.DailyDeferred, match="ninja.* is running"):
        hd.clean_builds(cfg)
    assert old.exists()


def test_a_dry_run_deletes_nothing(install):
    cfg, old = install
    hd.clean_builds(cfg, dry=True)
    assert old.exists()


def test_nothing_is_deleted_while_a_game_runs(install, monkeypatch):
    cfg, old = install
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: ["SkyrimVR.exe"])
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        hd.clean_builds(cfg)
    assert old.exists() and not hd.f(cfg, "BUILDS").exists()


def test_a_game_that_starts_after_the_list_was_made_stops_the_deleting(install, monkeypatch):
    cfg, old = install
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: ["SkyrimVR.exe"] if hd.f(cfg, "BUILDS").exists() else [])
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe is running"):      # nothing was done: it does not count as done
        hd.clean_builds(cfg)
    assert old.exists()


def test_a_list_made_by_other_housekeep_code_is_made_again_before_anything_goes(install):
    # The user approves code after seeing its list; a list that older code made says nothing about what this code deletes.
    cfg, old = install
    record = hd.f(cfg, "BUILDS").with_suffix(".json")
    record.write_text(json.dumps({"listed": [str(cfg["root"] / "projects")], "by": "older code"}))
    assert "next run" in hd.clean_builds(cfg) and old.exists()
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()


def second_old_build(cfg):
    source = cfg["root"] / "projects/older"
    shutil.copytree(cfg["root"] / "projects/old", source)
    cache = source / "build/CMakeCache.txt"
    cache.write_text(cache.read_text().replace("projects/old", "projects/older"))
    for path in source.rglob("*"):
        os.utime(path, (NOW - 12 * DAY,) * 2)
    return source / "build/CMakeFiles/a.obj"


def test_what_was_deleted_before_a_game_started_is_still_told(install, monkeypatch):
    cfg, old = install
    other = second_old_build(cfg)
    gone = lambda: not old.exists() or not other.exists()
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: ["SkyrimVR.exe"] if gone() else [])
    monkeypatch.setattr(hd, "game_check", lambda cfg: lambda: (_ for _ in ()).throw(hd.DailyDeferred("game: SkyrimVR.exe")) if gone() else None)
    note = hd.clean_builds(cfg)
    assert "deleted" in note and "SkyrimVR.exe" in note and old.exists() != other.exists()


def test_a_game_noticed_while_looking_at_the_next_build_does_not_hide_what_was_deleted(install, monkeypatch):
    cfg, old = install
    other = second_old_build(cfg)
    gone = lambda: not old.exists() or not other.exists()
    monkeypatch.setattr(hd, "game_check", lambda cfg: lambda: (_ for _ in ()).throw(hd.DailyDeferred("game: SkyrimVR.exe")) if gone() else None)
    note = hd.clean_builds(cfg)                          # the question before each build still found no game
    assert "deleted" in note and "SkyrimVR.exe" in note and old.exists() != other.exists()


def test_a_game_noticed_only_while_looking_at_the_only_build_is_no_cleanup_done(install, monkeypatch):
    cfg, old = install
    real, started = hd.housekeep_builds._installed, []
    monkeypatch.setattr(hd.housekeep_builds, "_installed", lambda folders, closed=None: started.append(1) or real(folders, closed))
    monkeypatch.setattr(hd, "game_check", lambda cfg: lambda: (_ for _ in ()).throw(hd.DailyDeferred("game: SkyrimVR.exe")) if len(started) > 2 else None)
    with pytest.raises(hd.DailyDeferred, match="SkyrimVR.exe"):
        hd.clean_builds(cfg)
    assert old.exists()


def test_a_search_before_deleting_that_takes_hours_gives_up_and_deletes_nothing(install, monkeypatch):
    cfg, old = install
    clock, real = [0.0], hd.housekeep_builds.find
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock[0]))

    def find(roots, check, closed=None):
        clock[0] += 3 * 3600
        return real(roots, check)
    monkeypatch.setattr(hd.housekeep_builds, "find", find)
    with pytest.raises(hd.DailyDeferred, match="search for old builds took more than 120 minutes"):
        hd.clean_builds(cfg)
    assert old.exists()


def test_the_limit_of_the_search_does_not_cut_the_deleting_short(install, monkeypatch):
    cfg, old = install
    other, clock, real = second_old_build(cfg), [0.0], hd.housekeep_builds.find

    def find(*args):
        clock[0] += 7000                                 # of 7200
        return real(*args)

    def games(names, strict=False):                      # asked without STRICT before each build that is about to go
        clock[0] += 0 if strict else 150
        return []
    monkeypatch.setattr(hd.housekeep_builds, "find", find)
    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock[0]))
    assert "left" not in hd.clean_builds(cfg) and not old.exists() and not other.exists()


def test_what_was_deleted_no_longer_counts_as_held(install, monkeypatch):
    cfg, old = install
    told = []
    monkeypatch.setattr(hd.housekeep_space, "freed", lambda folder, path, size: told.append((path, size)))
    hd.clean_builds(cfg)
    assert told == [(str(old.parents[1]), 1000)]


def test_a_size_that_cannot_be_corrected_does_not_end_the_cleanup(install, monkeypatch):
    cfg, old = install
    monkeypatch.setattr(hd.housekeep_space, "freed", lambda *args: (_ for _ in ()).throw(PermissionError("held by a scanner")))
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()


def test_a_command_of_the_user_has_no_time_limit(install, monkeypatch):
    cfg, _ = install
    clock, real = [0.0], hd.housekeep_builds.find

    def find(roots, check, closed=None):
        clock[0] += 9 * 3600
        return real(roots, check)
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock[0]))
    monkeypatch.setattr(hd.housekeep_builds, "find", find)
    assert "would free" in hd.clean_builds(cfg, dry=True)


def test_the_list_says_what_goes_from_one_of_the_newest(install, monkeypatch):
    cfg, old = install
    rows = [{"path": str(old.parents[1]), "root": "", "bytes": 5, "files": [["x", 5, 1]], "newest": newest} for newest in (False, True)]
    monkeypatch.setattr(hd.housekeep_builds, "plan", lambda *args, **kwargs: {"clean": rows, "libraries": [], "kept": []})
    hd.clean_builds(dict(cfg, approved_sha256=""))
    lines = [line for line in hd.f(cfg, "BUILDS").read_text(encoding="utf-8").splitlines() if str(old.parents[1]) in line]
    assert ["only vcpkg's workshop" in line for line in lines] == [False, True]


def test_the_list_says_when_and_by_which_code_it_was_made(install):
    cfg, _ = install
    hd.clean_builds(cfg)
    assert hd.code_sha256()[:12] in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")


def test_the_time_for_deleting_starts_after_the_search_right_before_it(install, monkeypatch):
    cfg, old = install
    clock, looks = [0.0], []
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock[0]))
    real = hd.housekeep_builds.find

    def find(*args):
        looks.append(1)
        clock[0] += 3600
        return real(*args)
    monkeypatch.setattr(hd.housekeep_builds, "find", find)
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()
    assert len(looks) == 1, "the list comes from the walk of the day; one search right before deleting, and no second"


@pytest.mark.parametrize("named, held", [("old", True), ("projects/old/build", True), ("projects/old/other", False),
                                         ("projects/old/build/release", True), ("projects", True), ("old/build/p.dll", True),
                                         ("projects/one", False)])
def test_a_build_named_in_live_state_stays(install, named, held):
    cfg, old = install
    (cfg["root"] / "CLAUDE.md").write_text("## Live state\n- in use: `%s`\n" % named, encoding="utf-8")
    hd.clean_builds(cfg)
    assert old.exists() is held


def test_a_protected_glob_holds_a_build(install):
    cfg, old = install
    for glob in ("*/build/*", "*/CMakeFiles/*.obj"):
        cfg["protected_globs"] = [glob]
        hd.clean_builds(cfg)
        assert old.exists()


@pytest.mark.parametrize("folder", ["known-good-build", "my backups"])
def test_housekeeps_forever_names_hold_a_build(install, folder):
    cfg, old = install
    kept = cfg["root"] / "projects" / folder
    old.parents[2].rename(kept)
    cache = kept / "build/CMakeCache.txt"
    cache.write_text(cache.read_text().replace("/old\n", "/{}\n".format(folder)))
    os.utime(cache, (NOW - 9 * DAY,) * 2)
    hd.clean_builds(cfg)
    assert (kept / "build/CMakeFiles/a.obj").exists()


def test_a_folder_too_wide_to_search_is_refused(install):
    cfg, old = install
    for root in (".", "..", str(old.anchor), os.path.expanduser("~"), "//server/share/projects"):
        cfg["builds"] = {"mode": "delete", "roots": [root]}
        with pytest.raises(ValueError, match="builds.roots"):
            hd.clean_builds(cfg)


def test_a_network_folder_behind_a_drive_letter_is_refused(install, monkeypatch):
    cfg, _ = install
    real = os.path.realpath
    monkeypatch.setattr(hd.os.path, "realpath", lambda p, **kw: r"\\nas\share\projects" if str(p).endswith("projects") else real(p, **kw))
    with pytest.raises(ValueError, match="builds.roots"):
        hd.clean_builds(cfg)


def test_the_time_limit_of_the_run_counts_for_it_too(install, monkeypatch):
    cfg, old = install
    clock = [0.0]

    def games(names, strict=False):                      # asked without STRICT before each build that is about to go
        clock[0] += 0 if strict else 10_000
        return []
    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock[0]))
    assert "time for today is up" in hd.clean_builds(cfg)
    assert old.exists()


def test_a_slow_plan_does_not_use_up_the_time_for_deleting(install, monkeypatch):
    cfg, old = install
    clock, plan = SimpleNamespace(now=0), hd.housekeep_builds.plan

    def slow(*args, **kwargs):
        clock.now += 5_000
        return plan(*args, **kwargs)
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: clock.now))
    monkeypatch.setattr(hd.housekeep_builds, "plan", slow)
    calls = iter([slow, plan])
    monkeypatch.setattr(hd.housekeep_builds, "plan", lambda *args, **kwargs: next(calls)(*args, **kwargs))
    hd.clean_builds(cfg)
    assert not old.exists()


def test_the_announcement_says_that_builds_are_deleted_for_good(install, monkeypatch):
    cfg, _ = install
    monkeypatch.setattr(hd, "due", lambda cfg, now=None: "")
    assert "permanently" in hd.announcement(cfg)
    cfg["builds"] = {}
    assert "permanently" not in hd.announcement(cfg)


def test_a_build_whose_plugin_is_installed_stays_without_naming_the_folder(install):
    cfg, old = install
    plugins = cfg["root"] / "Data/SKSE/Plugins"
    plugins.mkdir(parents=True)
    (plugins / "p.dll").write_text("old")
    hd.clean_builds(cfg)
    assert old.exists()


def test_without_configured_folders_nothing_is_said(install):
    cfg, _ = install
    cfg["builds"] = {}
    assert hd.clean_builds(cfg) == "" and not hd.f(cfg, "BUILDS").exists()


@pytest.mark.parametrize("value", [{"mode": "Delete"}, {"roots": "projects"}, {"keep_newest": 0}, {"idle_hours": -1},
                                   {"keep": 2}, []])
def test_a_setting_that_cannot_be_meant_is_refused(install, value):
    cfg, old = install
    cfg["builds"] = value if isinstance(value, list) else dict({"mode": "delete", "roots": ["projects"]}, **value)
    with pytest.raises(ValueError):
        hd.clean_builds(cfg)
    assert old.exists()


def test_the_rest_of_housekeep_failing_does_not_stop_it(install, monkeypatch, tmp_path):
    cfg, old = install
    monkeypatch.setattr(hd, "run", lambda cfg: (_ for _ in ()).throw(h.ProtectionUnavailable("log too long")))
    monkeypatch.setattr(hd, "due", lambda cfg: "")
    monkeypatch.setattr(h, "sweep_switched_off", lambda: False)
    monkeypatch.setattr(h, "_daily_module", lambda: hd)
    monkeypatch.setattr(h, "sweep_temp", lambda cfg, **kw: {"rows": {"recycled": 0, "failed": 0}, "failed": []})
    monkeypatch.setattr(h, "sweep_retired", lambda roots: {"rows": {"recycled": 0, "failed": 0, "waiting: no Recycle Bin here": 0}, "waiting_bytes": 0})
    state = tmp_path / "session.txt"
    h.session(cfg, state)
    note = state.read_text(encoding="utf-8")
    assert not old.exists() and "deleted" in note and "FAILED" in note


def test_the_new_files_count_as_housekeep_code_you_approve():
    assert {"housekeep_builds.py", "housekeep_destination.py"} <= set(hd.CODE_FILES)


def test_it_loads_the_way_the_hourly_task_starts_it():
    """`python -I` does not look for modules beside the program that is started."""
    tool = Path(hd.__file__)
    code = "import runpy, sys; m = runpy.run_path(sys.argv[1]); print(m['housekeep_builds'].housekeep_delete.delete.__name__)"
    got = subprocess.run([sys.executable, "-I", "-c", code, str(tool)], capture_output=True, text=True, timeout=60, **h.NO_WINDOW)
    assert (got.returncode, got.stdout.strip()) == (0, "delete"), got.stderr


@pytest.fixture
def libraries(install, monkeypatch):
    """The old build has a library, vcpkg's store has it too, and nothing else of the build is left to clean."""
    cfg, old = install
    folder, abi, store = old.parents[1] / "vcpkg_installed", "ab" * 32, cfg["root"] / "archives"
    old.unlink()
    for rel, text in (("x64/lib/z.lib", "z" * 700), ("vcpkg/status", "Package: zlib\nArchitecture: x64\nAbi: {}\n"
                                                     "Status: install ok installed\n".format(abi))):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text)
        os.utime(folder / rel, (NOW - 9 * DAY,) * 2)
    cache = old.parents[1] / "CMakeCache.txt"
    cache.write_text(cache.read_text() + "VCPKG_INSTALLED_DIR:PATH={}\n".format(folder.as_posix()))
    os.utime(cache, (NOW - 9 * DAY,) * 2)
    (store / "ab").mkdir(parents=True)
    with zipfile.ZipFile(store / "ab" / (abi + ".zip"), "w") as out:
        out.writestr("lib/z.lib", "z" * 700)
    monkeypatch.setattr(hd.housekeep_libraries, "store", lambda: store)
    return cfg, folder


def test_libraries_of_an_old_build_are_listed_and_stay_by_default(libraries):
    cfg, folder = libraries
    assert hd.clean_builds(cfg) == ""
    listed = hd.f(cfg, "BUILDS").read_text(encoding="utf-8")
    assert str(folder) in listed and "Only listed" in listed and (folder / "x64/lib/z.lib").exists()


def test_libraries_go_once_the_user_switched_it_on_and_the_command_brings_them_back(libraries, capsys):
    cfg, folder = libraries
    cfg["builds"] = dict(cfg["builds"], libraries="delete")
    note = hd.clean_builds(cfg)
    assert "deleted" in note and not folder.exists()
    record = next(hd._libraries(cfg).glob("*.json.gz"))
    assert str(hd._libraries(cfg)) in hd.f(cfg, "LOG").read_text(encoding="utf-8")
    hd.housekeep_libraries.restore(record)
    assert (folder / "x64/lib/z.lib").read_text() == "z" * 700


def test_libraries_stay_while_the_code_is_not_approved(libraries):
    cfg, folder = libraries
    cfg["builds"], cfg["approved_sha256"] = dict(cfg["builds"], libraries="delete"), ""
    assert "would free" in hd.clean_builds(cfg)
    assert (folder / "x64/lib/z.lib").exists()


def test_libraries_stay_when_the_user_agreed_before_they_could_go(libraries, monkeypatch):
    cfg, folder = libraries
    cfg["builds"] = dict(cfg["builds"], libraries="delete")
    before_the_goal(monkeypatch)
    hd.clean_builds(cfg)
    assert (folder / "x64/lib/z.lib").exists()


def test_a_misspelled_setting_for_libraries_is_refused(install):
    cfg, _ = install
    cfg["builds"] = dict(cfg["builds"], libraries="yes")
    with pytest.raises(ValueError, match="libraries"):
        hd.clean_builds(cfg)


def new_version(cfg):
    """Installed a moment ago: the user approved the one before, and the list is that one's too."""
    record = hd.f(cfg, "BUILDS").with_suffix(".json")
    record.write_text(json.dumps(dict(json.loads(record.read_text(encoding="utf-8")), by="0" * 64)))
    return dict(cfg, approved_sha256="0" * 64)


def test_a_new_version_lists_old_builds_first_and_says_how_to_approve_just_them(install):
    cfg, old = install
    cfg = new_version(cfg)
    assert hd.builds_unlisted(cfg) and not hd.builds_due(cfg)
    note = hd.clean_builds(cfg)
    assert old.exists() and hd.code_sha256() in note and "approved_builds_sha256" in note
    assert hd.code_sha256() in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")
    assert not hd.builds_unlisted(cfg), "once is enough"


def test_old_builds_go_when_only_they_were_approved_and_nothing_else_does(install):
    cfg, old = install
    cfg = new_version(cfg)
    hd.clean_builds(cfg)
    cfg["approved_builds_sha256"] = hd.code_sha256()
    assert not hd.approved(cfg)
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()


@pytest.mark.parametrize("other", ["", "0" * 64])
def test_an_approval_of_builds_for_another_version_counts_for_nothing(install, other):
    cfg, old = install
    cfg = dict(new_version(cfg), approved_builds_sha256=other)
    for _ in range(2):
        hd.clean_builds(cfg)
    assert old.exists()


def test_a_version_without_a_look_at_the_folders_does_not_hold_up_its_plan(install, monkeypatch):
    cfg, _ = install
    monkeypatch.setattr(hd.housekeep_space, "last_look", lambda folder: None)
    assert not hd.builds_unlisted(new_version(cfg))


def test_another_drive_in_the_place_of_the_listed_one_is_listed_anew(install, monkeypatch):
    """Same letter, same folders: what the user saw and could object to was on the drive before."""
    cfg, old = install
    record = hd.f(cfg, "BUILDS").with_suffix(".json")
    hd.clean_builds(dict(cfg, builds=dict(cfg["builds"], mode="report")))
    told = json.loads(record.read_text(encoding="utf-8"))
    assert told["listed"] and told["is"]
    told["is"] = {root: "another drive" for root in told["is"]}
    record.write_text(json.dumps(told))
    assert not hd.builds_due(cfg)
    assert "next run" in hd.clean_builds(cfg) and old.exists()
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()


@pytest.fixture
def second_root(install, monkeypatch):
    """A second project folder whose build uses the old build's object; SHUT[0]: from now on Windows lets nobody look there."""
    cfg, old = install
    root, shut, real = cfg["root"] / "more projects", [False], os.stat
    cache = root / "user/build/CMakeCache.txt"
    cache.parent.mkdir(parents=True)
    cache.write_text("CMAKE_HOME_DIRECTORY:INTERNAL={}\nOTHER:PATH={}\n".format((root / "user").as_posix(), old.as_posix()))
    cfg["builds"] = dict(cfg["builds"], roots=["projects", "more projects"])
    record = hd.f(cfg, "BUILDS").with_suffix(".json")
    record.write_text(json.dumps({"listed": [str(cfg["root"] / "projects"), str(root)], "by": hd.code_sha256(),
                                  "is": dict(here(cfg["root"] / "projects"), **here(root))}))

    def stat(path, *args, **kwargs):
        if shut[0] and not isinstance(path, int) and os.path.normcase(str(path)).startswith(os.path.normcase(str(root))):
            raise PermissionError(13, "closed", str(path))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(os, "stat", stat)
    return cfg, old, root, shut


def test_a_project_folder_that_can_be_read_shows_who_uses_a_build(second_root):
    cfg, old, _, _ = second_root
    hd.clean_builds(cfg)
    assert old.exists()


def test_a_project_folder_that_cannot_be_read_at_the_start_stops_the_cleaning(second_root):
    cfg, old, root, shut = second_root
    shut[0] = True
    try:                                                    # a newer Python asks less of Windows and still finds the build in there
        note = hd.clean_builds(cfg)
    except OSError as error:
        note = str(error)
    assert old.exists() and str(root) in note


def test_a_project_folder_that_cannot_be_read_by_the_time_of_the_fresh_search_stops_it_too(second_root, monkeypatch):
    cfg, old, root, shut = second_root
    cache, real = root / "user/build/CMakeCache.txt", hd.housekeep_builds.apply
    uses = cache.read_text()
    cache.write_text("")                                    # nobody uses it when the list is made

    def apply(*args, **kwargs):
        cache.write_text(uses)
        shut[0] = True
        return real(*args, **kwargs)
    monkeypatch.setattr(hd.housekeep_builds, "apply", apply)
    try:                                                    # on Windows the listing alone still finds the build in there
        said = hd.clean_builds(cfg)
    except OSError as error:
        said = str(error)
    assert old.exists() and str(root) in said


def test_what_went_before_a_folder_was_closed_is_told_with_the_reason(libraries, monkeypatch):
    cfg, folder = libraries
    cfg["builds"] = dict(cfg["builds"], libraries="delete")
    extra = folder.parent / "CMakeFiles/b.obj"
    extra.write_text("b" * 500)
    os.utime(extra, (NOW - 9 * DAY,) * 2)
    shut, real = cfg["root"] / "projects/shut", hd.housekeep_builds._entries
    shut.mkdir()

    def entries(path):
        if os.path.normcase(str(path)) == os.path.normcase(str(shut)) and not extra.exists():
            raise PermissionError("closed")
        return real(path)
    monkeypatch.setattr(hd.housekeep_builds, "_entries", entries)
    note = hd.clean_builds(cfg)
    assert note.startswith("deleted ") and "nothing more can go" in note and str(shut) in note
    assert not extra.exists() and (folder / "x64/lib/z.lib").exists() and str(shut) in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")


def test_a_build_whose_own_files_cannot_be_read_is_a_reason_that_is_told(install, monkeypatch):
    cfg, old = install
    real = hd.housekeep_builds._config_texts

    def texts(build):
        if "two" in str(build):
            raise PermissionError("closed")
        return real(build)
    monkeypatch.setattr(hd.housekeep_builds, "_config_texts", texts)
    with pytest.raises(OSError, match="nothing can be cleaned.*two"):
        hd.clean_builds(cfg)
    assert old.exists() and "Nothing can go now" in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")


def test_a_folder_that_stops_all_cleaning_is_told_to_the_user(install, monkeypatch, tmp_path):
    cfg, old = install
    shut, real = cfg["root"] / "projects/shut", hd.housekeep_builds._entries
    shut.mkdir()

    def entries(folder):
        if os.path.normcase(str(folder)) == os.path.normcase(str(shut)):
            raise PermissionError("closed")
        return real(folder)
    monkeypatch.setattr(hd.housekeep_builds, "_entries", entries)
    said = []
    for _day in range(2):                                   # the first plan goes by the last look; only the look right before deleting meets it
        with pytest.raises(OSError, match="no_builds_in") as told:
            hd.clean_builds(cfg)
        assert str(shut) in str(told.value) and old.exists()
        assert str(shut) in hd.f(cfg, "BUILDS").read_text(encoding="utf-8")
        said.append(hd.failed(cfg, "build cleanup", told.value))
    assert not said[0] and "nothing can be cleaned" in said[1]
    cfg["builds"] = dict(cfg["builds"], no_builds_in=[str(shut)])
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()


def test_a_project_folder_that_is_gone_holds_nothing_up(install):
    cfg, old = install
    cfg["builds"] = dict(cfg["builds"], roots=["projects", "never there"])
    assert "deleted" in hd.clean_builds(cfg) and not old.exists()
