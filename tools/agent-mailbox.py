#!/usr/bin/env python3
"""Messages between agent sessions: add the shared core's agent-mailbox MCP server to this install.

    python tools/agent-mailbox.py setup  [--hosts claude,codex,...]   add it (setup.sh: --unless-removed)
    python tools/agent-mailbox.py status [--hosts ...]                        is it registered, and who has joined
    python tools/agent-mailbox.py remove [--hosts ...]                        take it out; setup.sh then leaves it out
    python tools/agent-mailbox.py wake on|off|status                          delivery, for every session on this PC

Hosts: claude, codex, antigravity, opencode. Without --hosts: setup takes Claude Code, Codex and OpenCode, and Antigravity
where its toolkit hook is registered; status and remove take all four.

The server, the store and the per-prompt MAILBOX line live in the shared core (tools/modding_harness/mailbox.py; the
line rides the session charter's prompt hook). This file only says WHERE: the server runs this install's vendored
copy with the hooks' interpreter (below), under the label `skyrim`, and registration keeps its backups and
receipts in .skyguard/agent-mailbox/. Writing the registration is mcp_registration's job: it refuses an
`agent-mailbox` entry it did not write, and removal restores the original file when nothing else changed it.

`remove` takes out only what its receipts say this tool wrote: the entry, and for Claude Code the two approvals beside it.
Without a receipt the same text may be the user's own: it stays, `remove` names it and exits 1.

`remove` leaves a REMOVED-<host> marker there for each host whose file has no agent-mailbox server any more, so the next
setup.sh run (every toolkit update runs one) does not quietly add it back for that host. `setup` run by hand adds it again and clears the
marker of each host it set up.

The command is the hooks' interpreter (SKYGUARD_PYTHON in skyrim-paths.env, forward slashes), whichever Python runs this
file: the session-start guard check compares the two (tools/skyguard/guard_hash.py) and session._mailbox_drift compares
the whole entry with what this file would write now. Setup by hand registers Codex too, on any system; setup.sh does it
only where Codex's toolkit hooks are configured.

`wake off` stops the mailbox from handing messages to sessions by itself (docs/agent-mailbox.md). It writes a switch
into the mailbox's own folder, so it reaches every session on this computer within seconds, running ones included;
`wake on` removes it. Messages wait meanwhile and are shown when a session reads its mail.
`wake on` is refused unless a person runs it at a terminal (pipes and the null device do not count): switching waking
off is the user's decision, and an agent asked by a message to undo it is stopped. It is a check, not a lock: the
switch is a file in the mailbox folder.

Exit: 0 done (or nothing to do), 1 refused or something left in place, 2 bad arguments.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from modding_harness import mailbox, mcp_registration  # noqa: E402 -- after the path insert

NAME = "agent-mailbox"
LABEL = "skyrim"
STATE = ROOT / ".skyguard" / "agent-mailbox"
REMOVED = "REMOVED-{}"


def hooks_python(root: Path = None) -> str:
    """The hooks' interpreter (SKYGUARD_PYTHON, which setup.sh records in skyrim-paths.env), else this one; forward
    slashes, as setup spells it. Whichever Python runs this file, setup by hand and the session-start check then agree
    (update_check._python reads it the same way)."""
    try:
        from skyguard import paths
        recorded = paths.read_install(str(root or ROOT), {}).first("SKYGUARD_PYTHON")
    except Exception:  # noqa: BLE001 -- no recorded interpreter: this one
        recorded = None
    return Path(recorded if recorded and Path(recorded).is_file() else sys.executable).as_posix()


def server(root: Path = None, python: str = None):
    """(command, args) the hosts start: the vendored core server, run by the hooks' interpreter. `root` defaults to
    this file's own resolved install root, the spelling setup registered."""
    root = Path(root or ROOT)
    script = (root / "tools" / "modding_harness" / "mailbox.py").as_posix()
    return (python or hooks_python(root),
            ["-B", script, "serve", "--label", LABEL, "--project", root.as_posix()])


def entry_left(host):
    """HOST's file that still has an agent-mailbox server after `remove`, else None. Codex's block carries this tool's own
    mark, so it is taken out without a receipt too."""
    name = {"claude": mcp_registration.CLAUDE_FILES[0], **mcp_registration.ONE_FILE}.get(host)
    if name is None or not (ROOT / name).is_file():
        return None
    servers = json.loads((ROOT / name).read_text(encoding="utf-8-sig")).get("mcp" if host == "opencode" else "mcpServers")
    return name if NAME in (servers or {}) else None


def approvals_left(host):
    """What still approves an agent-mailbox server in Claude Code's settings.local.json after `remove`. It would approve
    whatever server gets this name next."""
    path = ROOT / mcp_registration.CLAUDE_FILES[1]
    if host != "claude" or not path.is_file():
        return []
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    permissions = settings.get("permissions")
    allowed = permissions.get("allow") if isinstance(permissions, dict) else None
    return ['"{}" in {}'.format(value, key) for value, key, present in (
        (NAME, "enabledMcpjsonServers", settings.get("enabledMcpjsonServers")),
        ("mcp__" + NAME, "permissions.allow", allowed)) if isinstance(present, list) and value in present]


def at_a_terminal() -> bool:
    """True when a person is typing this: the shared core's check, which an agent's shell tool does not pass."""
    return mailbox.at_a_terminal()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("setup", "status", "remove", "wake"))
    parser.add_argument("state", nargs="?", choices=("on", "off", "status"), help="for `wake`")
    parser.add_argument("--hosts", default="", help="comma-separated: claude, codex, antigravity, opencode")
    parser.add_argument("--unless-removed", action="store_true",
                        help="setup only: skip each host `remove` took the server out of (setup.sh uses this)")
    args = parser.parse_args(argv)
    if (args.command == "wake") != (args.state is not None):
        parser.error("`wake` takes on, off or status; the other commands take no state")
    if args.command == "wake":
        if args.state == "on" and not at_a_terminal():
            print("waking was not switched on: `wake on` is the user's to run, in their own terminal (on Windows: "
                  "PowerShell or Command Prompt)")
            return 1
        if args.state != "status":
            try:
                mailbox.set_wake(args.state == "on")
            except OSError as exc:
                print("could not turn waking {}: {}".format(args.state, exc))
                return 1
        print("waking idle sessions: {}".format("on" if mailbox.wake_enabled() else "off"))
        return 0
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()] or [
        h for h in ("claude", "codex", "antigravity", "opencode")
        if args.command != "setup" or h != "antigravity" or (ROOT / ".agents" / "hooks.json").is_file()]
    if args.command == "setup" and args.unless_removed:
        left = [h for h in hosts if (STATE / REMOVED.format(h)).is_file()]
        for host in left:
            print("{}: left out, as `python tools/agent-mailbox.py remove` asked; `... setup` adds it again".format(host))
        hosts = [h for h in hosts if h not in left]
    command, cmd_args = server()
    code = 0
    for host in hosts:
        marker = STATE / REMOVED.format(host)
        try:
            if args.command == "setup":
                changed = mcp_registration.add(ROOT, host, NAME, command, cmd_args, STATE)
                print("{}: {}".format(host, "added ({})".format(", ".join(changed)) if changed else "already set up"))
                marker.unlink(missing_ok=True)
            elif args.command == "remove":
                changed = mcp_registration.remove(ROOT, host, NAME, command, cmd_args, STATE)
                left = entry_left(host)
                if changed or not left:
                    print("{}: {}".format(host, "removed ({})".format(", ".join(changed)) if changed else "not set up"))
                approvals = approvals_left(host)
                if left or approvals:
                    code = 1
                    stays = ["the agent-mailbox entry in {}".format(left)] if left else []
                    if approvals:
                        stays.append("{} in {}".format(" and ".join(approvals), mcp_registration.CLAUDE_FILES[1]))
                    print("{}: left in place: {}. There is no record that the toolkit wrote this, so it may be your own.{} If you want "
                          "it gone, delete it there by hand{}.".format(
                              host, "; ".join(stays),
                              " While it is there, Claude Code does not ask before it uses a server of this name." if approvals else "",
                              " and run this again, so that later setup runs leave the server out" if left else ""))
                if left:
                    continue
                STATE.mkdir(parents=True, exist_ok=True)
                marker.write_text("removed {} by tools/agent-mailbox.py remove; setup.sh leaves the server out for {} "
                                  "until `python tools/agent-mailbox.py setup` is run\n".format(
                                      time.strftime("%Y-%m-%d %H:%M"), host), encoding="utf-8")
            else:
                state = mcp_registration.check(ROOT, host, NAME, command, cmd_args, STATE)
                print("{}: {}{}".format(host, state, " (removed by hand: setup.sh leaves it out)"
                                        if marker.is_file() else ""))
        except mcp_registration.Refused as exc:
            print("{}: REFUSED: {}".format(host, exc))
            code = 1
    if args.command == "status":
        rows = mailbox.Mailbox().sessions()
        live = [r["name"] for r in rows if r["live"]]
        print("sessions joined: {} ({} live{})".format(len(rows), len(live), ": " + ", ".join(live) if live else ""))
    return code


if __name__ == "__main__":
    sys.exit(main())
