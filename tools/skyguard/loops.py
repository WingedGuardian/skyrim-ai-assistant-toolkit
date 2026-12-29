r"""What a bash `for` loop runs, written out: `for f in Data a.txt; do rm "$f"; done` runs `rm "Data"` and `rm "a.txt"`.

The parser knows a variable only from a plain assignment, so a loop's name read as unknown, and `for f in Data; do rm -rf
"$f"; done` was allowed although `rm -rf Data` is refused. written_out() gives the command once for each word, with the
loop replaced by its body and the name by the word. shell_rules.decide judges each text by itself, after the command as
written: a reading can add a refusal and never takes one away, and one that cannot be read is dropped.

ONE FOR MANY. Files of one kind in one folder are judged alike, so one of them stands for all. A glob in a file name is
read twice: with a plain letter in its place, because a rule can only place a plain name, and as it is, because it can match
a protected folder.

KNOWN LIMITS (each leaves the command judged as written, where the name is unknown):
  - words that only the run knows (`$(ls)`), words with a quote, a backtick or a line break in them, `while read`, `select`,
    `for ((...))`, and `for f in a; { ...; }`;
  - a loop inside a quoted script (`bash -c 'for ...'`), a here-document or backticks, and PowerShell's and cmd's loops;
  - what follows an apostrophe in a here-document, or a `#` in quotes inside quotes, in the loop's body;
  - the name used outside the loop's body: in a function defined before it, or after `done`;
  - the name after the body itself sets it from something else, and `${NAME...}` forms beyond the usual ones for paths;
  - what is beyond MAX_READINGS texts or MAX_CHARS characters, and what is not judged within SECONDS;
  - refusals that shell_rules.LOOP_RULES does not name (`attrib -r`, an in-place sed, a tool's own rules).
"""
from __future__ import annotations

import re
from typing import Iterator, List, NamedTuple, Optional, Set

from . import shellparse

MAX_READINGS = 64
MAX_CHARS = 100_000             # of all readings together
SECONDS = 5.0                   # for judging all of them (shell_rules.decide): a hook's answer after 60 s is not heard
_UNSAFE = re.compile(r"[\"`\n\r]|\$\(")      # would change what the text around it means, or only the run knows it
_GLOB = re.compile(r"\*+|\?|\[[^\]/\[]{0,64}\]")
_NUMBERS = re.compile(r"\{(\d{1,4})\.\.(\d{1,4})\}")
_ASSIGNED = re.compile(r"(?:^|[\s;&|({])[A-Za-z_]\w{0,63}\+?=\Z")
_PLAIN = re.compile(r"[\w./:~+@%,=*?\[\]$-]*")


class _Values(NamedTuple):
    values: List[str]
    all: bool                   # every word of the loop is among them, or judged by one of them


def _braces(raw: str, value: str) -> Optional[List[str]]:
    """What bash makes of `{a,b}` and `{1..3}` in a word without quotes; None when that is not certain."""
    if "{" not in value.replace("${", ""):
        return [value]
    if raw != value:
        return [value] if raw[:1] in "'\"" else None
    first = _NUMBERS.search(value)
    if first:                                       # numbers lead to the same place: the first stands for all
        value = value[:first.start()] + first.group(1) + value[first.end():]
        return _braces(value, value) if not _NUMBERS.search(value) else None
    found = shellparse._brace_alts(value)
    certain = 1 < len(found) < shellparse._BRACE_CAP and not any("{" in one.replace("${", "") for one in found)
    return found if certain else None


def _values(loop) -> _Values:
    seen, out, every = set(), [], True
    for raw, value, _ in loop.words:
        found = None if not value or _UNSAFE.search(value) else _braces(raw, value)
        if found is None:
            every = False
            continue
        for one in found:
            one = one.replace("\\", "/")
            folder, slash, name = one.rstrip("/").rpartition("/")
            plain = folder + slash + _GLOB.sub("x", name) + one[len(one.rstrip("/")):]
            for reading in dict.fromkeys((plain, one)):
                name = reading.rstrip("/").rpartition("/")[2]
                dot = name.rfind(".")
                # A word with a blank can be a whole command (`for c in "rm a.esp"; do $c; done`): never one of many.
                kind = (folder + slash, name[dot:].lower(), reading == plain) if dot > 0 and " " not in reading else reading
                if kind not in seen:
                    seen.add(kind)
                    out.append(reading)
    return _Values(out, every)


# The `;` before `done` ends the body. The one of `find ... -exec rm {} \\;` is a word: without it the next line would join.
_LAST_SEPARATOR = re.compile(r"(?:(?<!\\);\s*)+$")


def _path_part(value: str, operator: str) -> Optional[str]:
    """What `${NAME<operator>}` gives of a path, as far as it matters where the path is. None when that cannot be said."""
    folder, slash, name = value.rpartition("/")
    if operator[:1] == "/":
        old, _, new = operator[1:].lstrip("/#%").partition("/")
        if "\\" in operator or "/" in new or any(c in old for c in "*?[$`") or old in folder + slash:
            return None                             # it can put the file into another folder
    if operator == "##*/":
        return name
    if operator in ("%/*", "%/*/"):
        return folder if slash else value
    return value                                    # `%.nif`, `/a/b`, `,,`: another name in the same folder


def _uses(name: str):
    n = re.escape(name)
    return re.compile(r"""\$\((?P<tool>basename|dirname)[ \t]+(?:--[ \t]+)?"?\$\{?%s\}?"?(?:[ \t]+[\w.*"'-]{1,64})?[ \t]*\)"""
                      r"""|\$\{%s(?P<operator>[%%#/,^:@][^}]*)?\}|\$%s(?![A-Za-z0-9_])""" % (n, n, n))


def _sets(name: str):
    """The body gives NAME another value from here on: an assignment (to its end), read, or a loop, each as a statement."""
    n = re.escape(name)
    return re.compile(r"""(?:^|[;\n{(]|\bdo\b)[ \t]*(?:%s\+?=(?:"[^"\n]*"|'[^'\n]*'|[^\s;&|"'])*"""
                      r"""|read[ \t][^;\n|&]{0,200}?\b%s\b|for[ \t]+%s\s)""" % (n, n, n))


def _in_words(value: str) -> str:
    """VALUE as bash puts it into a command without quotes: split at blanks, and never read as shell again."""
    return " ".join('"%s"' % part for part in value.split()) or value


def _replace(body: str, name: str, value: str) -> Optional[str]:
    """BODY with NAME's uses replaced by VALUE, outside single quotes and without comments; None when it has none."""
    uses, end = _uses(name), _sets(name).search(body)
    end = end.end() if end else len(body)
    out, i, single, double, found = [], 0, False, False, False
    while i < len(body):
        c = body[i]
        if single:
            single = c != "'"
        elif c == "\\":
            out.append(body[i:i + 2])
            i += 2
            continue
        elif c == "'" and not double:
            single = True
        elif c == '"':
            double = not double
        elif c == "#" and not double and (i == 0 or body[i - 1] in " \t\n;&|("):
            stop = body.find("\n", i)
            i = len(body) if stop < 0 else stop      # a comment runs nothing, and its quotes open nothing
            continue
        elif c == "$" and i < end:
            m = uses.match(body, i)
            if m:
                part = {"basename": "##*/", "dirname": "%/*"}.get(m["tool"]) or m["operator"] or ""
                new = _path_part(value, part)
                if new is None:                     # stays a use of a name nobody knows, as in the command itself
                    out.append(m.group(0))
                    i, found = m.end(), True        # without the loop around it, the name is unknown to every rule
                    continue
                # `p=$f` takes the value whole, blanks and all.
                whole = double or _PLAIN.fullmatch(new)
                out.append(new if whole else '"%s"' % new if _ASSIGNED.search(body, 0, i) else _in_words(new))
                i, found = m.end(), True
                continue
        out.append(c)
        i += 1
    return "".join(out) if found else None


def written_out(command: str) -> Iterator[str]:
    """The command once for each word of each of its loops, inner loops written out too."""
    left = [MAX_READINGS, MAX_CHARS]

    def within(text: str, start: int, stop: int) -> Iterator[str]:
        past = start                                # inner loops belong to the text their outer loop gives
        for loop in shellparse.loops_of(text) if len(text) <= left[1] else ():
            if loop.start < past or loop.end > stop:
                continue
            head, tail, any_use = text[:loop.start], text[loop.end:], False
            # In brackets only where it matters: the parser follows assignments in the command's own list alone. Not in
            # braces: a `||` in the body would then speak for a `cd x &&` before the loop, as if that could have failed.
            alone = head.rstrip(" \t")[-1:] in ("", ";", "\n") and tail.lstrip(" \t")[:1] in ("", ";", "\n")
            after = tail.lstrip(" \t")
            rest = "\n)" + tail if not alone else "\n" + (after[1:] if after[:1] == ";" and after[:2] != ";;" else after)
            for value in _values(loop).values:
                if left[0] < 1 or left[1] < len(text):
                    return
                body = _replace(text[loop.body:loop.done], loop.name, value)
                if body is None:
                    break
                any_use = True
                reading = head + ("" if alone else "( ") + _LAST_SEPARATOR.sub("", body.strip()) + rest
                left[0], left[1] = left[0] - 1, left[1] - len(reading)
                yield reading
                yield from within(reading, loop.start, len(reading) - len(rest))
            if any_use:
                past = loop.end                     # else its inner loops are still to be written out
    if "for" in command:
        yield from within(command, 0, len(command))


def spelled_names(command: str) -> Set[str]:
    """The names that only loops give whose every word written_out() reads."""
    if "for" not in command or len(command) > MAX_CHARS:
        return set()
    found = [(loop.name, _values(loop).all) for loop in shellparse.loops_of(command, unfinished=True)]
    return {name for name, every in found if every} - {name for name, every in found if not every}
