"""B7 (a wait loop that times out and carries on): a loop that only counts to a fixed bound waits for nothing."""
from __future__ import annotations

import os
import sys
import unittest
from collections import Counter
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from codehair.vendor import mod_issue_finder as mif  # noqa: E402


def b7(body: str):
    text = "scriptname CountTest extends Quest\n\nint property nGrow = 10 auto\nint property limit = 50 auto\n\n" \
           "function Run()\n" + body + "endFunction\n"
    src = mif.parse_psc(Path("CountTest.psc"), text)
    findings = []
    mif.check_loops("Mod", {"counttest": src}, findings, Counter())
    return [f for f in findings if getattr(f, "check", None) == "B7"]


class CountedLoops(unittest.TestCase):
    def test_an_animation_step_loop_to_a_fixed_bound_is_not_a_wait_loop(self):
        # the Shinso 2.1 blade-growth shape: step, wait a frame, step again, nGrow times
        self.assertEqual(b7("    int stp = 1\n    while stp < nGrow\n        Utility.Wait(0.05)\n        stp += 1\n"
                            "    endWhile\n    Debug.Trace(\"grown\")\n"), [])

    def test_a_time_bounded_wait_on_a_flag_is_still_reported(self):
        # the Campfire shape with a literal limit: it waits, counts, and nothing after the loop tests the flag
        self.assertTrue(b7("    bool done = false\n    float waited = 0.0\n    while !done && waited < 8.0\n"
                           "        Utility.Wait(0.1)\n        waited += 0.1\n    endWhile\n    Debug.Trace(\"go\")\n"))

    def test_a_flag_next_to_a_variable_bound_is_still_reported(self):
        self.assertTrue(b7("    bool done = false\n    int i = 0\n    while !done && i < limit\n"
                           "        Utility.Wait(0.1)\n        i += 1\n    endWhile\n    Debug.Trace(\"go\")\n"))

    def test_a_loop_whose_counter_the_body_never_writes_is_not_a_counted_loop(self):
        # `loaded` moves only in an event handler: the loop waits on the comparison, so the bound is not dropped
        self.assertTrue(b7("    int expected = 5\n    while loaded < expected\n        Utility.Wait(0.5)\n"
                           "    endWhile\n    Debug.Trace(\"all loaded\")\n"))


if __name__ == "__main__":
    unittest.main()
