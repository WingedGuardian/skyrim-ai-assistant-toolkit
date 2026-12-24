r"""The hash of a guard file as GUARD-FILES.sha256 records it (Plan 6 Task 12, R12; fix round 1, C1).

setup.sh writes the interpreter into eight shipped guard files on every install: `PY='{{PYTHON_PATH}}'` in the six
Claude hooks and the Codex .sh entry, `$PY = '{{PYTHON_PATH}}'` in the Codex .ps1 entry, and `{{BASH_PATH}}` in both
Codex entries (setup.sh, "Configure hook scripts"). Hashed as installed, every configured install would banner those
eight files on every session start, and a real edit would hide among them.

So a file is hashed in its REPO form: in the files setup.sh configures (CONFIGURED), the ONE line of each slot is put
back to its token before hashing -- and only when the line has the exact shape setup.sh writes (the whole line is
`PY='<a single-quoted value>'`, with the shell's '\'' escape or PowerShell's '' escape inside). Anything else on that
line (`PY=/tmp/fake`, a trailing command, a second PY line) is left as it is and therefore hashes as a difference.
The configured PowerShell entry may carry a leading UTF-8 BOM so PowerShell 5.1
reads non-ASCII paths correctly; that encoding marker is normalized too.

The value a slot held is returned too. setup.sh writes ONE interpreter (and one bash) into every file, so the caller
compares them across files (consistent_values): a file whose value disagrees with the others was edited after setup
and is reported as differing even though its normalised hash matches. Residue: an edit that sets the same value in all
eight files at once is not seen by the hash (the per-call S-SELF-GUARD note still is).

One more file is hashed without what setup adds to it: the shipped .codex/config.toml, where `tools/agent-mailbox.py
setup` appends the agent-mailbox MCP server as one marked five-line block (the shared core's mcp_registration writes
it). Only a block in exactly that shape is taken out, together with the blank line written before it: the marker
comment, the `[mcp_servers.agent-mailbox]` header, `command` and `args` as single-line TOML strings, and the fixed
approval line, at the END of the file (where `add` puts it). A string that runs over several lines, a line added inside
the block, a block anywhere but last, a second block or any key outside it is left in place and hashes as a
difference. The table name is fixed, but `command` could name any program: so its value is returned as the `python`
slot, and inconsistent() reports the file when it is not the interpreter setup.sh wrote into the hooks
(tools/agent-mailbox.py registers that same interpreter). The session start also compares the whole registration with
what setup writes (session._mailbox_drift), which covers `args` and Claude Code's .mcp.json.
"""
from __future__ import annotations

import collections
import hashlib
import json
import re
from typing import Dict, Iterable, List, Tuple

_SH_VALUE = r"((?:[^'\r\n]|'\\'')*)"            # PY_Q: ' -> '\''
_PS_VALUE = r"((?:[^'\r\n]|'')*)"               # PY_PS: ' -> ''
SH_PY = ("python", re.compile(r"PY='" + _SH_VALUE + r"'"), b"PY='{{PYTHON_PATH}}'", "'\\''")
SH_BASH = ("bash", re.compile(r"BASH_EXE='" + _SH_VALUE + r"'"), b"BASH_EXE='{{BASH_PATH}}'", "'\\''")
PS_PY = ("python", re.compile(r"\$PY = '" + _PS_VALUE + r"'"), b"$PY = '{{PYTHON_PATH}}'", "''")
PS_BASH = ("bash", re.compile(r"\$BASHEXE = '" + _PS_VALUE + r"'"), b"$BASHEXE = '{{BASH_PATH}}'", "''")

# The files setup.sh's two configure loops rewrite, and the slots each holds (tests/test_skyguard_self_rules.py checks
# this against setup.sh's own loop lists).
CONFIGURED = {
    ".claude/hooks/protect-bash.sh": (SH_PY,),
    ".claude/hooks/protect-files.sh": (SH_PY,),
    ".claude/hooks/protect-mcp.sh": (SH_PY,),
    ".claude/hooks/backup-before-edit.sh": (SH_PY,),
    ".claude/hooks/snapshot-before-tool.sh": (SH_PY,),
    ".claude/hooks/session-kb-guard.sh": (SH_PY,),
    ".claude/hooks/save-sentinel.sh": (SH_PY,),
    ".codex/hooks/skyguard-entry.ps1": (PS_PY, PS_BASH),
    ".codex/hooks/skyguard-entry.sh": (SH_PY, SH_BASH),
}


# The servers mcp_registration may have appended to a shipped file, by the file (tools/agent-mailbox.py: NAME).
REGISTERED = {".codex/config.toml": ("agent-mailbox",)}
_MARK = "# {}: added by modding-agent-harness mcp_registration; remove it with the same tool"   # mcp_registration.MARK
_TOML_STR = rb'"(?:[^"\\\x00-\x1f\x7f]|\\[btnfr"\\]|\\u[0-9A-Fa-f]{4})*"'               # one basic string, one line
_COMMAND = re.compile(rb"command = " + _TOML_STR)
_ARGS = re.compile(rb"args = \[(?:" + _TOML_STR + rb"(?:, " + _TOML_STR + rb")*)?\]")


def normalises(rel: str) -> bool:
    """Whether `rel` is hashed in a repo form other than its bytes as they are."""
    rel = rel.replace("\\", "/")
    return rel in CONFIGURED or rel in REGISTERED


def _without_block(data: bytes, name: str) -> Tuple[bytes, Dict[str, str]]:
    """(`data` without the marked block for server `name`, {"python": its command}) when the block has exactly the shape
    mcp_registration writes and ends the file; else (data, {})."""
    nl = b"\r\n" if b"\r\n" in data else b"\n"
    at = data.find(_MARK.format(name).encode("utf-8") + nl)
    if at < 0:                          # (text before the marker on its line stays in what is hashed)
        return data, {}
    lines = data[at:].split(nl, 5)
    if (len(lines) != 6 or lines[5] != b"" or lines[1] != "[mcp_servers.{}]".format(name).encode("utf-8")
            or not _COMMAND.fullmatch(lines[2]) or not _ARGS.fullmatch(lines[3])
            or lines[4] != b'default_tools_approval_mode = "approve"'):
        return data, {}
    try:
        command = json.loads(lines[2][len(b"command = "):].decode("utf-8"))    # a TOML basic string is JSON here
    except ValueError:
        return data, {}
    start = at - len(nl) if data[:at].endswith(nl + nl) else at       # the blank line written before the block
    return data[:start], {"python": command}


def normalised(rel: str, data: bytes) -> Tuple[bytes, Dict[str, str]]:
    """(the repo form of `data`, {slot: the value it held}). Files in neither CONFIGURED nor REGISTERED come
    back unchanged."""
    for name in REGISTERED.get(rel.replace("\\", "/"), ()):
        data, held = _without_block(data, name)
        if held:
            return data, held
    slots = CONFIGURED.get(rel.replace("\\", "/"))
    if not slots:
        return data, {}
    if rel.replace("\\", "/").endswith(".ps1") and data.startswith(b"\xef\xbb\xbf"):
        # An encoding marker makes UTF-8 paths readable by PowerShell 5.1; it
        # adds no command or policy. Keep the canonical source hash stable.
        data = data[3:]
    lines = data.split(b"\n")
    done, values = set(), {}
    for i, raw in enumerate(lines):
        cr = raw.endswith(b"\r")
        body = raw[:-1] if cr else raw
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for name, rx, token, esc in slots:
            if name in done:
                continue
            m = rx.fullmatch(text)
            if m:
                done.add(name)
                values[name] = m.group(1).replace(esc, "'")
                lines[i] = token + (b"\r" if cr else b"")
                break
    return b"\n".join(lines), values


def digest(rel: str, data: bytes) -> Tuple[str, Dict[str, str]]:
    body, values = normalised(rel, data)
    return hashlib.sha256(body).hexdigest(), values


def inconsistent(per_file: Iterable[Tuple[str, Dict[str, str]]]) -> List[str]:
    """The files whose slot value disagrees with what the other configured files hold (the most common value per slot;
    a tie names every holder of a minority value, never none)."""
    per_file = list(per_file)
    out = []
    for slot in ("python", "bash"):
        held = [(f, v[slot]) for f, v in per_file if slot in v]
        counts = collections.Counter(v for _, v in held)
        if len(counts) <= 1:
            continue
        top = max(counts.values())
        winners = [v for v, c in counts.items() if c == top]
        keep = winners[0] if len(winners) == 1 else None
        out += [f for f, v in held if v != keep and f not in out]
    return out
