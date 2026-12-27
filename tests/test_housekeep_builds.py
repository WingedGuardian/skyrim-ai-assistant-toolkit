"""Old compiler output: which build folders lose what the compiler makes again, and which never do."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import housekeep_builds as hb  # noqa: E402

DAY = 86400
NOW = 2_000_000_000.0
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = Path(os.path.realpath(self._tmp.name)) / "projects"
        self.top.mkdir()
        self.live = self.top.parent / "game" / "Plugins"
        self.live.mkdir(parents=True)
        self.cfg = {"mode": "delete", "roots": [str(self.top)], "keep_newest": 2, "idle_hours": 48,
                    "installed": [str(self.live)]}
        self.held = {}

    def tree(self, name, days, project="Core", dll=b"dll", where="build", files=()):
        """A CMake build folder of PROJECT, last written DAYS ago."""
        build = self.top / name / where
        made = {"CMakeCache.txt": "CMAKE_PROJECT_NAME:STATIC=%s\n" % project, "build.ninja": "rule x\n",
                "compile_commands.json": "[]", "CMakeFiles/core.dir/a.obj": "o" * 1000, "core.lib": "l" * 500,
                "core.pdb": "symbols", "build.log": "log", "vcpkg_installed/x64/lib/z.lib": "z" * 300,
                "vcpkg_installed/x64/bin/z.dll": "z" * 200, "_deps/fmt-src/fmt.h": "source"}
        made.update(dict(files))
        for rel, text in made.items():
            (build / rel).parent.mkdir(parents=True, exist_ok=True)
            (build / rel).write_text(text, encoding="utf-8")
        if dll is not None:
            (build / "core.dll").write_bytes(dll + name.encode())
        self.age(build, days)
        return build

    def age(self, build, days):
        for path in [p for p in build.rglob("*") if p.is_file()]:
            os.utime(path, (NOW - days * DAY,) * 2)

    def plan(self, **cfg):
        return hb.plan(dict(self.cfg, **cfg), protected=lambda p: self.held.get(str(p), ""), now=NOW)

    def goes(self, plan=None):
        return sorted(Path(t["path"]).parent.name for t in (plan or self.plan())["clean"])

    def why(self, build):
        return next(t["why"] for t in self.plan()["kept"] if t["path"] == str(build))


class WhichBuilds(Base):
    def test_a_project_keeps_its_newest_two_and_older_ones_go(self):
        for name, days in (("one", 3), ("two", 4), ("three", 5), ("four", 6)):
            self.tree(name, days)
        self.assertEqual(self.goes(), ["four", "three"])

    def test_projects_are_counted_apart(self):
        for name, days, project in (("a1", 3, "A"), ("a2", 4, "A"), ("b1", 5, "B"), ("b2", 6, "B")):
            self.tree(name, days, project)
        self.assertEqual(self.goes(), [])

    def test_a_build_written_within_the_idle_time_stays(self):
        for name, days in (("one", 0.1), ("two", 0.2), ("three", 1.9), ("four", 2.1)):
            self.tree(name, days)
        self.assertEqual(self.goes(), ["four"])

    def test_one_new_file_makes_the_whole_build_recent(self):
        for name, days in (("one", 3), ("two", 4), ("three", 5)):
            build = self.tree(name, days)
        for name in ("build.log", "CMakeFiles/core.dir/a.obj", "vcpkg_installed/x64/bin/z.dll"):
            os.utime(build / name, (NOW - 60,) * 2)
            self.assertNotIn("three", self.goes())
            self.age(build, 5)
        self.assertEqual(self.goes(), ["three"])

    def old_one(self, **kw):
        self.tree("one", 3)
        self.tree("two", 4)
        return self.tree("old", 9, **kw)

    def test_a_pinned_build_stays_wherever_the_pin_is(self):
        old = self.old_one()
        for place in (old, old.parent):
            (place / ".housekeep-keep").write_text("needed")
            os.utime(place / ".housekeep-keep", (NOW - 9 * DAY,) * 2)
            self.assertIn("pinned", self.why(old))
            (place / ".housekeep-keep").unlink()
        self.assertEqual(self.goes(), ["old"])

    def test_a_protected_build_stays_with_the_reason(self):
        old = self.old_one()
        self.held[str(old)] = "named in Live state"
        self.assertIn("named in Live state", self.why(old))

    def test_a_build_whose_file_is_installed_stays(self):
        old = self.old_one()
        (self.live / "core.dll").write_bytes((old / "core.dll").read_bytes())
        self.assertIn("installed", self.why(old))
        (self.live / "core.dll").write_bytes(b"dllXXX")                      # the same size, another file
        self.assertEqual(self.goes(), ["old"])

    def test_a_build_another_build_uses_stays(self):
        old = self.old_one()
        user = self.tree("user", 3, project="Other")
        for spelling in (str(old), str(old).replace("\\", "/"), str(old).replace("\\", "/").replace(":", "$:")):
            (user / "build.ninja").write_text("build x: cc %s/core.lib\n" % spelling)
            self.age(user, 3)
            self.assertIn("used by", self.why(old))

    def test_a_folder_with_a_similar_name_is_not_a_use(self):
        old = self.old_one()
        user = self.tree("user", 3, project="Other")
        (user / "build.ninja").write_text("build x: cc %s-2/core.lib\n" % old)
        self.age(user, 3)
        self.assertEqual(self.goes(), ["old"])

    def test_a_build_that_only_makes_libraries_stays(self):
        self.assertIn("libraries", self.why(self.old_one(dll=None)))

    def test_presets_below_one_build_folder_are_one_build(self):
        self.tree("one", 3)
        self.tree("two", 4)
        self.tree("old", 9, where="build/release")
        (self.top / "old/build/vcpkg_installed").mkdir()
        (self.top / "old/build/vcpkg_installed/y.lib").write_text("y")
        self.age(self.top / "old/build", 9)
        clean, = self.plan()["clean"]
        self.assertEqual(clean["path"], str(self.top / "old/build"))
        self.assertIn(str(self.top / "old/build/vcpkg_installed/y.lib"), [f[0] for f in clean["files"]])

    def test_worktrees_of_one_repository_are_one_project_and_clones_of_others_are_not(self):
        def git(where, *args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args], check=True,
                           capture_output=True, **NO_WINDOW)
        for repo in ("main", "elsewhere"):
            (self.top / repo).mkdir()
            git(self.top / repo, "init", "-q")
            (self.top / repo / ".gitignore").write_text("build/\n")
            git(self.top / repo, "add", "-A")
            git(self.top / repo, "commit", "-qm", "x")
        for name in ("w1", "w2"):
            git(self.top / "main", "worktree", "add", "-q", "--detach", str(self.top / name))
        for name, days in (("main", 9), ("w1", 3), ("w2", 4), ("elsewhere", 8)):
            self.tree(name, days)
        self.assertEqual(self.goes(), ["main"])


class WhichFiles(Base):
    def files(self, **kw):
        self.tree("one", 3)
        self.tree("two", 4)
        old = self.tree("old", 9, **kw)
        clean, = self.plan()["clean"]
        return {Path(f[0]).relative_to(old).as_posix() for f in clean["files"]}, clean

    def test_only_what_the_compiler_makes_again_goes(self):
        names, clean = self.files()
        self.assertEqual(names, {"CMakeFiles/core.dir/a.obj", "core.lib", "vcpkg_installed/x64/lib/z.lib",
                                 "vcpkg_installed/x64/bin/z.dll"})
        self.assertEqual(clean["bytes"], 2000)

    def test_saves_plugins_and_programs_stay_wherever_they_are(self):
        keep = {"CMakeFiles/a.ess": "s", "CMakeFiles/a.skse": "s", "vcpkg_installed/x.esp": "p", "CMakeFiles/t.exe": "e",
                "CMakeFiles/t.pdb": "p", "CMakeFiles/run.log": "l", "CMakeFiles/x/compile_commands.json": "[]"}
        names, _ = self.files(files=keep)
        self.assertEqual(names & set(keep), set())

    def test_a_file_git_tracks_stays(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.top / "old"), *args],
                           check=True, capture_output=True, **NO_WINDOW)
        (self.top / "old").mkdir()
        git("init", "-q")
        for name, days in (("one", 3), ("two", 4)):
            (self.top / name).mkdir()
            (self.top / name / ".git").write_text("gitdir: %s\n" % (self.top / "old/.git").as_posix())
            self.tree(name, days)
        old = self.tree("old", 9)
        git("add", "-f", "build/core.lib")
        clean, = self.plan()["clean"]
        self.assertNotIn(str(old / "core.lib"), [f[0] for f in clean["files"]])
        self.assertIn(str(old / "CMakeFiles/core.dir/a.obj"), [f[0] for f in clean["files"]])

    def test_nothing_behind_a_link_goes(self):
        outside = self.top.parent / "elsewhere"
        outside.mkdir()
        (outside / "theirs.obj").write_text("x")
        self.tree("one", 3)
        self.tree("two", 4)
        old = self.tree("old", 9)
        link = old / "CMakeFiles" / "link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True, **NO_WINDOW)
        else:
            link.symlink_to(outside, target_is_directory=True)
        plan = self.plan()
        self.assertFalse([f for t in plan["clean"] for f in t["files"] if "theirs" in f[0]])
        hb.apply(plan, dict(self.cfg), protected=lambda p: "", now=NOW)
        self.assertTrue((outside / "theirs.obj").exists())


class Deleting(Base):
    def setUp(self):
        super().setUp()
        self.tree("one", 3)
        self.tree("two", 4)
        self.old = self.tree("old", 9)
        self.doc = json.loads(json.dumps(self.plan()))                       # as it is read back from a file

    def apply(self, doc=None, **cfg):
        return hb.apply(doc or self.doc, dict(self.cfg, **cfg), protected=lambda p: self.held.get(str(p), ""), now=NOW)

    def left(self):
        return {p.relative_to(self.old).as_posix() for p in self.old.rglob("*") if p.is_file()}

    def test_the_planned_files_are_deleted_and_the_rest_stays(self):
        done = self.apply()
        self.assertEqual((done["files"], done["bytes"], done["left"]), (4, 2000, []))
        self.assertEqual(self.left(), {"CMakeCache.txt", "build.ninja", "compile_commands.json", "core.pdb", "core.dll",
                                       "build.log", "_deps/fmt-src/fmt.h"})

    def test_nothing_is_deleted_unless_the_user_switched_it_on(self):
        for mode in ("report", "off", "", None, "Delete ", True):
            done = self.apply(mode=mode)
            self.assertEqual(done["files"], 0)
        self.assertEqual(hb.DEFAULTS["mode"], "report")
        self.assertEqual(len(self.left()), 11)

    def test_a_build_used_since_the_plan_stays_whole(self):
        (self.old / "CMakeFiles/new.obj").write_text("x")
        os.utime(self.old / "CMakeFiles/new.obj", (NOW - 60,) * 2)
        done = self.apply()
        self.assertEqual(done["files"], 0)
        self.assertIn("written", done["left"][0][1])

    def test_a_build_protected_since_the_plan_stays_whole(self):
        self.held[str(self.old)] = "named in Live state"
        self.assertEqual(self.apply()["files"], 0)

    def test_a_changed_file_stays(self):
        (self.old / "core.lib").write_text("another")
        os.utime(self.old / "core.lib", (NOW - 9 * DAY,) * 2)
        done = self.apply()
        self.assertEqual(done["files"], 3)
        self.assertTrue((self.old / "core.lib").exists())

    def test_a_plan_that_names_anything_else_deletes_nothing_of_it(self):
        other = self.top / "one" / "build" / "core.lib"
        source = self.old.parent / "main.cpp"
        source.write_text("x")
        doc = json.loads(json.dumps(self.doc))
        for path in (other, source, self.old / "core.dll", self.old / ".." / "main.cpp"):
            info = path.stat()
            doc["clean"][0]["files"].append([str(path), info.st_size, info.st_mtime_ns])
        self.assertEqual(self.apply(doc)["files"], 4)
        self.assertTrue(other.exists() and source.exists() and (self.old / "core.dll").exists())


if __name__ == "__main__":
    unittest.main()
