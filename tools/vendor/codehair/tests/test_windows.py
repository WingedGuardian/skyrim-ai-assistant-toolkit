"""Child processes must never open a console window on Windows (a scan runs from agents and scheduled tasks)."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from codehair.checks import papyrus  # noqa: E402

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def calls_without_creationflags(path):
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess" and \
                node.func.attr in ("run", "Popen", "call", "check_call", "check_output"):
            if not any(k.arg == "creationflags" for k in node.keywords):
                bad.append("{}:{}".format(os.path.relpath(path, ROOT), node.lineno))
    return bad


class NoConsoleWindow(unittest.TestCase):
    def test_every_child_process_call_passes_creationflags(self):
        bad = []
        for dirpath, _dirs, files in os.walk(os.path.join(ROOT, "codehair")):
            for f in files:
                if f.endswith(".py"):
                    bad += calls_without_creationflags(os.path.join(dirpath, f))
        self.assertEqual(bad, [], "subprocess calls that can open a console window on Windows")

    def test_decompile_starts_champollion_without_a_window(self):
        with mock.patch.object(papyrus.subprocess, "run") as run:
            papyrus._decompile("Champollion.exe", "x.pex", "out")
        self.assertTrue(run.called)
        flags = run.call_args.kwargs.get("creationflags", 0)
        self.assertEqual(flags & NO_WINDOW, NO_WINDOW if os.name == "nt" else 0)


class PapyrusSubcommand(unittest.TestCase):
    """`codehair papyrus` runs the review engine as a child. Inside a console it shares that console (no window opens
    and Ctrl+C reaches it), even when its output is redirected to a file; with no console at all it runs windowless
    and gets the caller's output handles."""

    def run_papyrus(self, console):
        from codehair import cli
        # a real file, not os.devnull: Windows reports NUL as a terminal, which would hide the redirect
        import tempfile
        with tempfile.TemporaryFile("w") as redirected, mock.patch.object(cli, "_has_console", return_value=console), \
                mock.patch("subprocess.run") as run, mock.patch.object(sys, "stdout", redirected):
            run.return_value.returncode = 0
            cli._papyrus(["--mod", ROOT])
        return run.call_args.kwargs

    def test_inside_a_console_with_redirected_output_the_child_shares_the_console(self):
        kw = self.run_papyrus(console=True)
        self.assertEqual(kw.get("creationflags", 0), 0)
        self.assertIsNone(kw.get("stdout"))

    def test_without_a_console_the_child_is_windowless_and_gets_the_output_handles(self):
        kw = self.run_papyrus(console=False)
        self.assertEqual(kw.get("creationflags", 0) & NO_WINDOW, NO_WINDOW if os.name == "nt" else 0)
        self.assertIsNotNone(kw.get("stdout"))


if __name__ == "__main__":
    unittest.main()
