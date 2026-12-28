"""A search through all work folders does not keep them; a read by a build, a script or a person does (2026-12-28: 75 of 76 GiB
that nobody had written to for a week stayed because agents had searched the folders)."""
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import housekeep as h  # noqa: E402
import housekeep_daily as hd  # noqa: E402

reads = h.housekeep_reads
windows_only = pytest.mark.skipif(os.name != "nt", reason="planning tells searches apart on Windows only")
NAMES = "abcdefgh"


def test_many_folders_read_within_minutes_are_a_search_and_so_are_the_minutes_around_it():
    assert reads.searches([{100}] * 20 + [{500}] * 19 + [set()] * 30) == {99, 100, 101}


@pytest.mark.parametrize("folders, read, search", [(8, 5, True), (8, 4, False), (4, 4, False), (12, 6, True), (12, 5, False),
                                                   (400, 20, True), (400, 19, False)])
def test_how_many_folders_make_a_search(folders, read, search):
    assert bool(reads.searches([{7}] * read + [set()] * (folders - read))) is search


def test_the_last_use_is_the_last_read_outside_a_search():
    assert reads.last_use([10, 20, 30], {29, 30, 31}, 30 * 600 + 5) == 21 * 600
    assert reads.last_use([30], {30}, 30 * 600 + 5) == 0
    assert reads.last_use([10, 30], set(), 30 * 600 + 5) == 30 * 600 + 5, "never later than the read itself"
    assert reads.last_use([10], {10}, 30 * 600 + 5) == 30 * 600 + 5, "a read that is not among the windows"


@pytest.mark.parametrize("text, named", [
    (r'python "C:\Game\out\tool\run.py"', True), ("c:/game//out/tool", True), ("cd /d c:\\game & python out\\tool\\run.py", True),
    ("C:/Game/out/tool-2/run.py", False), ("C:/Game/out/tool.old", False), ("C:/Game/without/tool/run.py", False),
    ("C:/Game/out/my&amp;tool", False), ("tool", False), ("C:/Gäme/out/tool/run.py", True)])
def test_a_command_names_a_folder(text, named):
    assert reads.names(reads.plain(text), Path("C:/Game/out/tool")) is named


def test_an_escaped_name_in_a_scheduled_task_is_found():
    assert reads.names(reads.plain("<Arguments>C:\\Game\\out\\this &amp; that\\run.py"), Path("C:/Game/out/this & that"))


@pytest.mark.parametrize("text", [r"bash C:/Game/out/my\ tool/run.sh", r"C:\Game\out\my tool",
                                  json.dumps(r"bash C:/Game/out/my\ tool/run.sh")])
def test_a_name_with_a_space_is_found_as_a_shell_writes_it(text):
    assert reads.names(reads.plain(text), Path("C:/Game/out/my tool"))


def test_a_folder_configured_with_dots_is_found_under_its_real_name(tmp_path):
    asked = reads.Users(tmp_path, [tmp_path / "game/../out/lib"], [build(tmp_path, "project/build", tmp_path / "out/lib/x.lib")],
                        lambda path: [(path / "CMakeCache.txt").read_text()])
    assert asked.building(tmp_path / "game/../out/lib")


def test_preparing_a_large_text_takes_little_more_memory_than_the_text():
    import tracemalloc
    text = "c:/a/b/c/d/e " * 100_000                         # a slash every other letter took fifteen times its size
    tracemalloc.start()
    reads.plain(text)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 5 * len(text)


def users(tmp_path, builds, monkeypatch=None, texts=lambda build: [(build / "CMakeCache.txt").read_text()]):
    return reads.Users(tmp_path, [tmp_path / "out/lib", tmp_path / "out/lib two", tmp_path / "out/deep/er"], builds, texts)


def build(tmp_path, where, uses):
    path = tmp_path / where
    path.mkdir(parents=True)
    (path / "CMakeCache.txt").write_text("LIB:FILEPATH={}\n".format(uses))
    return str(path)


def test_a_build_elsewhere_keeps_what_it_names(tmp_path):
    asked = users(tmp_path, [build(tmp_path, "project/build", tmp_path / "out/lib/x/lib.lib"),
                             build(tmp_path, "other/build", (tmp_path / "out/deep/er").as_posix())])
    assert str(tmp_path / "project/build") in asked.building(tmp_path / "out/lib")
    assert str(tmp_path / "other/build") in asked.building(tmp_path / "out/deep/er")
    assert asked.building(tmp_path / "out/lib two") == ""


def test_a_folder_name_with_a_space_is_found_in_a_build(tmp_path):
    asked = users(tmp_path, [build(tmp_path, "project/build", tmp_path / "out/lib two/lib.lib")])
    assert asked.building(tmp_path / "out/lib two")


def test_a_build_that_names_a_neighbour_does_not_keep_the_folder(tmp_path):
    assert users(tmp_path, [build(tmp_path, "project/build", tmp_path / "out/lib-2/lib.lib")]).building(tmp_path / "out/lib") == ""


def test_a_build_inside_the_folder_does_not_keep_it(tmp_path):
    asked = users(tmp_path, [build(tmp_path, "out/lib/build", tmp_path / "out/lib/src")])
    assert asked.building(tmp_path / "out/lib") == ""


def test_an_unfinished_search_for_builds_or_an_unreadable_build_keeps_everything(tmp_path):
    assert users(tmp_path, None).building(tmp_path / "out/lib")

    def unreadable(_build):
        raise PermissionError("no")
    there = build(tmp_path, "project/build", "")
    assert "could not be read" in users(tmp_path, [there], texts=unreadable).building(tmp_path / "out/lib")
    assert users(tmp_path, [str(tmp_path / "gone")], texts=unreadable).building(tmp_path / "out/lib") == "", "deleted since"


def test_what_cannot_be_asked_about_programs_keeps_everything(tmp_path, monkeypatch):
    def silent(*command):
        raise OSError("no answer")
    monkeypatch.setattr(reads, "_output", silent)
    assert "no answer" in users(tmp_path, []).running(tmp_path / "out/lib")
    monkeypatch.setattr(reads, "_output", lambda *command: "nothing")
    assert users(tmp_path, []).running(tmp_path / "out/lib") == ""
    assert users(tmp_path, []).running(tmp_path / "out/\u017c") != "", "a name that may be spelled otherwise there"
    assert users(tmp_path, []).running(tmp_path / "\u017c/out/lib") == "", "its last two names are enough to look for"


@pytest.mark.parametrize("place", [".claude/settings.json", ".codex/config.toml"])
def test_a_hook_in_an_agents_settings_keeps_the_folder_it_runs_from(tmp_path, monkeypatch, place):
    monkeypatch.setattr(reads, "_output", lambda *command: "nothing")
    (tmp_path / place).parent.mkdir()
    (tmp_path / place).write_text(json.dumps({"command": "python " + str(tmp_path / "out/lib/hook.py")}))
    assert place in users(tmp_path, []).running(tmp_path / "out/lib")


@windows_only
def test_this_computers_tasks_and_programs_can_be_asked():
    texts = dict(reads.system_texts(Path("C:/nowhere"), home=Path("C:/nowhere")))
    assert "<task" in texts["a scheduled task"] and reads.names(texts["a running program"], sys.executable)


@windows_only
def test_a_running_programs_long_command_line_is_read_whole(tmp_path):
    folder = tmp_path / "out/lib"
    command = [sys.executable, "-c", "import time; time.sleep(60)", *["x" * 60] * 8, str(folder / "server.py")]
    child = subprocess.Popen(command, creationflags=0x08000000)
    try:
        assert reads.names(dict(reads.system_texts(Path("C:/nowhere"), home=Path("C:/nowhere")))["a running program"], folder)
    finally:
        child.kill()
        child.wait()


@pytest.fixture
def work(tmp_path, monkeypatch):
    """Eight finished folders, all read by one search five hours ago, and a finished search for builds that found none."""
    nas = tmp_path / "nas"
    nas.mkdir()
    (nas / ".housekeep-archive").write_text("")
    cfg = dict(h.DEFAULTS, root=tmp_path / "game", live_roots=[], agent_output=["out"], archive_root=str(nas), archive_named=True,
               approved_sha256="", limit_gib=0)
    now, old = time.time(), time.time() - 40 * 86400
    for name in NAMES:
        path = tmp_path / "game/out" / name / "data.txt"
        path.parent.mkdir(parents=True)
        path.write_text("a line\n" * 2000)
        (path.parent / "tool.py").write_text("pass\n" * 500)
        os.utime(path, (now - 5 * 3600, old))
        os.utime(path.parent / "tool.py", (old, old))
        os.utime(path.parent, (old, old))
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    monkeypatch.setattr(h, "reads_recorded", lambda folder: True)
    said = {"schtasks": "nothing", "powershell": "nothing"}
    monkeypatch.setattr(reads, "_output", lambda command, *rest: said[command])
    monkeypatch.setattr(reads.Path, "home", lambda: tmp_path / "home")
    looked(cfg, [])
    return cfg, said


def looked(cfg, builds, days_ago=0, roots=None):
    hd._diag(cfg).mkdir(parents=True, exist_ok=True)
    hd.housekeep_space._write(hd._diag(cfg), hd.housekeep_space.LOOK_FILE,
                              dict(roots=hd.housekeep_space._root_keys(hd.watched(cfg)) if roots is None else roots, tops=[],
                                   items=[], began=time.time() - days_ago * 86400, vcpkg=[], cmake=builds))


def archived(cfg):
    hd.run(cfg)
    doc = json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8"))
    return {Path(a["path"]).name: a for a in doc["actions"] if a["class"] == "archive"}


@windows_only
def test_folders_that_only_a_search_read_are_archived(work):
    assert sorted(archived(work[0])) == list(NAMES)


@windows_only
@pytest.mark.parametrize("hours", [3, 7], ids=["after the search", "before the search"])
def test_a_folder_that_was_also_read_by_itself_stays(work, hours):
    path = work[0]["root"] / "out/c/tool.py"
    os.utime(path, (time.time() - hours * 3600, path.stat().st_mtime))
    assert sorted(archived(work[0])) == list(NAMES.replace("c", ""))


@windows_only
def test_a_folder_a_build_elsewhere_names_stays_while_reads_are_recent(work, tmp_path):
    looked(work[0], [build(tmp_path, "project/build", work[0]["root"] / "out/c/lib.lib")])
    assert sorted(archived(work[0])) == list(NAMES.replace("c", ""))


@windows_only
@pytest.mark.parametrize("who", ["schtasks", "powershell"])
def test_a_folder_a_scheduled_task_or_a_program_names_stays(work, who):
    work[1][who] = "python " + str(work[0]["root"] / "out/c/tool.py")
    assert sorted(archived(work[0])) == list(NAMES.replace("c", ""))


@windows_only
def test_a_folder_with_a_build_of_its_own_is_not_kept_by_housekeeps_own_look_into_it(work):
    inside = build(work[0]["root"], "out/c/build", "somewhere")
    old = time.time() - 40 * 86400
    for path in (Path(inside) / "CMakeCache.txt", Path(inside), Path(inside).parent):
        os.utime(path, (old, old))
    looked(work[0], [inside])
    assert sorted(archived(work[0])) == list(NAMES)


@windows_only
@pytest.mark.parametrize("age, goes", [(0, False), (3, True)], ids=["read lately", "not read for long"])
def test_what_a_build_elsewhere_names_goes_once_nobody_has_read_it_for_long(work, tmp_path, age, goes):
    looked(work[0], [build(tmp_path, "project/build", work[0]["root"] / "out/c/lib.lib")])
    path = work[0]["root"] / "out/c/data.txt"
    if age:
        os.utime(path, (time.time() - age * 86400, path.stat().st_mtime))
    assert ("c" in archived(work[0])) is goes


@windows_only
@pytest.mark.parametrize("look", [dict(days_ago=4), dict(roots=[])], ids=["old", "of other folders"])
def test_an_old_search_for_builds_or_one_of_other_folders_does_not_count(work, look):
    looked(work[0], [], **look)
    assert archived(work[0]) == {}
    assert "every recent read keeps its folder" in hd.f(work[0], "LOG").read_text(encoding="utf-8"), "and the log says why"


@windows_only
def test_a_read_between_the_first_look_and_the_plan_keeps_the_folder(work, monkeypatch):
    real, path = h.archive_facts, work[0]["root"] / "out/c/tool.py"

    def read_first(folder, *more):
        if folder.name == "c":
            os.utime(path, (time.time(), path.stat().st_mtime))
        return real(folder, *more)
    monkeypatch.setattr(h, "archive_facts", read_first)
    assert sorted(archived(work[0])) == list(NAMES.replace("c", ""))


@windows_only
@pytest.mark.parametrize("missing", ["look", "answer"])
def test_without_a_finished_search_for_builds_or_an_answer_from_windows_every_read_counts(work, monkeypatch, missing):
    if missing == "look":
        (hd._diag(work[0]) / hd.housekeep_space.LOOK_FILE).unlink()
    else:
        def silent(*command):
            raise OSError("no answer")
        monkeypatch.setattr(reads, "_output", silent)
    assert archived(work[0]) == {}


@windows_only
def test_a_veto_longer_than_reads_are_remembered_counts_every_read(work):
    work[0]["read_veto_hours"] = 100
    assert archived(work[0]) == {}


@windows_only
@pytest.mark.parametrize("change, answer", [("nothing", ""), ("read again", "something read here"), ("a task", "a scheduled task names it")])
def test_archiving_lets_only_the_search_pass_that_the_plan_knew(work, change, answer):
    cfg, said = work
    action = archived(cfg)["c"]
    path = cfg["root"] / "out/c/tool.py"
    if change == "read again":
        os.utime(path, (time.time() - 60, path.stat().st_mtime))
    elif change == "a task":
        said["schtasks"] = str(path)
    why = h.check(action, cfg, h.Guard(cfg), time.time())
    assert answer in why if answer else why == ""


@windows_only
@pytest.mark.parametrize("value", [9e99, "yes", None, -1])
def test_a_plan_with_an_impossible_last_read_is_refused(work, value):
    cfg, _ = work
    action = dict(archived(cfg)["c"], searched=value)
    assert "makes no sense" in h.check(action, cfg, h.Guard(cfg), time.time())


@windows_only
@pytest.mark.parametrize("name, stays", [("OpenRouter.yaml", True), (".env", True), (".env.local", True), (".nexus_api_key", True),
                                         ("server.pem", True), ("environment.yaml", False), ("keyboard.txt", False)])
def test_a_folder_with_a_file_of_keys_is_not_archived(work, name, stays):
    """The archive may be a share that others can open."""
    folder = work[0]["root"] / "out/c"
    (folder / name).write_text("x")
    old = time.time() - 40 * 86400
    for path in (folder / name, folder):
        os.utime(path, (old, old))
    assert ("c" not in archived(work[0])) is stays


def test_the_archive_helper_can_be_loaded_from_several_threads_at_once(monkeypatch):
    """The search for old builds reads through it from four threads; one got the module before it had any functions."""
    monkeypatch.setattr(h, "_ARCHIVE_MODULE", None)
    start = threading.Barrier(8)

    def ask(_):
        start.wait()
        return callable(getattr(h._archive_module(), "open_unrecorded", None))
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(ask, range(8)))


@windows_only
def test_rules_that_delete_single_files_still_count_a_search_as_use(work):
    cfg, _ = work
    cfg.update(archive_enabled=False, min_bytes=1000)
    hd.run(cfg)
    assert json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8"))["actions"] == []
