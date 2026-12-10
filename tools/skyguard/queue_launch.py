"""S-LAUNCH-OUTSIDE-QUEUE: refuse a shell command that itself starts Skyrim, its SKSE loader or SteamVR.

User ruling 2026-12-09: every game start goes through the shared launch queue (`bash tools/vr-headless.sh run ...
--queue`), which waits for a turn and backs up what the test changes. The instruction files say so; this rule is the
narrow backstop for a command typed past them. NARROW by design (the user: "they need to be narrowly blocking"):
it refuses only a command whose text STARTS one of these programs, never one that merely names them.

Refused:
  A. Steam asked to start Skyrim VR, Skyrim SE, Skyrim (LE) or SteamVR: `steam://rungameid|run|launch/<id>` or
     `-applaunch <id>` (ids 611670, 489830, 72850, 250820).
  A2. GOG Galaxy or the Epic Games Launcher asked to start Skyrim SE/AE: `GalaxyClient.exe /command=runGame
     /gameId=<id>` and `com.epicgames.launcher://apps/<app>?action=launch`, bound to Skyrim's own ids (below), so
     another game started through either store is not caught. A direct start of the game exe is case B on any store.
  B. A shell segment whose command (after `if/then/do/!`, `env`, `nohup`, `time`, `timeout N`, `call`) is one of the
     programs below, or hands one to a runner: `start ["title"] [/d dir] X`, `cmd /c|/k X`, `Start-Process|saps
     [-FilePath] X`, `Invoke-Item|ii X`, `& X`.
Not refused (data, not a start): tasklist / Get-Process / hashes / copies / greps naming the exe, a path in a string,
an `import` of a launcher, and `vr-headless` itself.

LIMITS, stated: a script FILE that starts the game when run (`python runner.py`) and a path held in a variable are
not seen. vr-headless's own queue check (`require_held_turn`) and the instructions are the enforcement there.
Fail OPEN, never silently (like detached.py): an error in this detector allows the command and the engine writes the
error to the audit log, because this rule guards an order of operations, not a file.
"""
from __future__ import annotations

import ntpath
import re

PROGRAMS = frozenset(("skyrimvr", "sksevr_loader", "skyrimse", "skse64_loader", "skse_loader", "tesv",
                      "skyrimselauncher", "skyrimvrlauncher", "vrstartup", "vrmonitor", "vrserver", "vrcompositor"))
STEAM_RE = re.compile(r"(?:-applaunch[\s'\",]+|steam://(?:rungameid|run|launch)/)(611670|489830|72850|250820)\b", re.I)
# Skyrim SE/AE on GOG and Epic (checked 2026-12-10). GOG: 1711230643 is "The Elder Scrolls V: Skyrim Special Edition"
# (gogdb.org/product/1711230643; Vortex game-skyrimse GOG_ID; MO2 game_skyrimse's registry key), 1162721350 the
# "Skyrim Anniversary Upgrade" (gogdb.org; MO2 game_skyrimse's other registry key). Epic: ac82db5035584c7f8a2c548d98c86b2c
# (Vortex game-skyrimse EPIC_ID; MO2 game_skyrimse) and 5d600e4f59974aeba0259c7734134e27 (MO2 game_skyrimse only).
# Galaxy's shortcut form `/command=runGame /gameId=<id>` is community-documented (GOG forum, Playnite), not official.
GOG_IDS = "1711230643|1162721350"
GALAXY_RE = re.compile(r"/command=rungame\b.*?/gameid=[\"']?(?:%s)\b|/gameid=[\"']?(?:%s)\b.*?/command=rungame\b"
                       % (GOG_IDS, GOG_IDS), re.I)
# The app name may stand alone or end a `<namespace>%3A<item>%3A<app>` triple, as newer Epic shortcuts write it.
EPIC_RE = re.compile(r"com\.epicgames\.launcher://apps/(?:[^\s'\"?]*?(?:%3a|:))?"
                     r"(?:ac82db5035584c7f8a2c548d98c86b2c|5d600e4f59974aeba0259c7734134e27)\?[^\s'\"]*\baction=launch\b", re.I)
STORE_LAUNCHERS = ("explorer", "galaxyclient", "epicgameslauncher")


def _store_start(text):
    """The GOG Galaxy / Epic start of Skyrim SE/AE in this text, or None."""
    return GALAXY_RE.search(text) or EPIC_RE.search(text)
PREFIX = frozenset(("if", "elif", "then", "else", "do", "while", "until", "!", "{", "(", "time", "env", "nohup",
                    "call", "exec"))
RUNNERS = frozenset(("start", "cmd", "cmd.exe", "start-process", "saps", "invoke-item", "ii", "&", "."))
SHELLS = frozenset(("bash", "sh", "pwsh", "powershell"))
ASSIGNMENT_RE = re.compile(r"^\w+=")
STEAM_RUNNERS = RUNNERS | {"steam", "explorer"}
SHELL_TEXT_FLAGS = frozenset(("-c", "-lc", "-ic", "-command", "/c"))
# The body may not hold anything that lets bash keep the brace open (a quoted or nested `}`) or that runs code
# (`$(`, backticks): `${x:-'}'} ; ./sksevr_loader.exe` must split (re-review round 2).
BRACED_VAR_RE = re.compile(r"""\$\{(?:env:)?[A-Za-z_][A-Za-z0-9_]*[^}\s;|&'"`$(){}<>]*\}""")


def _name(word):
    word = word.strip("\"'`()")
    base = ntpath.basename(word.replace("/", "\\")).lower()
    return base[:-4] if base.endswith(".exe") else base


def _unquote(text):
    """Remove one matching pair of outer quotes (never more: `"'a' + b"` keeps its inner string)."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def _words(segment):
    """Whitespace-separated words, a quoted stretch (even mid-word: `S="a b"`) staying inside its word."""
    words, current, quote, escaped = [], [], None, False
    for ch in segment:
        if escaped:
            current.append(ch)
            escaped = False
        elif quote:
            current.append(ch)
            if ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            current.append(ch)
        elif ch.isspace():
            if current:
                words.append("".join(current))
                current = []
        else:
            current.append(ch)
    if current:
        words.append("".join(current))
    return words


def _started(words):
    """The program this segment starts, or ""."""
    i = 0
    while i < len(words):
        word = words[i].lower()
        if word in PREFIX:
            i += 1
        elif word == "timeout" and i + 1 < len(words):
            i += 2
        elif words[i].startswith("$") and "=" in words[i] or (words[i].startswith("$") and words[i + 1:i + 2] == ["="]):
            # PowerShell `$v = <expression>`: the expression is what runs (`$p = Start-Process X` starts X)
            value = words[i].split("=", 1)[1] if "=" in words[i] else ""
            rest = words[i + 2:] if "=" not in words[i] else words[i + 1:]
            following = ([value] if value else []) + rest
            if following and following[0][:1] in ("'", '"'):
                return ""                                    # a string value: data, never run
            return _started(following)
        elif ASSIGNMENT_RE.match(words[i]):                  # bash VAR=value before the command
            i += 1
        else:
            break
    if i >= len(words):
        return ""
    head = words[i].lower().strip("\"'")
    steam = STEAM_RE.search(" ".join(words[i:]))
    if steam and (STEAM_RE.match(head) or head in STEAM_RUNNERS or _name(words[i]) in ("steam", "explorer")):
        return steam.group(0)
    store = _store_start(" ".join(words[i:]))
    if store and (head in STEAM_RUNNERS or _name(words[i]) in STORE_LAUNCHERS):
        return store.group(0)
    if _name(words[i]) in SHELLS:                           # bash -lc "...", pwsh -Command "...": judge the text
        rest = words[i + 1:]
        while rest and rest[0].startswith("-") and rest[0].lower() not in SHELL_TEXT_FLAGS:
            rest = rest[1:]
        if len(rest) >= 2 and rest[0].lower() in SHELL_TEXT_FLAGS:
            return _judge(_unquote(" ".join(rest[1:])), _name(words[i]) in ("pwsh", "powershell"))
        return ""
    if _name(words[i]) in PROGRAMS:
        return words[i].strip("\"'")
    if head not in RUNNERS:
        return ""
    rest = words[i + 1:]
    if head in ("start-process", "saps"):
        return _start_process_target(rest)
    while rest and (rest[0].lower() in ("/c", "/k", "/b", "/wait", "/min", "/max", "-filepath", "-wait", "-nonewwindow")
                    or rest[0].startswith("/d") or (head == "start" and rest[0] in ('""', "''"))):
        if rest[0].lower() == "/d" and len(rest) > 1:
            rest = rest[1:]
        rest = rest[1:]
    if rest and rest[0].lower() in ("start", "start-process"):  # cmd /c start X
        return _started(rest)
    if rest and _name(rest[0]) in PROGRAMS:
        return rest[0].strip("\"'")
    return ""


#: Start-Process options that take a value (the value is never the program).
VALUED = frozenset(("-argumentlist", "-args", "-workingdirectory", "-windowstyle", "-verb", "-credential",
                    "-redirectstandardoutput", "-redirectstandarderror", "-redirectstandardinput", "-environment"))


def _start_process_target(rest):
    """The program `Start-Process` would start: its -FilePath value, else its first positional argument."""
    j = 0
    while j < len(rest):
        word = rest[j].lower()
        if word in ("-filepath", "-path", "-fp"):
            target = rest[j + 1] if j + 1 < len(rest) else ""
            break
        if word in VALUED:
            j += 2
            continue
        if word.startswith("-"):
            j += 1
            continue
        target = rest[j]
        break
    else:
        return ""
    if _name(target) in PROGRAMS:
        return target.strip("\"'")
    steam = STEAM_RE.search(target)
    if steam:
        return steam.group(0)
    store = _store_start(target if _name(target) not in STORE_LAUNCHERS else " ".join(rest))
    return store.group(0) if store else ""


def finding(req):
    """The offending text in this shell request, or "". Errors raise; engine allows the call and logs them."""
    if req.kind != "shell" or not isinstance(req.command, str) or not req.command:
        return ""
    return _judge(req.command, (getattr(req, "shell", None) or "").lower() in ("powershell", "pwsh"))


HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")


def _without_bodies(command):
    """Drop heredoc bodies (`<<'EOF' ... EOF`) and PowerShell here-strings (`@' ... '@`): text, not commands."""
    lines, out, end = command.splitlines(), [], None
    for line in lines:
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        if end is None and line.rstrip().endswith(("@'", '@"')):
            end = line.rstrip()[-1] + "@"
            out.append(line)
            continue
        match = HEREDOC_RE.search(line)
        if match:
            end = match.group(2)
        out.append(line)
    return "\n".join(out)


def _segments(command, powershell=False):
    """Split at ; | & && || and newlines OUTSIDE quotes (a `grep -E 'a|b'` pattern is one argument). A command
    substitution (`$(...)`, and in bash a backtick pair) runs its body: the body becomes segments of its own, judged
    like any command, and the text after its closing `)` / backtick resumes the OUTER command and quote state, where
    the substitution stands as one placeholder word (round-3 review: `"$(true; ./sksevr_loader.exe)"` must split
    inside, and `sha256sum "$(pwd)/SkyrimVR.exe"` is still a hash). In PowerShell a backtick is an escape."""
    parts, current, quote = [], [], None
    stack = []                                  # open substitutions: [outer current, outer quote, kind, depth]
    i = 0
    while i < len(command):
        ch = command[i]
        if quote == "'":
            current.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        opens = command[i:i + 2] == "$(" or (ch == "`" and not powershell and not (stack and stack[-1][2] == "`"))
        if opens and quote in (None, '"'):
            stack.append([current, quote, "(" if ch == "$" else "`", 0])
            current, quote = [], None
            i += 2 if ch == "$" else 1
            continue
        if quote == '"':
            current.append(ch)
            if ch == '\\' and i + 1 < len(command):
                current.append(command[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
            i += 1
            continue
        if stack and quote is None:
            kind = stack[-1][2]
            if kind == "(" and ch == "(":
                stack[-1][3] += 1
            elif (kind == "(" and ch == ")" and stack[-1][3] == 0) or (kind == "`" and ch == "`"):
                parts.append("".join(current))
                current, quote, _, _ = stack.pop()
                current.append("_")             # the substitution is one word of the outer command
                i += 1
                continue
            elif kind == "(" and ch == ")":
                stack[-1][3] -= 1
        if ch in "'\"":
            quote = ch
            current.append(ch)
        elif braced := BRACED_VAR_RE.match(command, i):
            # `${GAME}/SkyrimVR.exe` / `${env:G}`: one well-formed variable, never spanning ; | & or a newline
            # (review A-M1; re-review N1: an unbounded match swallowed `${ ; ./sksevr_loader.exe ; }` whole).
            current.append(braced.group())
            i = braced.end()
            continue
        elif ch in ";|\n{}" or (ch == "&" and command[i:i + 2] == "&&"):
            parts.append("".join(current))
            current = []
            if command[i:i + 2] in ("&&", "||"):
                i += 1
        else:
            current.append(ch)
        i += 1
    parts.append("".join(current))
    while stack:                                # an unclosed substitution: its outer text is a segment too
        parts.append("".join(stack.pop()[0]))
    return [part.strip() for part in parts if part.strip()]


def _judge(command, powershell=False):
    lowered = command.lower()
    if not any(name in lowered for name in PROGRAMS) and not STEAM_RE.search(command) and not _store_start(command):
        return ""
    for segment in _segments(_without_bodies(command), powershell):
        hit = _started(_words(segment))
        if hit:
            return hit
    return ""
