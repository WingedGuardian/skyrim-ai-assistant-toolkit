r"""What a bash `for` loop runs, written out: `for f in Data a.txt; do rm "$f"; done` runs `rm "Data"` and `rm "a.txt"`.

The parser knows a variable only from a plain assignment, so a loop's name read as unknown, and `for f in Data; do rm -rf
"$f"; done` was allowed although `rm -rf Data` is refused. written_out() gives the command once for each word, with the
loop replaced by its body and the name by the word. shell_rules.decide judges each text by itself, after the command as
written: a reading can add a refusal and never takes one away, and one that cannot be read is dropped.

ONE FOR MANY. Files of one kind in one folder are judged alike, so one of them stands for all. A glob in a file name is
replaced by a plain letter: which files it finds does not matter, only where they are.

KNOWN LIMITS (each leaves the command judged as written, where the name is unknown):
  - words that only the run knows (`$(ls)`), `while read`, `select`, and `for ((...))`;
  - a loop inside a quoted script (`bash -c 'for ...'`), a here-document or backticks, and PowerShell's and cmd's loops;
  - the name used outside the loop's body: in a function defined before it, or after `done`;
  - the name after the body itself sets it, and `${NAME...}` forms beyond the usual ones for paths (_VALUE_OF);
  - what is beyond MAX_READINGS texts or MAX_CHARS characters.
"""
from __future__ import annotations

import re
from typing import Iterator, List, Optional, Set

from . import shellparse

MAX_READINGS = 64
MAX_CHARS = 100_000             # of all readings together. MEASURED: 6 s at worst; a hook's answer after 60 s is not heard
_UNSAFE = re.compile(r"[\"`\n\r]|\$\(")      # would change what the text around it means, or only the run knows it
_GLOB = re.compile(r"\*+|\?|\[[^\]/]*\]")
_BRACES = re.compile(r"\{[^{}/]*[,.][^{}/]*\}")


def _stand_in(value: str) -> str:
    """VALUE with a glob in its last name replaced by a letter."""
    folder, slash, name = value.replace("\\", "/").rpartition("/")
    return folder + slash + (_GLOB.sub("x", name) or name)


def _values(loop) -> List[str]:
    """The words of LOOP that its text gives, one for all files of a kind in a folder."""
    seen, out = set(), []
    for raw, value, _ in loop.words:
        if not value or _UNSAFE.search(value) or (_BRACES.search(value) and raw == value):
            continue
        value = _stand_in(value)
        folder, slash, name = value.rpartition("/")
        dot = name.rfind(".")
        kind = (folder + slash, name[dot:].lower()) if dot > 0 else value
        if kind not in seen:
            seen.add(kind)
            out.append(value)
    return out


def _path_part(value: str, operator: str) -> str:
    """What `${NAME<operator>}` gives of a path, as far as it matters where the path is."""
    folder, slash, name = value.rpartition("/")
    if operator == "##*/":
        return name
    if operator in ("%/*", "%/*/"):
        return folder if slash else value
    return value                                    # `%.nif`, `/a/b`, `,,`: another name in the same folder


def _uses(name: str):
    n = re.escape(name)
    return re.compile(r"""\$\((?P<tool>basename|dirname)\s+(?:--\s+)?"?\$\{?%s\}?"?(?:\s+[\w.*"'-]+)?\s*\)"""
                      r"""|\$\{%s(?P<operator>[%%#/,^:@][^}]*)?\}|\$%s(?![A-Za-z0-9_])""" % (n, n, n))


def _sets(name: str):
    """The body gives NAME another value from here on: an assignment, read, or a loop, as a statement of its own."""
    n = re.escape(name)
    return re.compile(r"(?:^|[;\n{(]|\bdo\b)\s*(?:%s\+?=|read\s[^;\n|&]*\b%s\b|for\s+%s\s)" % (n, n, n))


def _replace(body: str, name: str, value: str) -> Optional[str]:
    """BODY with NAME's uses replaced by VALUE, outside single quotes; None when it has none."""
    uses, end = _uses(name), _sets(name).search(body)
    end = end.start() if end else len(body)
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
        elif c == "$" and i < end:
            m = uses.match(body, i)
            if m:
                part = {"basename": "##*/", "dirname": "%/*"}.get(m["tool"]) or m["operator"] or ""
                out.append(_path_part(value, part))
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
        for loop in shellparse.loops_of(text):
            if loop.start < past or loop.end > stop:
                continue
            head, tail, any_use = text[:loop.start], text[loop.end:], False
            for value in _values(loop):
                body = _replace(text[loop.body:loop.done], loop.name, value)
                if body is None:
                    break
                any_use = True
                body = body.strip().strip(";")
                # In braces only where it matters: the parser follows assignments in the command's own list alone.
                alone = head.rstrip(" \t")[-1:] in ("", ";", "\n") and tail.lstrip(" \t")[:1] in ("", ";", "\n")
                reading = head + (body if alone else "{ " + body + "; }") + tail
                left[0], left[1] = left[0] - 1, left[1] - len(reading)
                if min(left) < 0:
                    return
                yield reading
                yield from within(reading, loop.start, len(reading) - len(tail))
            if any_use:
                past = loop.end                     # else its inner loops are still to be written out
    if "for" in command:
        yield from within(command, 0, len(command))


def spelled_names(command: str) -> Set[str]:
    """The loop names whose every word the text gives: written_out() judges them."""
    return {loop.name for loop in shellparse.loops_of(command)
            if not any(dynamic for _, _, dynamic in loop.words)} if "for" in command else set()
