#!/usr/bin/env python3
"""Register the toolkit guard as a Google Antigravity PreToolUse hook: writes `.agents/hooks.json`.

    python tools/adapters/antigravity/install.py            # dry run: prints what it would write
    python tools/adapters/antigravity/install.py --apply    # writes it
    python tools/adapters/antigravity/install.py --check    # verifies the existing registration
    python tools/adapters/antigravity/install.py --refresh  # updates the toolkit's existing entry, if there is one

The host launches commands with cmd /c on Windows or sh -c on Unix. This interpreter and the adapter use absolute
paths. Windows paths with spaces need an 8.3 name. The hook starts beside hooks.json and the tool's working
directory comes from its payload. Setup writes the toolkit's named registration and preserves other hooks.
MEASURED on CLI 1.6.1 (docs/antigravity.md): the hook fires and its refusals hold. A hook that fails lets the call run.
"""
import argparse
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

ENTRY = "skyrim-toolkit-guard"
TOOLS = ("run_command", "manage_task", "run_workflow", "write_to_file", "replace_file_content",
         "multi_replace_file_content", "write_file", "edit_file", "call_mcp_tool")
ADAPTER = "tools/adapters/antigravity/adapter.py"
TIMEOUT_S = 40          # must exceed the adapter's own 25 s deadline, or a hung engine lets the call run


def interpreter(path=sys.executable):
    """An absolute path, using a short name when cmd.exe needs one."""
    path = os.path.abspath(path)
    if os.name == "nt" and " " in path:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf)) and " " not in buf.value:
            path = buf.value
    if os.name == "nt" and any(ch.isspace() for ch in path):
        raise ValueError("this path has a space and no short name: " + path)
    return path.replace("\\", "/") if os.name == "nt" else path


def matcher(tools):
    return "^(" + "|".join(tools) + ")$"


def shell_word(path):
    if os.name != "nt":
        return shlex.quote(path)
    if any(ch.isspace() or ch in '&|<>^()%!"' for ch in path):
        raise ValueError("this path is unsafe in a cmd.exe hook command: " + path)
    return path


def entry(python, adapter):
    return {"PreToolUse": [{"matcher": matcher(TOOLS),
                            "hooks": [{"type": "command", "command": shell_word(python) + " -B " + shell_word(adapter),
                                       "timeout": TIMEOUT_S}]}]}


def hook_file(root):
    target = Path(root).resolve() / ".agents" / "hooks.json"
    if target.is_symlink() or target.parent.resolve() != target.parent:
        raise ValueError("hook configuration must stay within the toolkit root")
    return target


def read_hooks(target):
    try:
        current = json.loads(target.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(current, dict):
        raise ValueError("expected a JSON object in " + str(target))
    return current


def registration(current, wanted):
    if ENTRY not in current:
        return wanted
    existing = current[ENTRY]
    groups = existing.get("PreToolUse") if isinstance(existing, dict) else None
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
        raise ValueError(f"{ENTRY} contains an unrecognized PreToolUse registration")
    group = groups[0]
    handlers = group.get("hooks")
    # The toolkit's own entry is recognized by its one handler, whatever its matcher: an earlier or a later release
    # wrote that matcher, and an update and its rollback must each be able to write their own back. Keep the entry's
    # shape in every release: one PreToolUse group with one `<python> -B <adapter>` handler and no other toolkit keys.
    # An older installer recognizes the entry by that shape alone, and it keeps keys it does not write. Updates made by 4.8
    # or later put the file back before that installer runs; the ones made by an older updater still need the shape.
    if (not isinstance(group.get("matcher"), str) or not isinstance(handlers, list)
            or len(handlers) != 1 or not isinstance(handlers[0], dict)):
        raise ValueError(f"{ENTRY} contains a custom PreToolUse handler; review it before setup")
    handler = handlers[0]
    command = handler.get("command", "")
    program, separator, script = command.rpartition(" -B ") if isinstance(command, str) else ("", "", "")
    expected = wanted["PreToolUse"][0]["hooks"][0]["command"].rpartition(" -B ")[2]
    if handler.get("type") != "command" or not (program and separator):
        raise ValueError(f"{ENTRY} contains a custom PreToolUse handler; review it before setup")
    if os.name == "nt":
        shell_word(program)
        shell_word(script)
        # Resolve short Windows paths when the existing registration uses another spelling.
        same_script = script == expected or (
            Path(script).is_absolute() and Path(script).resolve() == Path(expected).resolve())
    else:
        program_args = shlex.split(program)
        if len(program_args) != 1 or program != shell_word(program_args[0]):
            raise ValueError(f"{ENTRY} contains a custom PreToolUse handler; review it before setup")
        same_script = script == expected
    if not same_script:
        raise ValueError(f"{ENTRY} points to a different hook; review it before setup")
    if "enabled" in existing and type(existing["enabled"]) is not bool:
        raise ValueError(f"{ENTRY} enabled must be a boolean")
    return {**existing, **wanted}


def desired_hooks(current, root, python, adapter=None):
    # The hook starts beside hooks.json, so use the adapter's absolute path from the toolkit root.
    wanted = entry(python, adapter or interpreter(str(Path(root) / ADAPTER)))
    return {**current, ENTRY: registration(current, wanted)}


def plan(root, python, adapter=None):
    target = hook_file(root)
    return target, desired_hooks(read_hooks(target), root, python, adapter)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[3]))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    # What a toolkit update runs when the setup record does not name Antigravity (4.5.x had the user register the hook
    # by hand): update the toolkit's existing entry, never add one, and never fail the update. 0 = up to date,
    # 3 = no toolkit entry, 4 = left unchanged (the reason is printed).
    mode.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    if a.refresh:
        try:
            if ENTRY not in read_hooks(hook_file(a.root)):
                return 3
            rc = main(["--root=" + a.root, "--apply"])
            if rc in (0, 5):
                return rc
        except Exception as exc:        # never a traceback inside an update: report and leave the file alone
            print("Antigravity hook left unchanged: " + str(exc), file=sys.stderr)
            return 4
        print("Antigravity hook left unchanged. Review .agents/hooks.json, then run bash setup.sh --agent antigravity.",
              file=sys.stderr)
        return 4
    try:
        if not (Path(a.root) / ADAPTER).is_file():
            raise ValueError("no %s under %s" % (ADAPTER, a.root))
        target = hook_file(a.root)
        current = read_hooks(target)
        merged = desired_hooks(current, a.root, interpreter())
        if a.check and current != merged:
            raise ValueError("Antigravity hook registration is missing or outdated. Run bash setup.sh --agent antigravity.")
        if not a.apply and not a.check:
            print("dry run; would write " + str(target) + ":\n" + json.dumps(merged, indent=2))
            return 0
        if current != merged:
            target.parent.mkdir(exist_ok=True)
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                                 dir=target.parent, prefix=".hooks-", suffix=".tmp") as stream:
                    tmp = Path(stream.name)
                    json.dump(merged, stream, indent=2)
                    stream.write("\n")
                if read_hooks(target) != current:
                    raise ValueError("hook configuration changed during setup; try again")
                os.replace(tmp, target)
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
        if merged[ENTRY].get("enabled") is False:
            # Kept as the user set it, but never reported as verified: a disabled entry is a guard that does not run.
            print("Antigravity hook registration is DISABLED (\"enabled\": false in .agents/hooks.json), so the guard "
                  "does not run on Antigravity. Remove that line to switch it back on.")
            return 5
        print("Antigravity hook registration verified (enabled in configuration); live enforcement requires a scratch "
              "canary.")
    except (OSError, ValueError) as exc:
        print("Antigravity hook: " + str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
