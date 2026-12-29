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
from skyguard import audit, engine, loops, paths, shell_rules, shellparse  # noqa: E402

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
    "a listing under a spelled-out folder": 'for f in $(ls Data); do rm "Data/$f"; done',
    "an unknown word under a spelled-out folder": 'for f in "$X"; do rm "Data/$f"; done',
    "a listing after another loop of that name": 'for f in a; do :; done; for f in $(ls Data); do rm "Data/$f"; done',
    "a name with a blank through another name": 'for f in "Data/a b"; do p=$f; rm "$p"; done',
    "folders of a glob, inside the one that can match": 'for d in C:/t7/*; do rm -rf "$d/Data"; done',
    "in a case arm": 'case "$1" in a) for f in Data; do rm -rf "$f"; done;; b) ls;; esac',
    "after a comment behind a bracket": 'for f in Data; do (# it\'s\n rm -rf "$f"); done',
    "a glob that can match the install": 'for d in C:/t7/*; do rm -rf "$d"; done',
    "a brace expansion": 'for f in {C:/Temp/a,Data}; do rm -rf "$f"; done',
    "numbers in braces": 'for i in {1..3}; do rm "Data/x$i.esp"; done',
    "after a comment with an apostrophe": 'for f in Data; do\n  # don\'t keep it\n  rm -rf "$f"\ndone',
    "a comment at the end, then a pipe": 'for f in Data; do echo "$f" # name\ndone | xargs rm -rf',
    "trimmed from itself": 'for f in Data/; do f=${f%/}; rm -rf "$f"; done',
    "made from itself": 'for f in a.esp; do f=${f%.esp}.bak; rm "Data/$f"; done',
    "one command of several": 'cd Data; for c in "cat a.esp" "rm b.esp"; do $c; done',
    "an unknown name under a spelled-out folder": 'ls Data | while read f; do rm "Data/$f"; done',
    "an unknown name moved from there": 'mv "Data/$X" C:/Temp/x',
    "up and down again": 'rm "Data/sub/$f/../x.esp"',
    "the protected folder renamed under a glob": 'for d in "C:/t7"/*; do mv "$d/Data" "$d/Data.off"; done',
    "text replaced by a pattern under a spelled-out folder": 'for f in a_b.nif; do rm "Data/${f/*_/x}"; done',
    "an escaped semicolon at the end of the body": "for d in Data; do find \"$d\" -name '*.esp' -exec rm {} \\;; done; echo done",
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
    "renamed in each folder": 'for d in Data/meshes/*; do mv "$d/old.nif" "$d/new.nif"; done',
    "renamed in each folder, with a slash": 'for d in Data/meshes/*/; do mv "$d/old.nif" "$d/new.nif"; done',
    "renamed after cd": 'cd Data/meshes; for d in *; do mv "$d/old.nif" "$d/new.nif"; done',
    "counts and lengths": 'for f in Data; do echo $# ${#f} a#b; done',
    "files elsewhere after cd, with an else": 'cd "//nas/share/old" && for f in "a 1.rar" "b.zip"; do rm -- "$f" && echo "gone: $f" || echo "failed: $f"; done',
    "another value in the body": 'for f in Data; do f=C:/Temp/x; rm -rf "$f"; done',
    "read in the body": 'for f in Data; do read -r f; rm -rf "$f"; done',
    "after the loop": 'for f in Data; do echo "$f"; done; f=C:/Temp/x; rm -rf "$f"',
    "a dollar in single quotes": "for f in Data; do rm -rf 'C:/Temp/$f'; done",
    "text that only looks like a loop": "echo 'for f in Data; do rm -rf \"$f\"; done'",
    "a word with a quote and a command in it": "for t in 'a\"; rm -rf Data; echo \"b'; do echo \"$t\"; done",
    "a word whose quote would turn text into commands": "for t in \"don't\"; do echo $t; done; echo 'x; rm -rf Data; y'",
    "a word that is only printed": 'for t in "x; rm -rf Data" "a > Data/b.esp" "# x"; do echo $t; done',
    "Python with a quote in it": "for n in \"it's\"; do python -c \"open('C:/Temp/$n.txt','w')\"; done",
    "a counter": 'for i in 1 2 3; do echo "$i" > "C:/Temp/$i.txt"; rm "C:/Temp/$i.txt"; done',
    "decompiled into a scratch folder": 'for f in Data/Scripts/a*.pex; do tools/Champollion/Champollion.exe "$f" -p C:/Temp/out; done',
    "caches": 'for d in __pycache__ .pytest_cache; do rm -rf "tests/$d"; done',
    "an unknown name elsewhere": 'rm "C:/Temp/$f"',
    "an unknown name beside the install": 'rm "C:/t7/$f.txt"',
    "an unknown name on the drive": 'rm "C:/$f"',
    "an unknown name here": 'rm "./$f"',
    "a folder that is climbed out of again": 'rm "Data/$f/../../../elsewhere/x"',
    "an escaped semicolon at the end of the body": "for d in /tmp/a /tmp/b; do find \"$d\" -name '*.tmp' -exec rm {} \\;; done; echo cleaned",
    "an escaped semicolon at the end of a line": "for d in /tmp/a; do\n  find \"$d\" -exec rm {} \\;\ndone; echo cleaned",
    "a copy whose folder is another text": 'for f in Data/meshes/a.nif; do rm -f "${f/#Data//tmp/out}"; done',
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
    ('for f in a "b c"; do rm "$f.txt"; done; ls', ['rm "a.txt"\n ls', 'rm "b c.txt"\n ls']),
    ('for f in a "b c"; do rm $f; done', ["rm a\n", 'rm "b" "c"\n']),
    ("for i in {1..3}; do rm x$i; done", ["rm x1\n"]), ("for f in {a,b}/c; do rm $f; done", ["rm a/c\n", "rm b/c\n"]),
    ("for f in d/*; do rm $f; done", ["rm d/x\n", "rm d/*\n"]),
    ("for f in a/b.nif; do cp $f c/${f##*/} ${f%/*}/d ${f%.nif}.bak; done", ["cp a/b.nif c/b.nif a/d a/b.nif.bak\n"]),
    ("for f in a; do echo 'as $f' \"$f\" \\$f; done", ["echo 'as $f' \"a\" \\$f\n"]),
    ('for a in x; do for b in y; do rm "$a/$b"; done; done', ['for b in y; do rm "x/$b"; done\n', 'rm "x/y"\n\n']),
    ("for f in d/a.nif; do rm $f ${f/a/b} ${f/d/e} ${f/%.nif/.bak} ${f/a/b\\/c} ${f/a.nif//tmp/x} ${f/?.nif/x}; done",
     ["rm d/a.nif d/a.nif ${f/d/e} d/a.nif ${f/a/b\\/c} ${f/a.nif//tmp/x} ${f/?.nif/x}\n"]),
    ("bash -c 'for f in a; do rm \"$f\"; done'", []), ('for f a b; do rm "$f"; done', []),
    ('for f in a; do echo "$f"; done | xargs rm', ['( echo "a"\n) | xargs rm']),
    ("for f in d/*.nif d/x.nif e/x.nif; do rm $f; done", ["rm d/x.nif\n", "rm d/*.nif\n", "rm e/x.nif\n"]),
    ('for f in a; do for f in b; do rm "$f"; done; done', ['for f in a; do ( rm "b"\n); done']),
    ('for f; do rm "$f"; done', []), ('for f in; do rm "$f"; done', []), ('for f in $(ls); do rm "$f"; done', []),
    ("for ((i=0;i<3;i++)); do rm x$i; done", []), ("for f in a; do ls; done", []), ("done; for f in a; do", []),
], ids=["words", "without quotes", "numbers", "braces", "a glob", "parts of a path", "quotes and escapes", "two loops",
       "text replaced in the name or the folder", "in a quoted script", "no in", "piped on", "one for all of a kind", "the same name inside", "arguments", "empty", "a listing", "arithmetic", "not used", "broken"])
def test_what_a_loop_is_written_out_as(command, texts):
    assert list(loops.written_out(command)) == texts


def test_blank_lines_and_open_braces_cost_no_time():
    start = time.perf_counter()
    list(loops.written_out('for f in a; do echo "$f"' + "\n" * 60_000 + "done"))
    list(loops.written_out("for f in {" + "," * 60_000 + '; do echo "$f"; done'))
    list(loops.written_out('for f in a; do echo "$f"; read ' + "x " * 30_000 + "; done"))
    assert time.perf_counter() - start < 10


def test_judging_the_readings_stops_after_its_time(monkeypatch):
    seen = []
    monkeypatch.setattr(loops, "SECONDS", 0.0)
    monkeypatch.setattr(shell_rules, "_decide_reading", lambda text, *rest: seen.append(text) or time.sleep(0.05))
    decide("for f in a b c d; do rm $f; done", cwd="C:/Temp")
    assert len(seen) <= 1


def test_the_refusals_that_guards_off_does_not_open_are_the_engines():
    never = {code.split(".", 1)[1] for code in engine.NEVER_SHADOW}
    assert shell_rules.LOOP_NEVER == shell_rules.LOOP_RULES & never and never - shell_rules.LOOP_RULES >= {"S-LIFT-RAW"}


def test_an_ask_about_the_guards_own_lock_stays_beside_a_loops_refusal():
    """With `guards off` the refusal is let through, and the ask must not go with it."""
    record = audit.Audit("")
    record.raw = lambda line: None
    record.hold()
    command = 'for f in Data; do rm -rf "$f"; done; bash tools/skyguard.sh lock disable'
    verdict = shell_rules.decide(command, paths.roots(INSTALL, "", {"SKYRIM_GAME_ROOT": INSTALL}), record, cwd=INSTALL, shell="bash")
    assert verdict.decision == "deny" and verdict.never is not None and verdict.never.decision == "ask"


@pytest.mark.parametrize("command", ['for f in Data .skyguard; do rm -rf "$f"; done', 'rm -rf Data; for f in .skyguard; do rm -rf "$f"; done'],
                         ids=["in the same loop", "after a refusal"])
@pytest.mark.parametrize("off", [True, False], ids=["guards off", "guards on"])
def test_guards_off_never_opens_what_a_later_name_would_change(command, off):
    record = audit.Audit("")
    record.raw = lambda line: None
    if off:
        record.hold()
    roots = paths.roots(INSTALL, "", {"SKYRIM_GAME_ROOT": INSTALL})
    verdict = shell_rules.decide(command, roots, record, cwd=INSTALL, shell="bash")
    assert verdict.decision == "deny" and [rule for rule, _ in record.fired] == ["S-DEL-INSTALL"]
    assert (verdict.never is not None and ".skyguard" in verdict.never.reason) is off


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
