"""housekeep rules after the 2026-10-28 incident: a 12-hour "idle subfolder" rule recycled a CommonLibSSE.lib that a
live build was still linking, on the rule's first, unreviewed run. These pin the three fixes.

    python -m pytest -q tests/test_housekeep_rules.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from conftest import REPO  # noqa: E402

sys.path.insert(0, str(REPO / "tools"))
import housekeep as h  # noqa: E402
import housekeep_daily as hd  # noqa: E402

DAY = 86400


def touch(p: Path, mtime=None, data=b"x" * 64):
    # A historical write ages the directories it created too: directory writes count as activity (housekeep
    # newest_mtime), so a fixture whose folders are dated now would be an active task.
    created, parent = [], p.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if mtime:
        for q in [p, p.parent, *created]:
            os.utime(q, (mtime, mtime))


def declare(cfg, p):
    st = p.stat()
    cfg.setdefault('obsolete_items', {})[str(p)] = dict(basis='operator-confirmed-obsolete',
        reason='fixture producer retired this intermediate', evidence='explicit fixture disposition',
        content_hash=h.certainty.content_hash(p))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()          # same-run scratch, removed at exit
        self.d = Path(self.tmp.name)
        self.out = self.d / "out"
        (self.d / "Data").mkdir()
        cfg_file = self.d / "hk.json"
        cfg_file.write_text(json.dumps({"agent_output": [str(self.out)], "live_roots": [str(self.d / "Data")],
                                        "root": str(self.d)}), encoding="utf-8")
        self.cfg = h.load_config(cfg_file)
        del self.cfg["settings_file"]                     # these tests change the settings here and not in the file
        h._CMAKE_DIRS.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def planned(self):
        return {Path(a["path"]).name for a in h.plan(self.cfg)["actions"]}


class BuildProductsAreNeverIntermediates(Fixture):
    def test_a_library_in_an_idle_cmake_tree_is_kept(self):
        old = time.time() - 5 * DAY
        tree = self.out / "task" / "deps" / "sdk-build"
        for name in ("CMakeCache.txt", "CommonLibSSE.lib", "Actor.cpp.obj", "plugin.dll", "plugin.pdb"):
            touch(tree / name, old)
        declare(self.cfg, tree/'Actor.cpp.obj')
        self.assertEqual({"Actor.cpp.obj"}, self.planned())

    def test_build_exts_in_config_cannot_bring_lib_back(self):
        old = time.time() - 5 * DAY
        touch(self.out / "task" / "build" / "x.lib", old)
        self.cfg["build_exts"] = self.cfg["build_exts"] + [".lib"]
        # Declared obsolete, so BUILD_PRODUCTS ALONE keeps the .lib (merge 2026-11-01: without the decision the
        # obsolete gate kept it too and the products twin survived).
        declare(self.cfg, self.out / "task" / "build" / "x.lib")
        self.assertEqual(set(), self.planned())


class NothingInsideAnActiveTask(Fixture):
    def test_an_idle_subfolder_of_an_active_task_is_kept(self):
        old = time.time() - 20 * 3600                      # idle 20 h: past the withdrawn 12 h rule, inside 48 h
        touch(self.out / "task" / "README.md")              # fresh write: task active
        touch(self.out / "task" / "idle" / "build" / "a.obj", old)
        touch(self.out / "task" / "idle" / "build" / "CMakeCache.txt", old)
        self.assertEqual(set(), self.planned())

    def test_an_old_plan_carrying_idle_hours_is_refused_on_an_active_task(self):
        old = time.time() - 20 * 3600
        f = self.out / "task" / "idle" / "build" / "a.obj"
        touch(f, old)
        touch(self.out / "task" / "README.md")
        action = {"class": "build", "path": str(f), "bytes": f.stat().st_size, "hash": h.blake(f),
                  "task": str(f.parent.parent), "idle_hours": 12}
        action_task = dict(action, task=str(self.out / "task"))
        self.assertIn("active", h.check(action_task, self.cfg, h.Guard(self.cfg), time.time()))


class ReadsCountAsUse(Fixture):
    def test_build_output_a_live_build_is_reading_is_kept(self):
        old = time.time() - 5 * DAY
        tree = self.out / "task" / "build"
        touch(tree / "CMakeCache.txt", old)
        touch(tree / "a.obj", old)
        # Declared obsolete, so the read veto ALONE keeps it (without the decision, "usefulness unproven" kept it
        # too and the reads-not-activity twin survived; merge 2026-11-01). The twin below proves it is planned.
        declare(self.cfg, tree / "a.obj")
        twin = self.out / "task2" / "build"             # its own task: a read anywhere in a task keeps all of it
        touch(twin / "CMakeCache.txt", old)
        touch(twin / "b.obj", old)
        declare(self.cfg, twin / "b.obj")
        os.utime(tree / "a.obj", (time.time() - 3600, old))   # read an hour ago, written 5 days ago
        self.assertEqual({"b.obj"}, self.planned())


class NoWindows(unittest.TestCase):
    """2026-10-29: a pythonw-hosted run opened one visible PowerShell window per recycle call and stole focus every
    half second. Every process housekeep starts must carry NO_WINDOW."""

    def test_every_child_process_is_started_without_a_window(self):
        import ast
        here = Path(h.__file__).resolve().parent
        bare = []
        for name in ("housekeep.py", "housekeep_daily.py", "housekeep_archive.py"):
            tree = ast.parse((here / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr in ("run", "Popen", "call", "check_call", "check_output") \
                        and getattr(node.func.value, "id", "") == "subprocess":
                    if not any(k.arg is None and "NO_WINDOW" in ast.unparse(k.value) or k.arg == "creationflags"
                               for k in node.keywords):
                        bare.append("{}:{}".format(name, node.lineno))
        self.assertEqual([], bare)
        self.assertEqual({"creationflags": 0x08000000} if os.name == "nt" else {}, h.NO_WINDOW)


class DailyRunGovernance(Fixture):
    """User ruling 2026-10-29: cleanup runs only from a Claude Code session, is announced in it BEFORE it starts,
    applies only approved code, is time-boxed, and never makes Windows ask "delete permanently?"."""

    def setUp(self):
        super().setUp()
        self.cfg["approved_sha256"] = hd.code_sha256()
        touch(self.out / "task" / "build" / "a.obj", time.time() - 5 * DAY)
        touch(self.out / "task" / "build" / "CMakeCache.txt", time.time() - 5 * DAY)
        declare(self.cfg, self.out/'task/build/a.obj')

    def quiet(self):
        return patch.object(hd, "running_games", lambda names, **_kwargs: []), patch.object(hd, "low_priority", lambda: None)

    def test_old_daily_evidence_is_not_truncated(self):
        hd.log(self.cfg, 'unique first receipt\n'+'entry\n'*3100)
        hd.log(self.cfg, 'new receipt')
        text = hd.f(self.cfg, 'LOG').read_text(encoding='utf-8')
        self.assertTrue(text.startswith('unique first receipt\n'))
        self.assertTrue(text.endswith('new receipt\n'))

    def test_approved_code_does_not_remove_previous_review_notes(self):
        review = hd.f(self.cfg, 'REVIEW')
        review.parent.mkdir(parents=True, exist_ok=True)
        review.write_text('unique operator review notes', encoding='utf-8')
        g, l = self.quiet()
        with g, l, patch.object(h, 'apply', return_value=dict(gib=0,failed=0,deferred=0)), patch.object(h, 'recycle') as recycle:
            hd.run(self.cfg)
        recycle.assert_not_called()
        self.assertEqual('unique operator review notes', review.read_text(encoding='utf-8'))

    def test_a_run_is_due_only_once_per_window(self):
        g, l = self.quiet()
        with g, l:
            self.assertEqual("", hd.due(self.cfg))
            hd.f(self.cfg, "STAMP").parent.mkdir(parents=True, exist_ok=True)
            hd.f(self.cfg, "STAMP").write_text(json.dumps({"started": time.time() - 3600}), encoding="utf-8")
            self.assertIn("ran", hd.due(self.cfg))

    def test_a_running_game_postpones_it(self):
        with patch.object(hd, "running_games", lambda names: ["SkyrimVR.exe"]):
            self.assertIn("SkyrimVR.exe", hd.due(self.cfg))
            self.assertEqual("", hd.announcement(self.cfg))

    def test_the_announcement_names_what_starts_and_who_starts_it(self):
        g, l = self.quiet()
        with g, l:
            line = hd.announcement(self.cfg)
        self.assertIn("HOUSEKEEP", line)
        self.assertIn(self.cfg["approved_sha256"][:8], line)
        self.assertIn(str(hd.f(self.cfg, "LOG")), line)

    def test_changed_code_is_announced_as_plan_only_and_never_applies(self):
        self.cfg["approved_sha256"] = "0" * 64
        g, l = self.quiet()
        with g, l, patch.object(h, "apply") as apply, patch.object(h, "recycle", return_value={}):
            self.assertIn("only PLANS", hd.announcement(self.cfg))
            hd.run(self.cfg)
        apply.assert_not_called()
        self.assertTrue(hd.f(self.cfg, "REVIEW").is_file())

    def test_approved_code_applies_within_the_time_box(self):
        g, l = self.quiet()
        with g, l, patch.object(h, "apply", return_value={"gib": 0, "failed": 0, "deferred": 0}) as apply, \
                patch.object(h, "recycle", return_value={}):
            summary = hd.run(self.cfg)
        apply.assert_called_once()
        self.assertLessEqual(apply.call_args.kwargs["deadline"], time.time() + self.cfg["daily_minutes"] * 60)
        self.assertIn("today's run", summary)

    def test_a_run_held_by_a_full_recycle_bin_says_so_and_what_to_do(self):
        """A Bin that is never emptied sits at its maximum; the daily line must say why nothing was cleaned."""
        def held(*args, **kwargs):
            h.BIN_HELD.append(("C:\\", "is full (95.0 of 97.0 GiB): empty it to let cleanup run"))
            h.BIN_HELD.append(("C:\\", "is full (95.0 of 97.0 GiB): empty it to let cleanup run"))
            h.BIN_HELD.append(("D:\\", "could not be checked (access denied)"))
            return {"gib": 0, "failed": 3, "deferred": 0}
        g, l = self.quiet()
        with g, l, patch.object(h, "apply", side_effect=held), patch.object(h, "recycle", return_value={}):
            summary = hd.run(self.cfg)
        self.assertIn("Recycle Bin on C:\\ is full (95.0 of 97.0 GiB)", summary)
        self.assertIn("empty it to let cleanup run", summary)
        self.assertEqual(summary.count("Recycle Bin on C:\\"), 1)                 # each held drive once
        self.assertIn("Recycle Bin on D:\\ could not be checked (access denied)", summary)

    def test_an_earlier_full_bin_is_not_reported_for_a_run_that_was_not_held(self):
        h.BIN_HELD.append(("C:\\", "is full (95.0 of 97.0 GiB): empty it to let cleanup run"))
        g, l = self.quiet()
        with g, l, patch.object(h, "apply", return_value={"gib": 1, "failed": 0, "deferred": 0}), \
                patch.object(h, "recycle", return_value={}):
            summary = hd.run(self.cfg)
        self.assertNotIn("Recycle Bin", summary)

    def test_session_runs_the_daily_only_when_due_and_leaves_its_summary_as_the_next_note(self):
        state = self.d / "note.txt"
        g, l = self.quiet()
        with g, l, patch.object(h, "_daily_module", lambda: hd), patch.object(h, "sweep_temp",
                lambda cfg, **kw: {"rows": {"recycled": 0, "failed": 0}, "failed": []}), \
                patch.object(h, "apply", return_value={"gib": 1.5, "failed": 0, "deferred": 0}) as apply:
            with patch.dict(os.environ):             # conftest switches the session job off for every test
                os.environ.pop("SKYGUARD_HOUSEKEEP_SWEEP", None)
                h.session(self.cfg, state)
                self.assertIn("1.50 GiB done", state.read_text(encoding="utf-8"))
                h.session(self.cfg, state)             # within the window: nothing runs a second time
        apply.assert_called_once()

    def test_the_deadline_defers_instead_of_running_long(self):
        doc = h.plan(self.cfg)
        self.assertTrue(doc["actions"])
        with patch.object(h, "check", side_effect=AssertionError("expired action was rechecked")):
            res = h.apply(doc, self.cfg, recycler=lambda ps: {str(x): None for x in ps}, deadline=time.time() - 1,
                          summary=True)
        self.assertEqual(len(doc["actions"]), res["deferred"])
        self.assertTrue((self.out / "task" / "build" / "a.obj").exists())

    def test_a_folder_zipped_as_the_deadline_passes_still_has_its_payload_recycled(self):
        recycled, noted, res, victim = self._zip_past_the_deadline()
        self.assertEqual([str(victim)], recycled)
        self.assertEqual([], noted)
        self.assertEqual(0, res["failed"])

    def test_the_payload_grace_still_caps_recycling(self):
        with patch.object(h, "ARCHIVE_PAYLOAD_GRACE_S", 0):
            recycled, noted, res, victim = self._zip_past_the_deadline()
        self.assertEqual([], recycled)
        self.assertEqual(1, len(noted))
        self.assertIn("deadline", next(iter(noted[0].values())))
        self.assertTrue(victim.exists())

    def _zip_past_the_deadline(self):
        victim = self.d / "slow-task" / "big.bin"
        victim.parent.mkdir()
        victim.write_bytes(b"x")
        noted, recycled = [], []

        class FakeArchive:
            class ArchiveError(Exception):
                pass

            @staticmethod
            def archive_folder(path, nas, recycler, extra):
                time.sleep(1.3)                     # the zip outlives the deadline
                return {"victims": [victim], "zip": "z.zip"}

            @staticmethod
            def verify_source(path, rec):
                return None

            @staticmethod
            def note_leftovers(path, left):
                noted.append(left)

        act = {"class": "archive", "path": str(victim.parent), "nas": str(self.d / "nas"), "bytes": 1, "hash": "",
               "task": "slow-task"}
        cfg = dict(self.cfg, approved_sha256=h.cleanup_code_sha256(), after_archive="recycle")
        with patch.object(h, "_archive_module", lambda: FakeArchive), patch.object(h, "check", lambda *a, **k: ""), \
                patch.object(h, "archive_keeps", lambda *a, **k: []):
            res = h.apply({"actions": [act]}, cfg, recycler=lambda ps: (recycled.extend(ps), {p: None for p in ps})[1],
                          deadline=time.time() + 1, summary=True)       # room to get as far as the zip on a busy machine
        return recycled, noted, res, victim

    def test_recycling_is_batched_not_one_shell_call_per_item(self):
        calls = []
        acts = [{"class": "build", "path": str(self.d / "f{}.obj".format(i)), "bytes": 1, "hash": "", "task": ""}
                for i in range(7)]
        with patch.object(h, "RECYCLE_BATCH", 3), patch.object(h, "check", lambda *a, **k: ""):
            h.apply({"actions": acts}, self.cfg, recycler=lambda ps: (calls.append(len(ps)), {p: None for p in ps})[1])
        self.assertEqual([3, 3, 1], calls)


class NeverAskDeletePermanently(unittest.TestCase):
    """Items the bin cannot take made Windows pop "delete permanently?" on the user's desktop (2026-10-29)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_network_path_is_refused(self):
        # A UNC path only means something on Windows (POSIX abspath makes it relative); pin abspath so the
        # network check itself is what is tested on every runner.
        with patch.object(h.os.path, "abspath", lambda s: s):
            self.assertIn("network", h.bin_refusal("\\\\server\\share\\x.txt"))
            # the extended-length UNC form is a network path too (MEASURED refused in the X4 copy, 2026-10-31)
            self.assertIn("network", h.bin_refusal("\\\\?\\UNC\\server\\share\\x.txt"))

    def test_a_mapped_network_drive_is_refused(self):
        # SHFileOperation destroys a file on a share silently, nuke warning set or not (MEASURED 2026-10-31), so a
        # mapped drive letter (DRIVE_REMOTE, 4) must be refused before the shell is ever called.
        with patch.object(h, "_drive_type", lambda s: 4):
            self.assertIn("network", h.bin_refusal(str(self.d / "x.txt")))

if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(os.name == "nt", "process priority classes are Windows-only")
class DailyRunPriority(unittest.TestCase):
    def test_low_priority_really_lowers_this_process(self):
        """Review round 2: the call failed silently, so the run the announcement calls low priority stayed normal. In a
        child, so it never slows this suite."""
        code = ("import sys, ctypes; sys.path.insert(0, sys.argv[1]); import housekeep_daily as d;"
                "k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = ctypes.c_void_p;"
                "k.GetPriorityClass.argtypes = (ctypes.c_void_p,); me = k.GetCurrentProcess();"
                "print(hex(k.GetPriorityClass(me))); d.low_priority(); print(hex(k.GetPriorityClass(me)))")
        r = subprocess.run([sys.executable, "-B", "-c", code, str(REPO / "tools")], capture_output=True, text=True,
                           timeout=120, creationflags=0x00000020)     # starts NORMAL: a runner's lower class would hide it
        self.assertEqual(r.returncode, 0, r.stderr)
        before, after = r.stdout.split()
        if before != "0x20":                # a job object (the local resource runner) pins the class: nothing to measure
            self.skipTest("COULD NOT CHECK: this runner pins the priority class at " + before)
        self.assertEqual(after, "0x40", r.stdout)


class DeadlineAndStaleReview(unittest.TestCase):
    """2026-11-15: every daily run since 11-06 applied nothing ('deferred (deadline)'), because the time box was
    counted from the START of the run and planning alone outlasted it; and an approved install kept announcing
    'housekeep code changed' because a stale REVIEW-NEEDED.md receipt was still on disk."""

    def test_the_time_box_starts_after_planning(self):
        import housekeep_daily as daily
        cfg = h.load_config(None)
        calls = {}

        def slow_plan(c):
            calls["planned"] = time.time()
            return {"actions": [{"bytes": 1}], "rows": [], "coverage": {}}
        with tempfile.TemporaryDirectory() as scratch, patch.object(daily, "low_priority"), \
             patch.object(daily, "approved", return_value=True), \
             patch.object(daily, "running_games", return_value=[]), \
             patch.object(daily.housekeep, "plan", side_effect=slow_plan), \
             patch.object(daily.housekeep, "print_coverage"), patch.object(daily.housekeep, "print_rows"), \
             patch.object(daily.housekeep, "apply", return_value={"gib": 0, "failed": 0, "deferred": 0}) as apply, \
             patch.object(daily, "write_alerts"), patch.object(daily, "log"), \
             patch.object(daily, "f", side_effect=lambda c, n: Path(scratch) / n):
            # low_priority patched: the real one drops the whole pytest process to idle priority (review 2026-12-08)
            daily.run(cfg, now=time.time() - 3600)          # the run "started" an hour ago
        self.assertGreater(apply.call_args.kwargs["deadline"], time.time())

    def test_an_approved_install_does_not_announce_a_stale_review(self):
        with patch.object(h, "_daily_module") as module:
            module.return_value.approved.return_value = True
            self.assertTrue(h._code_approved({}))
            module.return_value.approved.return_value = False
            self.assertFalse(h._code_approved({}))
            module.side_effect = ImportError("broken")
            self.assertFalse(h._code_approved({}))


class StaleReviewNote(unittest.TestCase):
    def test_the_review_note_names_only_a_review_written_for_the_current_code(self):
        with tempfile.TemporaryDirectory() as d, patch.object(h, "_daily_module") as module:
            module.return_value.approved.return_value = False
            module.return_value.code_sha256.return_value = "b" * 64
            review = Path(d) / "REVIEW-NEEDED.md"
            review.write_text("Code sha256: `{}`.".format("a" * 64), encoding="utf-8")
            cfg = {"daily_enabled": True, "root": Path(d)}
            self.assertIn("next daily run will only plan", h._review_note(cfg, review))   # a stale review: not offered
            review.write_text("Code sha256: `{}`.".format("b" * 64), encoding="utf-8")
            self.assertIn("only PLANNED", h._review_note(cfg, review))
            self.assertIsNone(h._review_note({"daily_enabled": False}, review))          # no run will ever plan
            module.return_value.approved.return_value = True
            self.assertIsNone(h._review_note(cfg, review))
