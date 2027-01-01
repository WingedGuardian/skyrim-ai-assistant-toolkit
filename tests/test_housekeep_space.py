"""The soft limit: what the work folders hold, what a session is told about it, and when it is told nothing."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import housekeep_space as hs  # noqa: E402

GIB, DAY, NOW = 1024 ** 3, 86400, 2_000_000_000.0


class Writing(unittest.TestCase):
    def test_a_file_that_is_open_for_a_moment_is_replaced_all_the_same(self):
        real, refused = os.replace, []

        def replace(part, path):
            if len(refused) < times:
                refused.append(1)
                raise PermissionError("open elsewhere")
            return real(part, path)
        for times, works in ((3, True), (99, False)):
            refused.clear()
            with self.subTest(times=times), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(hs.os, "replace", replace), mock.patch.object(hs.time, "sleep"):
                if works:
                    hs._write(folder, "a.json", 1)
                    self.assertEqual(hs._read(folder, "a.json", int), 1)
                else:
                    with self.assertRaises(PermissionError):
                        hs._write(folder, "a.json", 1)
                    self.assertEqual(os.listdir(folder), [], "no temporary file is left either")


class Goal(unittest.TestCase):
    """What should stay free, for the drives people have. GB as they are sold."""

    def test_it_fits_the_drive(self):
        for total, windows, build, aim in ((250, 16, 0, 25), (250, 16, 5, 25), (120, 16, 5, 21), (500, 8, 20, 50), (2000, 40, 20, 200),
                                           (8000, 64, 20, 200), (250, 0, 0, 25), (64, 32, 40, 72)):
            with self.subTest(total=total, windows=windows, build=build):
                self.assertEqual(hs.goal(total * 10 ** 9, windows * 10 ** 9, build * 10 ** 9), aim * 10 ** 9)

    def test_another_drive_with_the_same_letter_has_its_own_history(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(hs, "_volume", lambda path: "1"):
                hs.note_builds(folder, {folder: 80})
            with mock.patch.object(hs, "_volume", lambda path: "2"):
                self.assertEqual(hs.largest_build(folder, folder), 0)
            with mock.patch.object(hs, "_volume", lambda path: ""):
                hs.note_builds(folder, {folder: 500})
                self.assertEqual(hs.largest_build(folder, folder), 0)

    def test_the_largest_build_is_remembered_per_drive_and_never_shrinks(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(hs.largest_build(folder, folder), 0)
            hs.note_builds(folder, {os.path.join(folder, "a"): 20, os.path.join(folder, "b"): 5})
            hs.note_builds(folder, {os.path.join(folder, "a"): 6})
            self.assertEqual(hs.largest_build(folder, folder), 20)
            (Path(folder) / hs.BUILDS_FILE).write_text('{"%s": "much"}' % hs._volume(folder))
            self.assertEqual(hs.largest_build(folder, folder), 0)


class SystemFiles(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows' own files")
    def test_the_larger_of_the_page_and_hibernation_file_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, size in (("pagefile.sys", 30), ("hiberfil.sys", 70), ("swapfile.sys", 900)):
                (Path(folder) / name).write_bytes(b"x" * size)
            self.assertEqual(hs.system_files(folder), 70)
            (Path(folder) / "hiberfil.sys").unlink()
            self.assertEqual(hs.system_files(folder), 30)
            (Path(folder) / "pagefile.sys").unlink()
            self.assertEqual(hs.system_files(folder), 0)
            self.assertEqual(hs.system_files(str(Path(folder) / "gone")), 0)


class Measuring(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = Path(os.path.realpath(self._tmp.name))

    def put(self, rel, size, days=9):
        path = self.top / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        os.utime(path, (NOW - days * DAY,) * 2)

    def test_each_folder_directly_in_a_root_is_one_item_with_its_size_and_last_write(self):
        self.put("work/a/deep/er/1", 100, days=9)
        self.put("work/a/2", 50, days=3)
        self.put("work/b/3", 10)
        self.put("work/loose", 5)
        got = {i["path"]: i for i in hs.measure([self.top / "work"])}
        self.assertEqual({Path(p).name: i["bytes"] for p, i in got.items()}, {"a": 150, "b": 10, "work": 5})
        self.assertEqual(got[str(self.top / "work" / "a")]["written"], NOW - 3 * DAY)

    def test_a_root_inside_another_or_given_twice_is_counted_once(self):
        self.put("work/a/1", 100)
        self.put("work/nested/x/1", 30)
        items = hs.measure([self.top / "work", self.top / "work", self.top / "work" / "nested"])
        self.assertEqual(sum(i["bytes"] for i in items), 130)
        self.assertIn("x", {Path(i["path"]).name for i in items})            # and the inner root's folders by name

    def test_a_folder_that_only_collects_repositories_is_looked_into(self):
        for name in ("one", "two"):
            self.put("work/many/%s/x" % name, 10)
        self.put("work/many/one/.git", 1)
        self.put("work/many/two/.git/HEAD", 1)
        self.put("work/single/.git/HEAD", 1)
        self.put("work/single/a/.git", 1)
        self.put("work/single/b/.git", 1)
        names = {Path(i["path"]).name for i in hs.measure([self.top / "work"])}
        self.assertEqual(names, {"one", "two", "single"})

    def test_a_missing_root_and_an_unreadable_folder_do_not_stop_it(self):
        self.put("work/a/1", 100)
        self.assertEqual(sum(i["bytes"] for i in hs.measure([self.top / "gone", self.top / "work"])), 100)


class Telling(unittest.TestCase):
    def setUp(self):
        self.items = [{"path": "W/big", "bytes": 60 * GIB, "written": NOW - 9 * DAY},
                      {"path": "W/mid", "bytes": 30 * GIB, "written": NOW - 9 * DAY},
                      {"path": "W/small", "bytes": GIB, "written": NOW - 9 * DAY}]
        self.why = {"W/big": "pinned", "W/mid": "holds a save"}

    def limit(self, items=None, limit=25, accepted=None):
        return hs.over_limit(self.items if items is None else items, limit, lambda i: self.why.get(i["path"], ""),
                             accepted or {})

    def test_below_the_limit_nothing_is_said(self):
        self.assertEqual(self.limit(limit=100), "")
        self.assertEqual(self.limit(limit=0), "")                            # 0: no limit set

    def test_over_it_the_biggest_are_named_with_why_they_stay(self):
        text = self.limit()
        self.assertIn("91.0 GiB", text)
        self.assertIn("25 GiB", text)
        self.assertLess(text.index("W/big"), text.index("W/mid"))
        self.assertIn("W/mid (30.0 GiB, holds a save)", text)

    def test_what_is_in_use_is_added_up_and_not_put_to_the_user(self):
        self.why["W/big"] = hs.IN_USE
        text = self.limit()
        self.assertNotIn("W/big", text)
        self.assertIn("60.0 GiB more is in use", text)
        self.why = {"W/big": hs.IN_USE}
        self.assertEqual(self.limit(), "")

    def test_what_housekeep_handles_itself_is_not_put_to_anybody(self):
        self.why.pop("W/mid")
        self.assertNotIn("W/mid", self.limit())
        self.why.clear()
        self.assertEqual(self.limit(), "")

    def test_an_accepted_folder_is_quiet_until_it_has_clearly_grown(self):
        accepted = {"W/big": 60 * GIB}
        self.assertNotIn("W/big", self.limit(accepted=accepted))
        self.assertIn("W/big", self.limit(accepted={"W/big": 40 * GIB}))
        self.assertEqual(self.limit(accepted=dict(accepted, **{"W/mid": 30 * GIB})), "")

    def test_only_a_few_are_named(self):
        items = [{"path": "W/%02d" % n, "bytes": (50 - n) * GIB, "written": 0} for n in range(30)]
        self.why = {i["path"]: "pinned" for i in items}
        text = self.limit(items)
        self.assertEqual(text.count("pinned"), hs.NAMED)
        self.assertIn("25 more", text)

    def record(self, days, free, **sizes):
        return {"at": NOW - days * DAY, "free": free * GIB, "items": {k: v * GIB for k, v in sizes.items()}}

    def test_fast_loss_of_space_names_what_grew(self):
        text = hs.fast_loss([self.record(2, 200, a=10, b=5), self.record(0, 120, a=70, b=6, c=15)], 30, NOW)
        self.assertIn("80 GiB", text)
        self.assertLess(text.index("a +60"), text.index("c +15"))

    def test_slow_or_old_loss_and_gains_are_quiet(self):
        for records in ([self.record(2, 200), self.record(0, 180)], [self.record(9, 300), self.record(0, 180)],
                        [self.record(1, 100), self.record(0, 180)], [self.record(0, 5)], []):
            self.assertEqual(hs.fast_loss(records, 30, NOW), "")

    def test_a_loss_is_measured_from_the_best_day_not_the_first(self):
        self.assertIn("80 GiB", hs.fast_loss([self.record(2.5, 150), self.record(1, 200), self.record(0, 120)], 30, NOW))


class Remembering(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "diag"

    def test_records_are_kept_in_order_and_bounded(self):
        for n in range(hs.RECORDS + 5):
            hs.remember(self.folder, {"at": n, "free": 1, "items": {}})
        got = hs.records(self.folder)
        self.assertEqual((len(got), got[-1]["at"]), (hs.RECORDS, hs.RECORDS + 4))

    def test_a_damaged_file_starts_over_and_never_raises(self):
        self.folder.mkdir()
        for text in ("{", "[1, 2]", '{"a": 1}', '[{"at": "x"}]', "\x00"):
            (self.folder / hs.RECORD_FILE).write_text(text)
            self.assertEqual(hs.records(self.folder), [])
        hs.remember(self.folder, {"at": 1, "free": 1, "items": {}})
        self.assertEqual(len(hs.records(self.folder)), 1)

    def test_one_failure_is_quiet_two_are_not_and_a_success_ends_it(self):
        self.assertEqual(hs.failed(self.folder, "daily run", "log too long", NOW - DAY), "")
        text = hs.failed(self.folder, "daily run", "log too long", NOW)
        self.assertIn("daily run has failed 2 times in a row", text)
        self.assertIn("log too long", text)
        hs.worked(self.folder, "daily run")
        self.assertEqual(hs.failed(self.folder, "daily run", "again", NOW), "")

    def test_failures_of_different_parts_are_counted_apart(self):
        hs.failed(self.folder, "daily run", "x", NOW)
        self.assertEqual(hs.failed(self.folder, "build cleanup", "y", NOW), "")

    def test_accepting_a_folder_is_remembered_with_its_size(self):
        hs.accept(self.folder, "W/big", 5)
        hs.accept(self.folder, "W/mid", 6)
        self.assertEqual(hs.accepted(self.folder), {"W/big": 5, "W/mid": 6})
        self.assertEqual(json.loads((self.folder / hs.ACCEPTED_FILE).read_text()), {"W/big": 5, "W/mid": 6})


if __name__ == "__main__":
    unittest.main()
