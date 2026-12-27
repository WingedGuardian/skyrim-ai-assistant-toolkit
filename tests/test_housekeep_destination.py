"""Where finished work may go: a NAS or second drive the user named, else a zip on the same drive when that saves space."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import housekeep_destination as hd  # noqa: E402

GIB = 1024 ** 3


class Choosing(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.work = self.base / "work"
        self.work.mkdir()
        self.nas = self.base / "nas"
        self.nas.mkdir()
        hd.mark(self.nas)
        self.free = {"nas": 5000 * GIB, "home": 100 * GIB}
        self.drives = []

    def fill(self, compressible):
        for n in range(8):
            (self.work / ("%d.dat" % n)).write_bytes(b"the same line\n" * 20000 if compressible else os.urandom(280000))

    def choose(self, root="", size=10 * GIB, floor=20 * GIB):
        def free(path):
            return self.free["nas" if Path(path) == self.nas or self.nas in Path(path).parents else "home"]
        return hd.choose(self.work, size, archive_root=str(root), local_root=self.base / "home" / "archive", floor=floor,
                         free=free, other_drives=lambda path: self.drives)

    def test_the_place_the_user_named_is_used(self):
        self.fill(False)                                                    # moving away helps whatever the content is
        got = self.choose(self.nas)
        self.assertEqual((got["folder"], got["ask"]), (str(self.nas), ""))

    def test_a_named_place_that_is_away_is_waited_for_and_nothing_else_is_used(self):
        self.fill(True)
        self.drives = [("D:\\", 900 * GIB)]
        got = self.choose(self.base / "unplugged" / "archive")
        self.assertIsNone(got["folder"])
        self.assertIn("cannot be reached", got["why"])
        self.assertFalse((self.base / "unplugged").exists())

    def test_a_named_folder_that_is_missing_is_never_made(self):
        self.fill(True)
        self.assertIsNone(self.choose(self.nas / "archive")["folder"])
        self.assertFalse((self.nas / "archive").exists())

    def test_a_full_named_place_is_not_used(self):
        self.fill(True)
        self.free["nas"] = 25 * GIB
        got = self.choose(self.nas)
        self.assertIsNone(got["folder"])
        self.assertIn("room", got["why"])

    def test_without_a_named_place_work_that_shrinks_is_zipped_on_the_same_drive(self):
        self.fill(True)
        got = self.choose()
        self.assertEqual(got["folder"], str(self.base / "home" / "archive"))
        self.assertGreater(got["saves"], 0.9)

    def test_without_a_named_place_work_that_does_not_shrink_stays(self):
        self.fill(False)
        got = self.choose()
        self.assertIsNone(got["folder"])
        self.assertIn("would not save", got["why"])

    def test_zipping_on_the_same_drive_never_eats_the_last_room(self):
        self.fill(True)
        self.free["home"] = 29 * GIB
        got = self.choose()
        self.assertIsNone(got["folder"])
        self.assertIn("room", got["why"])

    def test_another_drive_is_offered_and_never_taken(self):
        self.fill(False)
        self.drives = [("F:\\", 300 * GIB), ("D:\\", 900 * GIB), ("E:\\", 40 * GIB)]
        got = self.choose()
        self.assertIsNone(got["folder"])
        self.assertIn("D:\\", got["ask"])
        self.drives = [("E:\\", 40 * GIB)]                                   # hardly room for this one folder
        self.assertNotIn("E:\\", self.choose()["ask"])

    def test_with_nowhere_to_go_the_user_is_told_the_choices(self):
        self.fill(False)
        ask = self.choose()["ask"]
        for word in ("delete", "keep", "archive_root"):
            self.assertIn(word, ask)

    def test_an_empty_folder_needs_no_place(self):
        got = self.choose(size=0)
        self.assertEqual((got["folder"], got["ask"]), (None, ""))


class Sampling(unittest.TestCase):
    def test_the_sample_looks_at_large_files_and_reads_little(self):
        with tempfile.TemporaryDirectory() as folder:
            for n in range(50):
                Path(folder, "%d.txt" % n).write_bytes(b"small and very compressible " * 10)
            Path(folder, "video.bin").write_bytes(os.urandom(6_000_000))
            self.assertLess(hd.saving(folder), 0.1)

    def test_an_unreadable_folder_promises_nothing(self):
        self.assertEqual(hd.saving("no such folder"), 0.0)


if __name__ == "__main__":
    unittest.main()
