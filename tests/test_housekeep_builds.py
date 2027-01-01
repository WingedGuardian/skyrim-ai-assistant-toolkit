"""Old compiler output: which build folders lose what the compiler makes again, and which never do."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import housekeep_builds as hb  # noqa: E402

DAY = 86400
NOW = 2_000_000_000.0
PIN = ".housekeep-keep"
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


class Base(unittest.TestCase):
    def setUp(self):
        expanded = mock.patch.object(hb, "EXPANDED", True)                  # the rules are the same everywhere; see its own test
        expanded.start()
        self.addCleanup(expanded.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = Path(os.path.realpath(self._tmp.name)) / "my projects"
        self.top.mkdir()
        self.live = self.top.parent / "game" / "Plugins"
        self.live.mkdir(parents=True)
        self.cfg = {"mode": "delete", "roots": [str(self.top)], "keep_newest": 2, "idle_hours": 48,
                    "installed": [str(self.live)]}
        self.held = {}
        self.git(self.top, "init", "-q")                                    # its folders are one project

    @staticmethod
    def git(where, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args], check=True,
                       capture_output=True, **NO_WINDOW)

    @staticmethod
    def closed(folder):
        """FOLDER answers nobody, not even whether it is there."""
        real, there = hb._entries, os.path.lexists

        def entries(path):
            if Path(path) == folder:
                raise PermissionError("closed")
            return real(path)
        both = mock.patch.multiple(hb, _entries=entries)
        also = mock.patch.object(hb.os.path, "lexists", lambda path: Path(path) != folder and there(path))

        class Both:
            def __enter__(self):
                both.start(), also.start()

            def __exit__(self, *_):
                both.stop(), also.stop()
        return Both()

    @staticmethod
    def link(link, folder):
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(folder)], check=True, capture_output=True, **NO_WINDOW)
        else:
            link.symlink_to(folder, target_is_directory=True)

    def tree(self, name, days, project="Core", dll=b"dll", where="build", files=(), source=None, vcpkg=None, cache="", shop=None):
        """A CMake build folder of PROJECT, last written DAYS ago, with its source folder above it. One of up to four days is
        there to be among the newest two, and has no workshop of vcpkg unless SHOP."""
        build = self.top / name / where
        source = self.top / name if source is None else source
        vcpkg = build / "vcpkg_installed" if vcpkg is None else vcpkg
        if source:
            source.mkdir(parents=True, exist_ok=True)
            (source / "CMakeLists.txt").write_text("project(x)")
        made = {"CMakeCache.txt": "CMAKE_PROJECT_NAME:STATIC=%s\nCMAKE_HOME_DIRECTORY:INTERNAL=%s\n"
                                  "VCPKG_INSTALLED_DIR:PATH=%s\n%s" % (project, str(source).replace("\\", "/"),
                                                                      str(vcpkg).replace("\\", "/"), cache),
                "build.ninja": "rule x\n", "compile_commands.json": "[]", "CMakeFiles/core.dir/a.obj": "o" * 1000,
                "CMakeFiles/core.dir/pch.pch": "p" * 500, "core.lib": "l", "core.pdb": "symbols", "build.log": "log",
                "_deps/fmt-src/fmt.h": "source", "_deps/fmt-src/lib/prebuilt.lib": "theirs"}
        made.update(dict(files))
        for rel, text in made.items():
            (build / rel).parent.mkdir(parents=True, exist_ok=True)
            (build / rel).write_text(text, encoding="utf-8")
        for rel, text in (("vcpkg/status", ""), ("x64/lib/z.lib", "z"), ("vcpkg/blds/zlib/z.obj", "z" * 300),
                          ("vcpkg/pkgs/zlib_x64/lib/z.lib", "z" * 200))[:None if (days > 4 if shop is None else shop) else 2]:
            (vcpkg / rel).parent.mkdir(parents=True, exist_ok=True)
            (vcpkg / rel).write_text(text)
        if dll is not None:
            (build / "core.dll").write_bytes(dll + name.encode())
        self.age(build, days)
        self.age(vcpkg, days)
        return build

    def age(self, build, days):
        for path in [p for p in build.rglob("*") if p.is_file()]:
            os.utime(path, (NOW - days * DAY,) * 2)

    def plan(self, **cfg):
        return hb.plan(dict(self.cfg, **cfg), protected=lambda p: self.held.get(str(p), ""), now=NOW)

    def goes(self, plan=None):
        return sorted(Path(t["path"]).parent.name for t in (plan or self.plan())["clean"] if not t["newest"])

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
        for name in ("build.log", "core.pdb", "_deps/fmt-src/fmt.h", "CMakeFiles/core.dir/a.obj", "vcpkg_installed/vcpkg/blds/zlib/z.obj"):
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
        (old / "clone" / ".git").mkdir(parents=True)
        for place in (old, old.parent, old / "CMakeFiles" / "core.dir", old / "_deps" / "fmt-src", old / "clone"):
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
        for spelling in (str(old), old.as_posix(), old.as_posix().replace(":", "$:").replace(" ", "$ ")):
            (user / "build.ninja").write_text("build x: cc %s/core.lib\n" % spelling)
            self.age(user, 3)
            self.assertIn("used by", self.why(old))

    def test_a_build_named_without_a_closing_slash_is_used_too(self):
        old = self.old_one()
        self.tree("user", 3, project="Other", cache="Core_DIR:PATH=%s\n" % str(old).replace("\\", "/"))
        self.assertIn("used by", self.why(old))

    def test_a_use_in_the_files_of_a_build_with_several_configurations_counts(self):
        old = self.old_one()
        self.tree("user", 3, project="Other", files={"CMakeFiles/impl-Release.ninja": "build x: cc %s/a.obj" % old.as_posix()})
        self.assertIn("used by", self.why(old))

    def test_what_vcpkg_builds_for_itself_is_no_build_and_no_user(self):
        beside = self.top / "old" / "build" / "vcpkg_installed"
        old = self.old_one(where="build/release", vcpkg=beside)
        for inner in (beside / "vcpkg/blds/detect_compiler/x64-rel", self.top / "tools/buildtrees/zlib/x64-rel"):
            inner.mkdir(parents=True)
            (inner / "CMakeCache.txt").write_text("CMAKE_PROJECT_NAME:STATIC=z\nX:PATH=%s\n" % old.as_posix())
            self.age(inner, 9)
        plan = self.plan()
        self.assertEqual([row["path"] for row in plan["clean"]], [str(old)])
        self.assertEqual(len(plan["kept"]), 2)
        self.assertTrue([f for f in plan["clean"][0]["files"] if "detect_compiler" in f[0]])

    def test_a_folder_with_a_similar_name_is_not_a_use(self):
        old = self.old_one()
        for near in ("%s-2/core.lib", "%s2", "%s.bak/x"):
            user = self.tree("user", 3, project="Other")
            (user / "build.ninja").write_text("build x: cc " + near % old)
            self.age(user, 3)
            self.assertEqual(self.goes(), ["old"])

    def test_a_search_that_read_every_file_does_not_make_a_build_look_used(self):
        old = self.old_one()
        path = old / "CMakeFiles/core.dir/pch.pch"
        os.utime(path, (NOW - 60, NOW - 9 * DAY))
        self.assertEqual([row["path"] for row in self.plan()["clean"]], [str(old)])

    def test_a_mark_above_the_configured_folder_counts(self):
        old = self.old_one()
        (self.top.parent / PIN).write_text("")
        self.assertIn("pinned", self.why(old))

    def test_a_build_without_its_source_stays(self):
        old = self.old_one()
        (old.parent / "CMakeLists.txt").unlink()
        self.assertIn("source folder is gone", self.why(old))

    def test_a_build_inside_its_own_source_folder_stays(self):
        self.tree("one", 3)
        self.tree("two", 4)
        repo = self.top / "vendored"
        self.tree("vendored", 9, where=".", source=repo, files={"CMakeFiles/theirs.obj": "x"})
        self.assertIn("own source folder", self.why(repo))

    def test_unrelated_builds_below_a_folder_called_build_are_judged_one_by_one(self):
        for name, days in (("build/a", 3), ("build/b", 4), ("build/c", 9)):
            self.tree(name, days, project=name, where=".", source=self.top / "src")
        self.assertEqual(self.goes(), [])

    def test_a_root_given_twice_or_inside_another_counts_a_build_once(self):
        for name, days in (("one", 3), ("two", 4)):
            self.tree(name, days)
        for roots in ([self.top, self.top], [self.top, self.top / "one" / ".."], [self.top, self.top / "two"]):
            plan = self.plan(roots=[str(r) for r in roots])
            self.assertEqual((self.goes(plan), len(plan["kept"])), ([], 2))
        self.tree("old", 9)
        (self.top / PIN).write_text("all of it")
        for roots in ([self.top, self.top / "old"], [self.top / "old", self.top]):
            self.assertEqual(self.goes(self.plan(roots=[str(r) for r in roots])), [])

    def test_a_root_reached_through_a_link_as_well_counts_a_build_once(self):
        for name, days in (("one", 3), ("two", 4)):
            self.tree(name, days)
        link = self.top.parent / "again"
        self.link(link, self.top)
        self.assertEqual(self.goes(self.plan(roots=[str(self.top), str(link)])), [])

    def test_a_repository_that_does_not_answer_keeps_the_build(self):
        old = self.old_one()
        (old.parent / ".git").write_text("gitdir: nowhere")
        self.assertIn("does not answer", self.why(old))

    def test_a_clock_set_back_keeps_everything(self):
        for name in ("one", "two", "three"):
            self.tree(name, -5)
        self.assertEqual(self.goes(), [])

    def test_worktrees_of_one_repository_are_one_project_and_clones_of_others_are_not(self):
        for repo in ("main", "elsewhere"):
            (self.top / repo).mkdir()
            self.git(self.top / repo, "init", "-q")
            (self.top / repo / ".gitignore").write_text("build/\n")
            self.git(self.top / repo, "add", "-A")
            self.git(self.top / repo, "commit", "-qm", "x")
        for name in ("w1", "w2"):
            self.git(self.top / "main", "worktree", "add", "-q", "--detach", str(self.top / name))
        for name, days in (("main", 9), ("w1", 3), ("w2", 4), ("elsewhere", 8)):
            self.tree(name, days)
        self.assertEqual(self.goes(), ["main"])

    def test_without_a_repository_only_builds_of_one_source_folder_are_one_project(self):
        shutil.rmtree(self.top / ".git", onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
        for name, days in (("one", 3), ("two", 4), ("three", 9)):
            self.tree(name, days)
        self.assertEqual(self.goes(), [])
        for name, days in (("b1", 5), ("b2", 6), ("b3", 9)):
            self.tree("src", days, where=name)
        self.assertEqual([Path(row["path"]).name for row in self.plan()["clean"] if not row["newest"]], ["b3"])


class NewestBuilds(Base):
    """They keep everything a compile needs, and lose only what vcpkg had to build the finished libraries with."""
    SHOP = {"vcpkg_installed/vcpkg/blds/zlib/z.obj", "vcpkg_installed/vcpkg/pkgs/zlib_x64/lib/z.lib"}

    def shop(self, build, **cfg):
        return {Path(f[0]).relative_to(build).as_posix() for t in self.plan(**cfg)["clean"] if t["path"] == str(build) for f in t["files"]}

    def test_after_the_idle_time_only_vcpkgs_workshop_goes(self):
        one, two = self.tree("one", 3, shop=True), self.tree("two", 4, shop=True)
        self.assertEqual((self.shop(one), self.shop(two)), (self.SHOP, self.SHOP))
        done = hb.apply(self.plan(), dict(self.cfg), protected=lambda p: "", now=NOW)
        self.assertEqual((done["files"], done["bytes"], done["left"]), (4, 1000, []))
        for build in (one, two):
            for rel in ("CMakeFiles/core.dir/a.obj", "CMakeFiles/core.dir/pch.pch", "core.lib", "vcpkg_installed/x64/lib/z.lib", "vcpkg_installed/vcpkg/status"):
                self.assertTrue((build / rel).exists(), rel)

    def test_their_workshop_keeps_its_normal_time_while_older_builds_go_sooner(self):
        """Below the free-space goal older builds may go after six hours. The newest are still in use: nothing about them changes."""
        below = {"hours": lambda root: 6, "short": lambda root: False}
        one, two, old = self.tree("one", 49 / 24, shop=True), self.tree("two", 50 / 24, shop=True), self.tree("old", 51 / 24)
        doc = self.plan(**below)
        self.assertEqual((self.shop(one, **below), self.shop(two, **below)), (self.SHOP, self.SHOP), "the normal time is over")
        for build, hours in ((one, 30), (two, 31), (old, 32)):
            self.age(build, hours / 24)
        later = self.plan(**below)
        self.assertEqual([row["path"] for row in later["clean"]], [str(old)])
        self.assertIn("48 hours", next(row["why"] for row in later["kept"] if row["path"] == str(one)))
        done = hb.apply(doc, dict(self.cfg, **below), protected=lambda p: "", now=NOW)
        self.assertEqual({path for path, _ in done["left"] if "build" == Path(path).name}, {str(one), str(two)})
        self.assertTrue(all((build / rel).exists() for build in (one, two) for rel in self.SHOP))

    def test_one_that_goes_for_lack_of_room_goes_whole_after_a_day(self):
        one, two = self.tree("one", 30 / 24, shop=True), self.tree("two", 31 / 24, shop=True)
        full = {"hours": lambda root: 6, "short": lambda root: True}
        for build in (one, two):
            self.assertLess(self.SHOP | {"CMakeFiles/core.dir/a.obj"}, self.shop(build, **full))

    def test_one_used_again_right_before_it_would_go_for_lack_of_room_stays(self):
        """Something wrote there eight hours ago, seen only by the last look. The day of rest counts there as well, not the six hours of an old build."""
        one, real, looks = self.tree("one", 30 / 24, shop=True), hb._study, []
        full = dict(self.cfg, hours=lambda root: 6, short=lambda root: True)
        doc = hb.plan(full, now=NOW)

        def study(path, *args):
            looks.append(path)
            if len(looks) == 2:                             # the first is the one of the new plan
                os.utime(one / "CMakeCache.txt", (NOW - 8 * 3600,) * 2)
            return real(path, *args)
        with mock.patch.object(hb, "_study", study):
            done = hb.apply(doc, full, now=NOW)
        self.assertEqual((len(looks), done["files"], done["left"]), (2, 0, [(str(one), "written to within 24 hours")]))

    def test_what_a_debugger_shows_of_the_libraries_stays(self):
        """Their objects point at the sources in blds, and some at a .pdb there: without them a crash shows no source."""
        kept = ("blds/zlib/src/v1-abc/z.c", "blds/zlib/x64-rel/z.pdb", "pkgs/zlib_x64/lib/z.PDB")
        goes = ("blds/zlib/x64-rel/src/z.obj", "blds/zlib/install.log", "pkgs/zlib_x64/src/z.c", "blds/src/x64-rel/z.obj")
        files = {"vcpkg_installed/vcpkg/" + rel: "x" for rel in kept + goes}
        one = self.tree("one", 3, shop=True, files=files)
        self.assertEqual(self.shop(one), self.SHOP | {"vcpkg_installed/vcpkg/" + rel for rel in goes})
        self.tree("two", 4)
        old = self.tree("old", 9, files=files)
        self.assertEqual(self.shop(old) & set(files), set(files), "an older build is not debugged any more")

    def test_a_rule_about_files_that_stay_anyway_does_not_hold_the_workshop(self):
        one = self.tree("one", 3, shop=True)
        for held in (one / "CMakeFiles/core.dir/a.obj",):
            self.held[str(held)] = "protected_globs"
        plan = self.plan()
        self.assertEqual(self.shop(one), self.SHOP)
        done = hb.apply(plan, dict(self.cfg), protected=lambda p: self.held.get(str(p), ""), now=NOW)
        self.assertEqual((done["files"], done["left"]), (2, []))
        self.held[str(one / "vcpkg_installed/vcpkg/blds/zlib/z.obj")] = "protected_globs"
        self.assertEqual(self.shop(one), set())

    def test_the_size_of_a_build_that_stays_is_all_a_compiler_would_make_again(self):
        self.tree("fresh", 1, shop=True)
        build = self.tree("one", 3)
        self.assertEqual({Path(t["path"]).parent.name: t["bytes"] for t in self.plan()["kept"]}, {"fresh": 2000, "one": 1500})
        self.assertIn("newest 2", self.why(build))

    def test_every_other_reason_to_stay_holds_for_the_workshop_too(self):
        self.assertEqual(self.shop(self.tree("fresh", 1, shop=True)), set())
        pinned = self.tree("pinned", 3, shop=True, project="P")
        (pinned / PIN).write_text("mine")
        self.age(pinned, 3)
        self.assertEqual(self.shop(pinned), set())
        held = self.tree("held", 3, shop=True, project="H")
        self.held[str(held)] = "holds a save"
        self.assertEqual(self.shop(held), set())
        used = self.tree("used", 3, shop=True, project="U")
        self.tree("user", 9, project="V", files={"build.ninja": "build x: cc %s/core.lib" % str(used).replace("\\", "/")})
        self.assertEqual(self.shop(used), set())
        shared = self.tree("lender", 3, shop=True, project="L")
        self.tree("borrower", 9, project="B", vcpkg=shared / "vcpkg_installed")
        self.assertEqual(self.shop(shared), set())

    def test_one_without_a_workshop_is_kept_whole_and_says_why(self):
        build = self.tree("one", 3, shop=True)
        shutil.rmtree(build / "vcpkg_installed")
        self.assertIn("newest 2", self.why(build))

    def test_a_build_that_became_one_of_the_newest_since_the_plan_loses_nothing(self):
        one, two, old = self.tree("one", 3, shop=True), self.tree("two", 4, shop=True), self.tree("old", 9)
        doc = self.plan()
        shutil.rmtree(one)
        done = hb.apply(doc, dict(self.cfg), protected=lambda p: "", now=NOW)
        self.assertTrue((old / "CMakeFiles/core.dir/a.obj").exists() and (old / "vcpkg_installed/vcpkg/blds/zlib/z.obj").exists())
        self.assertEqual([why for path, why in done["left"] if path == str(old)], ["it counts as one of the newest by now"])
        self.assertFalse((two / "vcpkg_installed/vcpkg/blds/zlib/z.obj").exists())


class WhichFiles(Base):
    def files(self, **kw):
        self.tree("one", 3)
        self.tree("two", 4)
        old = self.tree("old", 9, **kw)
        clean, = [t for t in self.plan()["clean"] if not t["newest"]]
        return {Path(f[0]).relative_to(old).as_posix() for f in clean["files"]}, clean

    OWN = {"CMakeFiles/core.dir/a.obj", "CMakeFiles/core.dir/pch.pch", "vcpkg_installed/vcpkg/blds/zlib/z.obj",
           "vcpkg_installed/vcpkg/pkgs/zlib_x64/lib/z.lib"}

    def test_only_objects_of_a_target_and_vcpkgs_workshop_go(self):
        names, clean = self.files()
        self.assertEqual(names, self.OWN)
        self.assertEqual(clean["bytes"], 2000)

    def test_where_ninja_keeps_a_log_an_object_it_did_not_make_stays(self):
        self.tree("one", 1)
        self.tree("two", 2)
        old = self.tree("old", 9, files={"CMakeFiles/core.dir/model.obj": "v 0 0 0", ".ninja_log":
                                         "# ninja log v7\n1\t2\t3\tCMakeFiles/core.dir/a.obj\tff\n"})
        gone = {Path(f[0]).name for row in self.plan()["clean"] for f in row["files"] if Path(f[0]).is_relative_to(old / "CMakeFiles")}
        self.assertEqual(gone, {"a.obj", "pch.pch"})

    def test_what_nobody_can_show_the_compiler_made_stays(self):
        keep = {"vendor/theirs.obj": "x", "models/chair.obj": "3d", "CMakeFiles/a.ess": "s", "CMakeFiles/t.lib": "l",
                "CMakeFiles/t.exe": "e", "CMakeFiles/t.pdb": "p", "notes.dir/a.obj": "x", "third/vcpkg_installed/a.lib": "l",
                "clone/.git/HEAD": "x", "clone/CMakeFiles/x.obj": "x", "vcpkg_installed/vcpkg/blds/x.esp": "p", "vcpkg_installed/x64/theirs.lib": "l",
                "vcpkg/blds/theirs.obj": "x"}
        names, _ = self.files(files=keep)
        self.assertEqual(names, self.OWN)

    def test_objects_of_a_visual_studio_target_go(self):
        names, _ = self.files(files={"Core.vcxproj": "<Project/>", "Core.dir/Release/a.obj": "x", "Core.dir/Release/a.txt": "x"})
        self.assertEqual(names - self.OWN, {"Core.dir/Release/a.obj"})

    def test_a_dependency_folder_vcpkg_did_not_fill_stays(self):
        self.tree("one", 3)
        self.tree("two", 4)
        old = self.tree("old", 9)
        (old / "vcpkg_installed/vcpkg/status").unlink()
        self.assertEqual({Path(f[0]).name for f in self.plan()["clean"][0]["files"]}, {"a.obj", "pch.pch"})

    def test_a_workshop_reached_through_a_link_or_outside_the_root_stays(self):
        self.tree("one", 3)
        self.tree("two", 4)
        shared = self.top.parent / "shared"
        shared.mkdir()
        self.link(self.top / "deps", shared)
        self.tree("linked", 9, vcpkg=self.top / "deps" / "vcpkg_installed")
        self.tree("outside", 9, vcpkg=shared / "vcpkg_installed")
        self.age(shared, 9)
        for row in self.plan()["clean"]:
            self.assertEqual({Path(f[0]).name for f in row["files"]}, {"a.obj", "pch.pch"})
        self.assertEqual(len(self.plan()["clean"]), 2)

    def test_a_workshop_another_build_names_or_a_pin_holds_stays(self):
        self.tree("one", 3)
        newest = self.tree("two", 4)
        self.tree("borrower", 9, vcpkg=newest / "vcpkg_installed")
        self.assertEqual({Path(f[0]).name for f in self.plan()["clean"][0]["files"]}, {"a.obj", "pch.pch"})
        held = self.top / "held"
        held.mkdir()
        (held / PIN).write_text("mine")
        self.tree("borrower", 9, vcpkg=held / "vcpkg_installed")
        self.assertEqual(self.goes(), [])

    def test_a_checkout_in_the_workshop_stays(self):
        names, _ = self.files(files={"vcpkg_installed/vcpkg/blds/port/src/.git/HEAD": "x",
                                     "vcpkg_installed/vcpkg/blds/port/src/work.cpp": "mine"})
        self.assertEqual(names, self.OWN)

    def test_a_build_named_as_its_own_package_folder_stays(self):
        self.tree("one", 3)
        self.tree("two", 4)
        self.tree("old", 9, vcpkg=self.top / "old" / "build")
        self.assertEqual(self.plan()["clean"], [])

    def test_a_workshop_beside_a_preset_build_goes(self):
        self.tree("one", 3)
        self.tree("two", 4)
        self.tree("old", 9, where="build/release", vcpkg=self.top / "old/build/vcpkg_installed")
        files = {row["path"]: {Path(f[0]).name for f in row["files"]} for row in self.plan()["clean"]}
        self.assertIn("z.obj", files[str(self.top / "old/build/release")])

    def test_a_file_git_tracks_stays(self):
        self.tree("one", 3)
        self.tree("two", 4)
        old = self.tree("old", 9, files={"vcpkg_installed/vcpkg/blds/\u00e9 z.obj": "z"})
        for name in ("CMakeFiles/core.dir/a.obj", "vcpkg_installed/vcpkg/blds/\u00e9 z.obj"):
            self.git(old, "add", "-f", name)
        self.age(old, 9)
        clean, = [t for t in self.plan()["clean"] if not t["newest"]]
        names = {Path(f[0]).name for f in clean["files"]}
        self.assertFalse(names & {"a.obj", "\u00e9 z.obj"})
        self.assertIn("pch.pch", names)

    def test_nothing_behind_a_link_goes(self):
        outside = self.top.parent / "elsewhere"
        outside.mkdir()
        (outside / "theirs.obj").write_text("x")
        self.tree("one", 3)
        self.tree("two", 4)
        old = self.tree("old", 9)
        self.link(old / "CMakeFiles" / "link", outside)
        plan = self.plan()
        self.assertFalse([f for t in plan["clean"] for f in t["files"] if "theirs" in f[0]])
        hb.apply(plan, dict(self.cfg), protected=lambda p: "", now=NOW)
        self.assertTrue((outside / "theirs.obj").exists())


class Libraries(Base):
    """What vcpkg installed for an old build. The bytes themselves: test_housekeep_libraries.py."""

    def folders(self, **cfg):
        return [row["folder"] for row in hb.plan(dict(self.cfg, **cfg), protected=lambda p: self.held.get(str(p), ""), now=NOW)["libraries"]]

    def setUp(self):
        super().setUp()
        self.tree("one", 3, shop=True)
        self.tree("two", 4)
        self.old = self.tree("old", 9)

    def test_those_of_an_old_build_are_named_and_the_newest_two_keep_theirs(self):
        self.assertEqual(self.folders(), [str(self.old / "vcpkg_installed")])

    def test_they_are_named_also_when_nothing_else_of_the_build_is_left_to_clean(self):
        hb.apply(self.plan(), self.cfg, now=NOW)
        self.assertFalse(self.plan()["clean"])
        self.assertEqual(self.folders(), [str(self.old / "vcpkg_installed")])

    def test_their_size_is_without_the_workshop(self):
        row = hb.plan(self.cfg, now=NOW)["libraries"][0]
        self.assertEqual(row["bytes"], len("z"))

    def test_a_folder_another_build_names_is_nobodys_to_clean(self):
        self.tree("two", 4, cache="OTHER:PATH=%s/x64/lib/z.lib" % str(self.old / "vcpkg_installed").replace("\\", "/"))
        self.assertEqual(self.folders(), [])

    def test_one_folder_for_two_old_builds_stays(self):
        for name in ("third", "fourth"):
            self.tree(name, 8, vcpkg=self.top / "libraries for both")
        self.assertEqual(self.folders(), [str(self.old / "vcpkg_installed")])

    def test_a_reason_to_keep_the_build_keeps_them(self):
        (self.old / PIN).write_text("")
        self.assertEqual(self.folders(), [])

    def store(self):
        """A store that holds what the old build has installed, and nothing else in the installed folder."""
        folder, abi = self.old / "vcpkg_installed", "ab" * 32
        shutil.rmtree(folder / "vcpkg")
        (folder / "vcpkg").mkdir()
        (folder / "vcpkg/status").write_text("Package: zlib\nArchitecture: x64\nAbi: %s\nStatus: install ok installed\n" % abi)
        self.age(folder, 9)
        store = self.top.parent / "archives"
        (store / "ab").mkdir(parents=True)
        with zipfile.ZipFile(store / "ab" / (abi + ".zip"), "w") as out:
            out.writestr("lib/z.lib", "z")
        return store

    def clear(self, store, doc=None, stop=lambda: "", **cfg):
        cfg = dict(self.cfg, libraries="delete", **cfg)
        return hb.clear_libraries(doc or hb.plan(cfg, now=NOW), cfg, store, self.top.parent / "records",
                                  protected=lambda p: self.held.get(str(p), ""), now=NOW, stop=stop)

    def test_they_go_when_the_store_has_them_and_the_record_brings_them_back(self):
        store, library = self.store(), self.old / "vcpkg_installed/x64/lib/z.lib"
        done = self.clear(store)
        self.assertEqual((done["builds"], done["left"], library.exists()), (1, [], False))
        self.assertTrue((self.old / "core.dll").exists() and (self.top / "one/build/vcpkg_installed/x64/lib/z.lib").exists())
        hb.housekeep_libraries.restore(next((self.top.parent / "records").glob("*.gz")))
        self.assertEqual(library.read_text(), "z")

    def test_they_are_only_listed_unless_the_user_switched_it_on(self):
        store = self.store()
        for cfg in ({"libraries": "report"}, {"mode": "report", "libraries": "delete"}):
            done = hb.clear_libraries(hb.plan(self.cfg, now=NOW), dict(self.cfg, **cfg), store, self.top.parent / "records", now=NOW)
            self.assertEqual(done["bytes"], 0)
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_a_build_used_or_marked_since_the_plan_keeps_them(self):
        store = self.store()
        doc = hb.plan(self.cfg, now=NOW)
        (self.old / PIN).write_text("")
        self.assertEqual(self.clear(store, doc)["bytes"], 0)
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_a_mark_set_while_they_are_compared_keeps_them(self):
        store, real = self.store(), hb.housekeep_libraries.prove

        def prove(*args):
            (self.old / PIN).write_text("")
            return real(*args)
        with mock.patch.object(hb.housekeep_libraries, "prove", prove):
            self.assertEqual(self.clear(store)["bytes"], 0)
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_one_protected_library_keeps_them_all(self):
        store = self.store()
        self.held[str(self.old / "vcpkg_installed/x64/lib/z.lib")] = "a note links to it"
        done = self.clear(store)
        self.assertEqual(done["bytes"], 0)
        self.assertIn("a note links to it", done["left"][0][1])

    def test_a_library_git_tracks_keeps_them_all(self):
        store = self.store()
        self.git(self.top, "add", "-f", str(self.old / "vcpkg_installed/x64/lib/z.lib"))
        self.assertIn("git tracks", self.clear(store)["left"][0][1])

    def while_compared(self, act):
        real = hb.housekeep_libraries.prove

        def prove(*args):
            act()
            return real(*args)
        return mock.patch.object(hb.housekeep_libraries, "prove", prove)

    def test_a_build_that_begins_to_use_them_while_they_are_compared_keeps_them(self):
        store, cache = self.store(), self.top / "two/build/CMakeCache.txt"
        doc = hb.plan(self.cfg, now=NOW)
        with self.while_compared(lambda: cache.write_text(cache.read_text() + "OTHER:PATH=" + (self.old / "vcpkg_installed/x64").as_posix())):
            self.assertEqual(self.clear(store, doc)["bytes"], 0)
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_a_build_made_while_they_are_compared_keeps_them(self):
        store = self.store()
        doc, new = hb.plan(self.cfg, now=NOW), self.top / "brand new/build/CMakeCache.txt"

        def act():
            new.parent.mkdir(parents=True, exist_ok=True)
            new.write_text("OTHER:PATH=" + (self.old / "vcpkg_installed/x64").as_posix())
        with self.while_compared(act):
            done = self.clear(store, doc)
        self.assertEqual([why[:19] for _, why in done["left"]], ["it is in use again,"])
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_a_folder_that_cannot_be_read_could_hold_a_build_that_uses_them(self):
        store = self.store()
        doc, closed = hb.plan(self.cfg, now=NOW), self.top / "shut"
        closed.mkdir()
        with self.closed(closed):
            done = self.clear(store, doc)
            self.assertEqual(done["bytes"], 0)
            self.assertIn(str(closed), done["left"][0][1])
            self.assertEqual(self.clear(store, doc, no_builds_in=[str(closed)])["builds"], 1, "the user knows that none is there")

    def test_git_that_begins_to_track_them_while_they_are_compared_keeps_them(self):
        store = self.store()
        doc = hb.plan(self.cfg, now=NOW)
        with self.while_compared(lambda: self.git(self.top, "add", "-f", str(self.old / "vcpkg_installed/x64/lib/z.lib"))):
            self.assertIn("git tracks", self.clear(store, doc)["left"][0][1])
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists(), "under its own name")

    def test_git_that_tracks_them_by_the_next_run_keeps_what_a_cut_off_one_left(self):
        store = self.store()
        self.git(self.top, "add", "-f", str(self.old / "vcpkg_installed/x64/lib/z.lib"))
        records = self.top.parent / "records"
        hb.housekeep_libraries.set_aside(hb.housekeep_libraries.prove(self.old / "vcpkg_installed", store), records)
        done = self.clear(store, dict(self.plan(), libraries=[]))
        self.assertEqual((done["bytes"], len(list(self.old.glob("vcpkg_installed*")))), (0, 1))
        self.assertIn("git tracks", done["left"][0][1])

    def test_the_newest_keep_theirs_when_there_is_room_again_by_the_end_of_the_comparison(self):
        self.store()
        short = [True]
        self.tree("newer", 2)
        self.tree("newest", 2.5)
        for name in ("one", "two"):
            shutil.rmtree(self.top / name)
        cfg = {"short": lambda root: short[0]}
        doc = hb.plan(dict(self.cfg, **cfg), now=NOW)
        spares = [row for row in doc["libraries"] if row.get("spare")]
        self.assertTrue(spares)
        store = self.top.parent / "archives"
        with self.while_compared(lambda: short.clear() or short.append(False)):
            with mock.patch.object(hb.housekeep_libraries, "set_aside", side_effect=AssertionError("went on")):
                done = self.clear(store, dict(doc, libraries=spares), **cfg)
        self.assertEqual(done["bytes"], 0)

    def test_the_newest_keep_theirs_when_there_is_room_again_after_the_last_look_at_all_builds(self):
        """That look takes minutes on a slow drive, and another build may have been cleaned by then."""
        store, room, looks, real = self.store(), [False], [], hb.plan
        for name in ("one", "two"):
            shutil.rmtree(self.top / name)
        cfg = dict(self.cfg, libraries="delete", short=lambda root: not room[0])
        doc = real(cfg, now=NOW)
        self.assertEqual([bool(row.get("spare")) for row in doc["libraries"]], [True])

        def look(*args, **kwargs):
            seen = real(*args, **kwargs)
            room[0] = bool(looks.append(1)) or True
            return seen
        with mock.patch.object(hb, "plan", look):
            done = hb.clear_libraries(doc, cfg, store, self.top.parent / "records", now=NOW)
        self.assertEqual((len(looks), done["bytes"], [why for _, why in done["left"]]), (1, 0, ["there is room enough again"]))
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_a_reason_right_after_the_comparison_holds_for_the_ones_after_it(self):
        store = self.store()
        doc = hb.plan(self.cfg, now=NOW)
        doc["libraries"] *= 2
        compared = []
        with self.while_compared(lambda: compared.append(1)):
            done = self.clear(store, doc, stop=lambda: "a game is running" if len(compared) == 1 and compared.append(2) is None else "")
        self.assertEqual([why for _, why in done["left"]], ["a game is running"] * 2)

    def test_what_a_cut_off_run_left_outside_the_configured_folders_stays(self):
        store = self.store()
        proof = hb.housekeep_libraries.prove(self.old / "vcpkg_installed", store)
        records = self.top.parent / "records"
        record = hb.housekeep_libraries.set_aside(proof, records)
        done = self.clear(store, dict(self.plan(), libraries=[]), roots=[str(self.live)])
        self.assertIn("no longer works", done["left"][0][1])
        self.assertEqual(hb.housekeep_libraries.unfinished(records), [record], "nothing is done there, not even renamed")
        self.assertFalse((self.old / "vcpkg_installed").exists())
        self.assertEqual(len(list(self.old.glob("vcpkg_installed*/x64/lib/z.lib"))), 1)

    def test_where_an_open_file_can_be_replaced_they_are_only_listed(self):
        store = self.store()
        with mock.patch.object(hb, "EXPANDED", False):
            self.assertIn("only listed", self.clear(store)["left"][0][1])
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_a_reason_to_stop_holds_for_the_libraries_after_it(self):
        store = self.store()
        doc = hb.plan(self.cfg, now=NOW)
        doc["libraries"].insert(0, dict(doc["libraries"][0], folder="another"))
        reasons = iter(["", "a game is running"])
        done = self.clear(store, doc, stop=lambda: next(reasons, ""))
        self.assertEqual([why for _, why in done["left"]], ["a game is running"] * 2)
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())

    def test_without_a_store_or_with_a_reason_to_stop_they_stay(self):
        store = self.store()
        self.assertEqual(self.clear(None)["bytes"], 0)
        self.assertEqual(self.clear(store, stop=lambda: "a game is running")["left"][0][1], "a game is running")
        self.assertTrue((self.old / "vcpkg_installed/x64/lib/z.lib").exists())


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
                                       "core.lib", "build.log", "_deps/fmt-src/fmt.h", "_deps/fmt-src/lib/prebuilt.lib",
                                       "vcpkg_installed/vcpkg/status", "vcpkg_installed/x64/lib/z.lib"})

    def test_a_file_marked_read_only_goes_too(self):
        path = self.old / "vcpkg_installed/vcpkg/blds/zlib/z.obj"
        os.chmod(path, 0o444)
        done = self.apply()
        self.assertEqual((done["files"], done["left"]), (4, []))
        self.assertFalse(path.exists())

    def test_a_read_only_file_with_a_second_name_stays_as_it_is(self):
        path, other = self.old / "vcpkg_installed/vcpkg/blds/zlib/z.obj", self.top / "kept-copy.obj"
        os.link(path, other)
        os.chmod(path, 0o444)
        self.assertNotIn(str(path), [f[0] for t in self.plan()["clean"] for f in t["files"]], "deleting this name frees nothing")
        done = self.apply()
        self.assertEqual((done["files"], len(done["left"])), (3, 1))
        self.assertTrue(path.exists() and not os.stat(other).st_mode & 0o200)
        os.chmod(path, 0o666)

    def test_each_build_is_recorded_as_it_is_done_also_when_the_run_breaks_off(self):
        seen = []
        with self.assertRaises(KeyboardInterrupt), mock.patch.object(hb, "CHECK_EVERY", 2):
            stops = iter(["", "", KeyboardInterrupt])

            def stop():
                step = next(stops)
                if step:
                    raise step
                return ""
            hb.apply(self.doc, self.cfg, now=NOW, stop=stop, record=lambda row, done: seen.append((row["path"], len(done))))
        self.assertEqual(seen, [(str(self.old), 2)])

    def test_a_folder_that_cannot_be_read_could_hold_a_build_that_uses_an_object(self):
        (self.top / "shut").mkdir()
        with self.closed(self.top / "shut"):
            self.assertEqual(self.plan()["clean"], [], "the list promises nothing either")
            done = self.apply()
            self.assertEqual(done["files"], 0)
            self.assertIn(str(self.top / "shut"), done["left"][0][1])
            self.assertIn("no_builds_in", done["left"][0][1])
            self.assertTrue(self.apply(no_builds_in=[str(self.top)])["files"], "named itself or by a folder above it")

    def test_where_nobody_can_see_what_is_installed_nothing_goes(self):
        with self.closed(self.live):
            done = self.apply()
        self.assertEqual(done["files"], 0)
        self.assertIn(str(self.live), done["left"][0][1])

    def test_a_folder_that_vanished_holds_nothing_up(self):
        real, gone = hb._entries, self.top / "gone"
        gone.mkdir()

        def entries(path):
            if Path(path) == gone:
                raise FileNotFoundError("gone")
            return real(path)
        with mock.patch.object(hb, "_entries", entries):
            self.assertTrue(self.apply()["files"])

    def test_a_reason_to_stop_ends_the_run_between_files(self):
        reasons = iter(["", "", "a compiler is running"])
        with mock.patch.object(hb, "CHECK_EVERY", 2):
            done = hb.apply(self.doc, self.cfg, now=NOW, stop=lambda: next(reasons, "later"))
        self.assertEqual((done["files"], done["left"]), (2, [(str(self.old), "a compiler is running")]))

    def test_a_reason_to_stop_holds_for_the_builds_after_it_when_it_is_gone_again(self):
        older = self.tree("older", 12)
        doc = json.loads(json.dumps(self.plan()))
        reasons = iter(["", "", "a game is running"])
        with mock.patch.object(hb, "CHECK_EVERY", 2):
            done = hb.apply(doc, self.cfg, now=NOW, stop=lambda: next(reasons, ""))
        self.assertEqual(done["files"], 2)
        self.assertEqual({why for _, why in done["left"]}, {"a game is running"})
        self.assertEqual({path for path, _ in done["left"]}, {str(self.old), str(older)})

    def test_a_mark_set_during_the_deletion_ends_it_for_that_build(self):
        def stop():
            if len(self.left()) < whole:
                (self.old.parent / PIN).write_text("")
            return ""
        whole = len(self.left())
        with mock.patch.object(hb, "CHECK_EVERY", 2):
            done = hb.apply(self.doc, self.cfg, now=NOW, stop=stop)
        self.assertEqual((done["files"], done["left"]), (2, [(str(self.old), "pinned (.housekeep-keep)")]))

    def test_a_mark_set_right_after_a_file_went_saves_the_next_one_beside_it(self):
        """With the intervals housekeep really has."""
        for where in ("CMakeFiles/core.dir", "CMakeFiles", ".", ".."):
            name = "old " + str(len(where))
            build = self.tree(name, 12, files={"CMakeFiles/core.dir/%d.obj" % n: "o" for n in range(4)})
            real, gone = hb.housekeep_delete.delete, []

            def delete(path, *args):
                if str(build / "CMakeFiles") in path and not gone:
                    gone.append(path)
                    (build / where / PIN).write_text("")
                real(path, *args)
            with mock.patch.object(hb.housekeep_delete, "delete", delete):
                hb.apply(self.plan(), self.cfg, now=NOW)
            self.assertEqual(len(list((build / "CMakeFiles/core.dir").glob("*.obj"))) +
                             len(list((build / "CMakeFiles/core.dir").glob("*.pch"))), 5, where)

    def test_a_mark_inside_the_build_set_during_the_deletion_counts(self):
        asked = []

        def stop():
            asked.append(1)
            if len(asked) == 2:
                (self.old / "CMakeFiles/core.dir" / PIN).write_text("")
            return ""
        hb.apply(self.doc, self.cfg, now=NOW, stop=stop)
        self.assertTrue((self.old / "CMakeFiles/core.dir/a.obj").exists() and (self.old / "CMakeFiles/core.dir/pch.pch").exists())

    def test_a_mark_set_after_the_last_look_counts_in_a_small_build_too(self):
        def stop(asked=[]):
            asked.append(1)
            if len(asked) == 2:                                             # after the look at this build, before its first file
                (self.old.parent / PIN).write_text("")
            return ""
        done = hb.apply(self.doc, self.cfg, now=NOW, stop=stop)
        self.assertEqual((done["files"], done["left"]), (0, [(str(self.old), "pinned (.housekeep-keep)")]))

    def test_nothing_is_deleted_unless_the_user_switched_it_on(self):
        for mode in ("report", "off", "", None, "Delete ", True):
            done = self.apply(mode=mode)
            self.assertEqual(done["files"], 0)
        self.assertEqual(hb.DEFAULTS["mode"], "report")
        self.assertEqual(len(self.left()), 15)

    def test_a_build_used_since_the_plan_stays_whole(self):
        (self.old / "CMakeFiles/new.obj").write_text("x")
        os.utime(self.old / "CMakeFiles/new.obj", (NOW - 60,) * 2)
        done = self.apply()
        self.assertEqual(done["files"], 0)
        self.assertEqual([path for path, _ in done["left"]], [str(self.old)])

    def test_a_build_another_one_has_started_to_use_since_the_plan_stays_whole(self):
        self.tree("user", 3, project="Other", cache="Core_DIR:PATH=%s\n" % self.old.as_posix())
        done = self.apply()
        self.assertEqual(done["files"], 0)
        self.assertIn("used by", done["left"][0][1])

    def test_a_build_protected_since_the_plan_stays_whole(self):
        self.held[str(self.old)] = "named in Live state"
        self.assertEqual(self.apply()["files"], 0)

    def test_a_workshop_another_build_names_since_the_plan_stays(self):
        shared = self.top / "shared" / "vcpkg_installed"
        self.tree("old", 9, vcpkg=shared)
        doc = json.loads(json.dumps(self.plan()))
        self.assertIn("z.obj", {Path(f[0]).name for f in doc["clean"][0]["files"]})
        self.tree("user", 3, project="Other", vcpkg=shared)
        self.age(shared, 9)
        self.assertEqual(self.apply(doc)["files"], 2)
        self.assertTrue((shared / "vcpkg/blds/zlib/z.obj").exists())

    def test_a_changed_file_stays(self):
        changed = self.old / "CMakeFiles/core.dir/a.obj"
        changed.write_text("another")
        os.utime(changed, (NOW - 9 * DAY,) * 2)
        done = self.apply()
        self.assertEqual(done["files"], 3)
        self.assertTrue(changed.exists())

    def test_a_file_the_compiler_replaces_during_the_run_stays(self):
        target, real = self.old / "CMakeFiles/core.dir/a.obj", hb.housekeep_delete.delete

        def delete(path, size, written):
            if target.exists() and Path(path) != target:
                target.write_text("compiled just now")
            real(path, size, written)
        doc = json.loads(json.dumps(self.doc))
        doc["clean"][0]["files"].sort(key=lambda f: f[0] == str(target))
        with mock.patch.object(hb.housekeep_delete, "delete", delete):
            hb.apply(doc, self.cfg, now=NOW)
        self.assertEqual(target.read_text(), "compiled just now")

    def test_a_plan_that_names_anything_else_deletes_nothing_of_it(self):
        other = self.top / "one" / "build" / "CMakeFiles/core.dir/a.obj"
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
