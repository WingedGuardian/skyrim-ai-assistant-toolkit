"""A name that a shell loop gives: `for f in Data; do rm -rf "$f"; done` was allowed up to 4.6, although `rm -rf Data` is
refused. The loop's words are read one by one, for every rule, and an unknown name under a protected folder that the command
spells out is refused whatever it is. Names that only the run knows (`ls | while read f`) stay a recorded limit."""
import sys

import pytest

from conftest import REPO
from test_skyguard_deletes import INSTALL, _windows_host, decide  # noqa: F401

sys.path.insert(0, str(REPO / "tools"))
from skyguard import shellparse  # noqa: E402


def readings(command):
    return [(e.program, *e.argv) for e in shellparse.parse(command, "bash").execs]


REFUSED = {
    "a folder": 'for f in Data; do rm -rf "$f"; done',
    "one of several words": 'for f in notes.txt Data; do rm -rf "$f"; done',
    "braces around the name": 'for f in Data; do rm -rf "${f}"; done',
    "no quotes": "for f in Data; do rm -rf $f; done",
    "a file under a spelled-out folder": 'for f in Skyrim.esm; do rm "Data/$f"; done',
    "a glob": 'for f in Data/*.esp; do rm "$f"; done',
    "after cd": 'cd Data; for f in *.esp; do rm "$f"; done',
    "a brace expansion": 'for f in {notes,Data}; do rm -rf "$f"; done',
    "a variable from before the loop": 'D=Data; for f in "$D"; do rm -rf "$f"; done',
    "the inner of two loops": 'for a in 1 2; do for f in Data; do rm -rf "$f"; done; done',
    "both loops' names": 'for d in Data; do for f in a.esp; do rm "$d/$f"; done; done',
    "a listing of each folder": 'for d in Data; do for f in $(ls "$d"); do rm "$d/$f"; done; done',
    "a listing read line by line": 'for d in Data; do ls "$d" | while read f; do rm "$d/$f"; done; done',
    "an if inside the loop": 'for f in Data; do if [ -e "$f" ]; then rm -rf "$f"; fi; done',
    "a subshell inside the loop": 'for f in Data; do (rm -rf "$f"); done',
    "a shell inside the loop": 'for f in Data; do bash -c "rm -rf $f"; done',
    "moved away": 'for f in Data; do mv "$f" C:/Temp/x; done',
    "a plugin written over": 'for f in A.esp; do echo x > "Data/$f"; done',
    "the command's own name": 'for c in rm; do $c -rf Data; done',
    "an unknown name under a spelled-out folder": 'ls Data | while read f; do rm "Data/$f"; done',
    "an unknown name moved from there": 'mv "Data/$X" C:/Temp/x',
}


@pytest.mark.parametrize("command", REFUSED.values(), ids=REFUSED)
def test_a_protected_name_from_a_loop_is_refused(command):
    (decision, reason), _ = decide(command, cwd=INSTALL)
    assert decision == "deny", reason


ALLOWED = {
    "names elsewhere": 'for f in C:/Temp/a C:/Temp/b; do rm -rf "$f"; done',
    "only read": 'for f in Data/*.esp; do sha256sum "$f"; done',
    "copied out": 'for f in Data/*.esp; do cp "$f" C:/Temp/; done',
    "another name in the body": 'for f in Data; do f=C:/Temp/x; rm -rf "$f"; done',
    "after the loop": 'for f in Data; do echo "$f"; done; f=C:/Temp/x; rm -rf "$f"',
    "text that only looks like a loop": "echo 'for f in Data; do rm -rf \"$f\"; done'",
    "a folder that is climbed out of again": 'rm "Data/$f/../../../../elsewhere/x"',
    "an unknown name elsewhere": 'rm "C:/Temp/$f"',
    "a counter": 'for i in 1 2 3; do echo "$i" > "C:/Temp/$i.txt"; rm "C:/Temp/$i.txt"; done',
}


@pytest.mark.parametrize("command", ALLOWED.values(), ids=ALLOWED)
def test_ordinary_loops_still_run(command):
    (decision, reason), _ = decide(command, cwd=INSTALL)
    assert decision != "deny", reason


def test_the_words_of_a_loop_are_read_beside_the_command_as_written():
    assert readings('for f in a "b c"; do rm "$f.txt"; done') == [("rm", "$f.txt"), ("rm", "a.txt"), ("rm", "b c.txt")]


def test_a_loop_is_over_after_done_and_a_while_inside_does_not_end_it():
    assert readings('for f in a; do while true; do :; done; rm "$f"; done; rm "$f"')[-3:] == [("rm", "$f"), ("rm", "a"), ("rm", "$f")]


def test_an_inner_loop_hides_the_name_of_the_outer_one():
    assert ("rm", "a") not in readings('for f in a; do for f in b; do rm "$f"; done; done')
    assert ("rm", "a") not in readings('for f in a; do for f in $(ls); do rm "$f"; done; done')


@pytest.mark.parametrize("command", ["for f; do rm \"$f\"; done", "for ((i=0;i<3;i++)); do rm \"x$i\"; done", "for f in; do rm \"$f\"; done",
                                     'for f in $(ls); do rm "$f"; done'], ids=["arguments", "arithmetic", "empty", "a listing"])
def test_loops_without_spelled_out_words_are_read_as_written(command):
    assert [r for r in readings(command) if r[0] == "rm"] == [("rm", readings(command)[-1][1])]


def test_two_long_loops_do_not_multiply_without_end():
    words = " ".join("w%d" % n for n in range(60))
    command = 'for a in {0}; do for b in {0}; do rm "$a/$b"; done; done'.format(words)
    assert len(readings(command)) <= shellparse.MAX_LOOP_READINGS + 1
