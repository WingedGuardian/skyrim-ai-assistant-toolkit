"""Which reads show that somebody still uses a work folder.

Windows records when a file was last read. A build that links against a folder, and a script that runs from it, leave only
that trace, so housekeep keeps a folder that was read lately. But so does every text search through all the work folders,
and agents search them several times a day: on one machine on 2026-12-28, 75 of 76 GiB that nobody had written to for a week
stayed for that reason alone.

A search is told apart by its width: it reads in many folders within minutes. Such a read does not keep a folder. What it
may hide, an earlier read by a build or a program, is asked for directly: a folder stays when another build's files name it,
or a scheduled task, a running program or an agent's settings do. Whatever cannot be asked keeps the folder.

Not seen: a build made since the last walk through the work folders that used the folder before a search did; a program
started with a relative path from inside the folder; one whose command line Windows does not show; a folder with other than
plain letters in its path that a build names in an old Windows code page.

Only for a whole folder that goes to an archive, from which it can be put back. Rules that delete single files count every read.
"""
from __future__ import annotations

import collections
import functools
import html
import os
import re
import subprocess
from pathlib import Path

WINDOW_S = 600
KEPT_S = 3 * 86400                  # how far back a folder's reads are remembered
MANY_FOLDERS = 20                   # read in within one window: a search; with few folders, half of them, at least FEW
FEW = 5
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
SETTINGS = (".claude/settings.json", ".claude/settings.local.json", ".claude.json", ".mcp.json", ".codex/config.toml",
            ".codex/hooks.json", ".gemini/settings.json", ".agents/hooks.json", ".agents/mcp_config.json", "opencode.json",
            ".opencode/opencode.json")


def window(when) -> int:
    return int(when // WINDOW_S)


def searches(folders) -> set:
    """The windows in which a search ran, and their neighbours, where it began or ended. FOLDERS: the read windows of each."""
    folders = [set(windows) for windows in folders]
    many = min(MANY_FOLDERS, max(FEW, (len(folders) + 1) // 2))
    count = collections.Counter(w for windows in folders for w in windows)
    return {near for w, n in count.items() if n >= many for near in (w - 1, w, w + 1)}


def last_use(windows, searched, read) -> float:
    """When a file here was last read by something other than a search, at the latest; 0 if that is not known to have happened.
    READ is the last read of all, and counts when WINDOWS does not know it."""
    if window(read) not in windows:
        return read
    return max((min(read, (w + 1) * WINDOW_S) for w in windows if w not in searched), default=0.0)


def plain(text) -> str:
    """TEXT as paths in it are compared: small letters, single forward slashes, no XML escapes and no `\\ ` for a space (two
    backslashes in a JSON file)."""
    return re.sub(r"//+", "/", re.sub(r"\\+ ", " ", html.unescape(text)).replace("\\", "/")).lower()


@functools.lru_cache(maxsize=None)
def spellings(folder) -> set:
    """FOLDER as a text may name it: the path as it is configured, and where it really is."""
    return {plain(path).rstrip("/") for path in (os.path.abspath(folder), os.path.realpath(folder))}


def names(text, folder) -> bool:
    """TEXT (see plain) names FOLDER or something in it, in full or by its last two names, and not a neighbour that only
    starts the same."""
    for path in spellings(folder):
        short = "/".join(path.split("/")[-2:])
        if short in text and re.search(r"(?:{}|(?<![\w.-]){})(?![\w.-])".format(re.escape(path), re.escape(short)), text):
            return True
    return False


def _output(*command) -> str:
    got = subprocess.run(command, capture_output=True, timeout=60, stdin=subprocess.DEVNULL, **NO_WINDOW)
    if got.returncode or not got.stdout.strip():
        raise OSError("{} gave no answer (exit {})".format(command[0], got.returncode))
    if got.stdout[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return got.stdout.decode("utf-16", "replace")
    return got.stdout.decode("utf-8", "replace")


def system_texts(root, home=None) -> list:
    """[(who, text)] of everything that can run something from a work folder. Raises OSError when any of it cannot be asked."""
    try:
        texts = [("a scheduled task", _output("schtasks", "/Query", "/XML", "ONE")),
                 ("a running program", _output("powershell", "-NoProfile", "-NonInteractive", "-Command",
                                              "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                                              # not as output, which a console may cut into lines
                                              "[Console]::Out.Write(((Get-CimInstance Win32_Process).CommandLine -join [char]10))"))]
    except subprocess.SubprocessError as error:
        raise OSError("what runs on this computer could not be asked ({})".format(type(error).__name__)) from error
    for base in (Path(root), Path(home or Path.home())):
        for name in SETTINGS:
            try:
                texts.append(("an agent's settings ({})".format(name),
                              (base / name).read_text(encoding="utf-8", errors="replace")))
            except FileNotFoundError:
                continue
    return [(who, plain(text)) for who, text in texts]


def named_in(text, folders) -> set:
    """Which of FOLDERS ({parent: {last name}}, both plain) TEXT names, or something in them."""
    found = set()
    for parent, children in folders.items():
        lengths, at = {len(child) for child in children}, text.find(parent + "/")
        while at != -1:
            start = at + len(parent) + 1
            for length in lengths:
                child = text[start:start + length]
                if child in children and not re.match(r"[\w.-]", text[start + length:start + length + 1]):
                    found.add(parent + "/" + child)
            at = text.find(parent + "/", start)
    return found


class Users:
    """Who names one of FOLDERS. Each source is asked once, on the first question, and the answer kept: make a new one for
    each plan, and for each folder that is about to go."""

    def __init__(self, root, folders, builds, config_texts, check=lambda: None):
        """BUILDS: the folders with a CMakeCache.txt that the last walk found, or None when it cannot be relied on:
        none was finished yet, it is too old, or it did not cover every folder.
        CONFIG_TEXTS(build) gives the texts that name what it uses, and raises OSError when they cannot be read."""
        self.root, self.builds, self.config_texts, self.check = root, builds, config_texts, check
        self.folders = {}
        for path in {path for folder in folders for path in spellings(folder)}:
            parent, _, child = path.rpartition("/")
            self.folders.setdefault(parent, set()).add(child)
        self._system = self._built = None

    def running(self, folder) -> str:
        """Who can run something from FOLDER, or "". What cannot be asked is a reason of its own."""
        if not "".join(Path(folder).parts[-2:]).isascii():
            return "something (its name cannot be looked for in scheduled tasks and programs)"
        if self._system is None:
            try:
                self._system = system_texts(self.root)
            except OSError as error:
                self._system = [("something ({})".format(error), None)]
        return next((who for who, text in self._system if text is None or names(text, folder)), "")

    def building(self, folder) -> str:
        """The build outside FOLDER whose CMake or Ninja files name it, or ""."""
        if self.builds is None:
            return "a build (no recent and complete search for builds)"
        if self._built is None:
            self._built = {}
            for build in self.builds:
                self.check()
                own = tuple(path + "/" for path in spellings(build))
                try:
                    for text in self.config_texts(Path(build)):
                        for name in named_in(plain(text), self.folders):
                            if not any(path.startswith(name + "/") for path in own):
                                self._built.setdefault(name, "the build {}".format(build))
                except OSError as error:
                    if os.path.lexists(build):              # whom it uses is not known: then it may be anything
                        self._built[""] = "a build that could not be read ({}: {})".format(build, error)
        return self._built.get("") or next((self._built[path] for path in spellings(folder) if path in self._built), "")
