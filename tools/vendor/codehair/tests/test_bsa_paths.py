"""BSA script extraction must stay inside its destination folder, whatever names the archive carries."""
from __future__ import annotations

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from codehair.vendor import mod_issue_finder as mif  # noqa: E402


def make_bsa(path: Path, folder: str, name: str, data: bytes):
    """A minimal uncompressed BSA v104 with one folder and one file (folder and file names stored)."""
    fold = folder.encode("latin-1") + b"\0"
    fname = name.encode("latin-1") + b"\0"
    offset = 36 + 16 + 1 + len(fold) + 16 + len(fname)
    head = b"BSA\0" + struct.pack("<IIIIIIIH", 104, 36, 3, 1, 1, len(fold), len(fname), 0) + b"\0\0"
    block = bytes([len(fold)]) + fold + struct.pack("<QII", 0, len(data), offset)
    path.write_bytes(head + struct.pack("<QII", 0, 1, 0) + block + fname + data)


class BsaPaths(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.dest = self.tmp / "a" / "b" / "dest"

    def written(self):
        return sorted(p.relative_to(self.tmp).as_posix() for p in self.tmp.rglob("*.pex"))

    def test_a_normal_script_is_extracted(self):
        make_bsa(self.tmp / "ok.bsa", "scripts", "good.pex", b"PEX")
        n, problems = mif.bsa_extract_scripts(self.tmp / "ok.bsa", self.dest)
        self.assertEqual((n, problems), (1, []))
        self.assertEqual(self.written(), ["a/b/dest/scripts/good.pex"])

    def test_dot_dot_in_a_folder_name_cannot_leave_the_destination(self):
        make_bsa(self.tmp / "trap.bsa", "scripts\\..\\..\\..\\escaped", "x.pex", b"PEX")
        n, problems = mif.bsa_extract_scripts(self.tmp / "trap.bsa", self.dest)
        self.assertEqual(n, 0)
        self.assertTrue(problems, "a refused entry must be reported")
        self.assertEqual(self.written(), [])

    def test_dot_dot_in_a_file_name_cannot_leave_the_destination(self):
        make_bsa(self.tmp / "trap2.bsa", "scripts", "..\\..\\..\\escaped.pex", b"PEX")
        n, problems = mif.bsa_extract_scripts(self.tmp / "trap2.bsa", self.dest)
        self.assertEqual(n, 0)
        self.assertEqual(self.written(), [])

    def test_an_absolute_name_cannot_leave_the_destination(self):
        # aim at a WRITABLE place outside the destination: a drive root would fail for permissions and hide the bug
        outside = str(self.tmp / "outside" / "abs.pex").replace("/", "\\")
        (self.tmp / "outside").mkdir()
        make_bsa(self.tmp / "trap3.bsa", "scripts", outside, b"PEX")
        n, problems = mif.bsa_extract_scripts(self.tmp / "trap3.bsa", self.dest)
        self.assertEqual([p for p in self.written() if not p.startswith("a/b/dest/")], [])
        self.assertEqual(n, 0)

    def test_a_unc_name_is_refused_before_the_file_system_sees_it(self):
        # resolving, creating or writing \\\\host\\share\\x.pex would make Windows contact that host: refuse on the
        # text. Every file-system call on such a path is intercepted here, so even a failing run contacts nothing,
        # and the host name is under the reserved .invalid domain besides.
        seen = []
        real = {name: getattr(Path, name) for name in ("resolve", "mkdir", "write_bytes")}

        def guard(name):
            def call(path, *a, **k):
                if str(path).startswith("\\\\") or "trap.invalid" in str(path):
                    seen.append((name, str(path)))
                    raise AssertionError("{} on a path outside the destination: {}".format(name, path))
                return real[name](path, *a, **k)
            return call
        make_bsa(self.tmp / "trap4.bsa", "scripts", "\\\\trap.invalid\\share\\x.pex", b"PEX")
        for name in real:
            setattr(Path, name, guard(name))
        try:
            n, problems = mif.bsa_extract_scripts(self.tmp / "trap4.bsa", self.dest)
        except AssertionError:
            n, problems = None, []
        finally:
            for name, fn in real.items():
                setattr(Path, name, fn)
        self.assertEqual(seen, [])
        self.assertEqual(n, 0)
        self.assertTrue(problems, "a refused entry must be reported")

if __name__ == "__main__":
    unittest.main()
