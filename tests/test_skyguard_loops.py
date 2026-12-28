"""A name that a shell loop gives: `for f in Data; do rm -rf "$f"; done` was allowed up to 4.6, although `rm -rf Data` is
refused. The loop is written out for each of its names and judged after the command as written, so it can only add refusals.
An unknown name under a protected folder that the command spells out is refused whatever it is. Names that only the run
knows (`ls | while read f`) stay a recorded limit."""
import sys
import time

import pytest

from conftest import REPO
from test_skyguard_deletes import INSTALL, _windows_host, decide  # noqa: F401

sys.path.insert(0, str(REPO / "tools"))
from skyguard import loops, shellparse  # noqa: E402

GO = {"S-DEL-INSTALL", "S-DEL-UNRESOLVED", "S-WRITE-PLUGIN"}
REFUSED = {
    "a folder": 'for f in Data; do rm -rf "$f"; done',
    "one of several words": 'for f in C:/Temp/a Data; do rm -rf "$f"; done',
    "braces around the name": 'for f in Data; do rm -rf "${f}"; done',
    "no quotes": "for f in Data; do rm -rf $f; done",
    "a file under a spelled-out folder": 'for f in Skyrim.esm; do rm "Data/$f"; done',
    "a glob": 'for f in Data/*.esp; do rm "$f"; done',
    "a glob without quotes": "for f in Data/*.esp; do rm $f; done",
    "after cd": 'cd Data; for f in *.esp; do rm "$f"; done',
    "a variable from before the loop": 'D=Data; for f in "$D"/*.esp; do rm "$f"; done',
    "cd in the loop": 'for d in Data; do cd "$d" && rm -f *.esp; done',
    "both loops' names": 'for d in Data; do for f in a.esp; do rm "$d/$f"; done; done',
    "a glob in the outer loop's folder": 'for d in Data; do for f in "$d"/*; do rm "$f"; done; done',
    "a listing of each folder": 'for d in Data; do for f in $(ls "$d"); do rm "$d/$f"; done; done',
    "a listing read line by line": 'for d in Data; do ls "$d" | while read f; do rm "$d/$f"; done; done',
    "no quotes, inner name unknown": "for d in Data; do for f in $(ls $d); do rm $d/$f; done; done",
    "the file's name only": 'for d in Data; do for f in C:/Temp/*.esp; do rm "$d/${f##*/}"; done; done',
    "basename": 'for f in C:/Temp/*.esp; do rm "Data/$(basename "$f")"; done',
    "an if inside the loop": 'for f in Data; do if [ -e "$f" ]; then rm -rf "$f"; fi; done',
    "a subshell inside the loop": 'for f in Data; do (rm -rf "$f"); done',
    "a shell inside the loop": 'for f in Data; do bash -c "rm -rf $f"; done',
    "piped to xargs, any order": 'for f in Data C:/Temp/a; do echo "$f" | xargs rm -rf; done',
    "through another name": 'for f in Data; do p="$f"; rm -rf "$p"; done',
    "the name in a message": 'for f in Data; do echo "f=$f"; rm -rf "$f"; done',
    "a value only if it is empty": 'for f in Data; do [ -z "$f" ] && f=x; rm -rf "$f"; done',
    "the loop over several lines": 'for f in Data\ndo\n  rm -rf "$f"\ndone',
    "the command's own words": 'for c in "rm -rf Data"; do $c; done',
    "moved away": 'for f in Data/a.nif; do mv "$f" C:/Temp/x; done',
    "a plugin written over": 'for f in A.esp; do echo x > "Data/$f"; done',
    "after the second loop's harmless words": 'for a in 1 2; do echo "$a"; done; for f in Data; do rm -rf "$f"; done',
    "an unknown name under a spelled-out folder": 'ls Data | while read f; do rm "Data/$f"; done',
    "an unknown name moved from there": 'mv "Data/$X" C:/Temp/x',
    "up and down again": 'rm "Data/sub/$f/../x.esp"',
}


@pytest.mark.parametrize("command", REFUSED.values(), ids=REFUSED)
def test_a_protected_name_from_a_loop_is_refused(command):
    (decision, reason), fired = decide(command, cwd=INSTALL)
    assert decision == "deny" and fired & GO, (reason, fired)


ALLOWED = {
    "names elsewhere": 'for f in C:/Temp/a C:/Temp/b; do rm -rf "$f"; done',
    "only read": 'for f in Data/*.esp; do sha256sum "$f"; done',
    "copied out": 'for f in Data/*.esp; do cp "$f" C:/Temp/; done',
    "renamed in place": 'for f in Data/meshes/*.nif; do mv "$f" "${f%.nif}.bak"; done',
    "renamed in place with a tool": 'for f in Data/meshes/*.nif; do mv "$f" "$(dirname "$f")/$(basename "$f" .nif).bak"; done',
    "another value in the body": 'for f in Data; do f=C:/Temp/x; rm -rf "$f"; done',
    "read in the body": 'for f in Data; do read -r f; rm -rf "$f"; done',
    "after the loop": 'for f in Data; do echo "$f"; done; f=C:/Temp/x; rm -rf "$f"',
    "a dollar in single quotes": "for f in Data; do rm -rf 'C:/Temp/$f'; done",
    "text that only looks like a loop": "echo 'for f in Data; do rm -rf \"$f\"; done'",
    "a word with a quote and a command in it": "for t in 'a\"; rm -rf Data; echo \"b'; do echo \"$t\"; done",
    "a word whose quote would turn text into commands": "for t in \"don't\"; do echo $t; done; echo 'x; rm -rf Data; y'",
    "a counter": 'for i in 1 2 3; do echo "$i" > "C:/Temp/$i.txt"; rm "C:/Temp/$i.txt"; done',
    "decompiled into a scratch folder": 'for f in Data/Scripts/a*.pex; do tools/Champollion/Champollion.exe "$f" -p C:/Temp/out; done',
    "caches": 'for d in __pycache__ .pytest_cache; do rm -rf "tests/$d"; done',
    "an unknown name elsewhere": 'rm "C:/Temp/$f"',
    "an unknown name beside the install": 'rm "C:/t7/$f.txt"',
    "an unknown name on the drive": 'rm "C:/$f"',
    "an unknown name here": 'rm "./$f"',
    "a folder that is climbed out of again": 'rm "Data/$f/../../../elsewhere/x"',
}


@pytest.mark.parametrize("command", ALLOWED.values(), ids=ALLOWED)
def test_ordinary_loops_still_run(command):
    (decision, reason), fired = decide(command, cwd=INSTALL)
    assert decision not in ("deny", "ask"), (reason, fired)


def test_a_save_with_a_number_stays_free_like_the_same_save_by_name():
    settings = "D:/Profiles/MO2/profiles/Default"
    for name in ("Save1.ess", "Save$n.ess"):
        assert decide('rm "Saves/{}"'.format(name), layout="config", cwd=settings)[0][0] != "deny", name


@pytest.mark.parametrize("before", [
    'for t in "don\'t"; do bash -c "echo $t"; done',
    "for t in %s; do bash -c \"%s $t\"; done" % (" ".join("w%d" % n for n in range(41)), "word " * 50),
    'for t in a b; do bash -c "g() { echo $t; }; g"; done',
], ids=["a quote in a word", "many words", "a function"])
def test_a_loop_never_hides_what_comes_after_it(before):
    assert decide(before + "; mv Data C:/Temp/x", cwd=INSTALL)[0][0] == "deny"
    assert decide(before + "; rm -f C:/Temp/x", cwd=INSTALL)[0][0] != "deny"


def test_a_word_that_is_an_option_does_not_hide_a_piped_command():
    assert decide('for o in -e; do echo $o "rm -rf Data" | sh; done', cwd=INSTALL)[0][0] == "deny"


@pytest.mark.parametrize("command, texts", [
    ('for f in a "b c"; do rm "$f.txt"; done; ls', ['rm "a.txt"; ls', 'rm "b c.txt"; ls']),
    ("for f in a/b.nif; do cp $f c/${f##*/} ${f%/*}/d ${f%.nif}.bak; done", ["cp a/b.nif c/b.nif a/d a/b.nif.bak"]),
    ("for f in a; do echo 'as $f' \"$f\" \\$f; done", ["echo 'as $f' \"a\" \\$f"]),
    ('for a in x; do for b in y; do rm "$a/$b"; done; done', ['for b in y; do rm "x/$b"; done', 'rm "x/y"']),
    ("bash -c 'for f in a; do rm \"$f\"; done'", []), ('for f a b; do rm "$f"; done', []),
    ('for f in a; do echo "$f"; done | xargs rm', ['{ echo "a"; } | xargs rm']),
    ("for f in d/*.nif d/x.nif e/x.nif; do rm $f; done", ["rm d/x.nif", "rm e/x.nif"]),
    ('for f in a; do for f in b; do rm "$f"; done; done', ['for f in a; do { rm "b"; }; done']),
    ('for f; do rm "$f"; done', []), ('for f in; do rm "$f"; done', []), ('for f in $(ls); do rm "$f"; done', []),
    ("for ((i=0;i<3;i++)); do rm x$i; done", []), ("for f in a; do ls; done", []), ("done; for f in a; do", []),
], ids=["words", "parts of a path", "quotes and escapes", "two loops", "in a quoted script", "no in", "piped on", "one for all of a kind", "the same name inside", "arguments", "empty", "a listing", "arithmetic", "not used", "broken"])
def test_what_a_loop_is_written_out_as(command, texts):
    assert list(loops.written_out(command)) == texts


def test_a_loop_in_a_quoted_script_has_no_place_in_the_commands_own_text():
    assert shellparse.loops_of("bash -c 'for f in a; do rm \"$f\"; done'") == ()


@pytest.mark.parametrize("command", [
    "for f in {}; do\n{}\ndone".format(" ".join("w%d" % n for n in range(256)), "\n".join('rm "$f/%d"' % n for n in range(400))),
    "".join("for f in a b; do " for _ in range(12)) + 'rm "$f"; ' + "done; " * 12,
    "".join("for v%d in a b; do " % n for n in range(12)) + "rm " + " ".join("$v%d" % n for n in range(12)) + "; " + "done; " * 12,
], ids=["many words and lines", "one name twelve times", "twelve loops"])
def test_the_work_for_loops_has_an_end(command):
    texts = list(loops.written_out(command))
    assert len(texts) <= loops.MAX_READINGS and sum(map(len, texts)) <= loops.MAX_CHARS
    start = time.perf_counter()
    decide(command, cwd="C:/Temp")
    assert time.perf_counter() - start < 20
