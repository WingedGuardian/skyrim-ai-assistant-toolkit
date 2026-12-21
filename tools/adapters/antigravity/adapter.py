#!/usr/bin/env python3
"""Adapter template (ADAPTING.md, section 6). tools/adapting/adapter_template.py

Copy to tools/adapters/<name>/adapter.py and edit ONLY the block between SLOTS-BEGIN and SLOTS-END.
Everything else is the fail-closed machinery; tools/adapter_conformance.py checks that it is unchanged.

What it does, per tool call: read the agent's payload from stdin -> map_payload() -> run the toolkit
engine (`run.py neutral pre-tool`) -> check the answer -> render the verdict as THIS agent's hard block.
If anything at all goes wrong it renders the same hard block, because an agent that treats a failed hook
as "allow" would otherwise run the command (that is how Codex behaves: spec E1, E17).
Python >= 3.8, standard library only.
"""
import io
import json
import os
import re
import subprocess
import sys
import time

# SLOTS-BEGIN
import ast

# PreToolUse uses camelCase protojson. A valid deny is the documented refusal, and CLI 1.6.1 honoured it live.
# User/workspace hooks fail open on execution or output failure, with no warning to the model (measured). The
# adapter's explicit error verdict covers only the failures it can report (docs/antigravity.md).
AGENT_NAME = "antigravity"
STATIC_BLOCK = ('{"decision": "deny", "reason": "GUARD INERT: the toolkit adapter failed, so it checked nothing."}', 0, "")
ASK_PREFIX = ("NEEDS YOUR CONFIRMATION -- this adapter uses a refusal for confirmations. Stop, "
              "tell the user what you wanted to run and why; if they agree, they run it themselves. ")
# Every Antigravity tool that writes a file or runs a command (docs "Supported tools"), by its own name.
CLI_WRITE_TOOLS = ("write_file", "edit_file")
WRITE_TOOLS = ("write_to_file", "replace_file_content", "multi_replace_file_content", *CLI_WRITE_TOOLS)
SHELL_TOOLS = ("run_command", "manage_task", "run_workflow")
MCP_TOOL = "call_mcp_tool"
_WF_MAX_BYTES = 200 * 1024  # stays below shellparse.MAX_INPUT_CHARS (256 KiB) and writes.py's 1 MiB AST cap
# The argument names this adapter reads. A host that matches names without regard to case or separators could act on
# another spelling (`path`, `tool_name`) that the adapter never judged, so a second spelling of one is refused. A
# non-ASCII name is refused outright: Go's JSON decoder also folds the long s to s and the Kelvin sign to k.
# manage_task actions, as the CLI 1.6.1 binary lists them ("Valid actions: list, kill, status, send_input"). send_input
# types into a running task; the others start nothing. Any other action is refused rather than allowed unjudged.
TASK_ACTIONS = ("send_input", "list", "kill", "status")
READ_KEYS = ("Path", "TargetFile", "Overwrite", "Append", "Action", "Input", "CommandLine", "Cwd",
             "ServerName", "ToolName", "Arguments", "Script", "ScriptPath", "Args")


def _folded(key):
    return re.sub(r"[-_\s]", "", key).casefold() if isinstance(key, str) else key


def _same_folder(a, b):
    """True or False when both folders are absolute; a relative Cwd counts as different (unknown) from the payload."""
    norm = lambda p: os.path.normcase(os.path.normpath(p.replace("\\", "/")))   # noqa: E731
    if not (os.path.isabs(a) or a.startswith("/")) or not (os.path.isabs(b) or b.startswith("/")):
        return False
    return norm(a) == norm(b)


def _workflow_command(args, cwd):
    has_script = args.get("Script") is not None
    has_path = args.get("ScriptPath") is not None
    if has_script == has_path:
        raise ValueError("run_workflow requires exactly one of Script or ScriptPath")
    if has_script:
        source = args["Script"]
        if not isinstance(source, str) or not source.strip() or "\x00" in source:
            raise ValueError("run_workflow Script must be a non-empty string without NUL bytes")
        if len(source.encode("utf-8")) > _WF_MAX_BYTES:
            raise ValueError("run_workflow Script exceeds 200 KiB guard limit")
    else:
        sp = args["ScriptPath"]
        if not isinstance(sp, str) or not sp.strip() or "\x00" in sp:
            raise ValueError("run_workflow ScriptPath must be a non-empty path string")
        if not os.path.isabs(sp):
            if not cwd:
                raise ValueError("relative run_workflow ScriptPath without cwd")
            sp = os.path.join(cwd, sp)
        if not os.path.isfile(sp):
            raise ValueError("run_workflow ScriptPath is not an existing regular file")
        with open(sp, "rb") as fh:
            raw_bytes = fh.read(_WF_MAX_BYTES + 1)
        if len(raw_bytes) > _WF_MAX_BYTES:
            raise ValueError("run_workflow ScriptPath exceeds 200 KiB guard limit")
        source = raw_bytes.decode("utf-8-sig")
        if not source.strip() or "\x00" in source:
            raise ValueError("run_workflow ScriptPath is empty or contains NUL bytes")
    try:
        ast.parse(source)
        code = source
    except SyntaxError:
        body = "\n".join("    " + ln for ln in source.splitlines()) or "    pass"
        code = "async def _agy_wf():\n" + body
        try:
            ast.parse(code)
        except SyntaxError:
            raise ValueError("run_workflow Python syntax could not be parsed") from None
    wf_args = args.get("Args")
    if wf_args is not None:
        if not isinstance(wf_args, dict):
            raise ValueError("run_workflow Args must be a JSON object")
        if wf_args:
            code = "# wf_args=" + json.dumps(wf_args, ensure_ascii=True) + "\n" + code
    if len(code.encode("utf-8")) > _WF_MAX_BYTES:
        raise ValueError("run_workflow normalized command exceeds 200 KiB guard limit")
    return "python -c '" + code.replace("'", "'\"'\"'") + "'"


def map_payload(raw):
    d = json.loads(raw.decode("utf-8-sig"))
    call = d["toolCall"]
    tool, args = call["name"], call.get("args") or {}
    if any(key not in READ_KEYS and _folded(key) in map(_folded, READ_KEYS) for key in args):
        raise ValueError("a tool argument name appears in another spelling")
    if not all(key.isascii() for key in args):
        raise ValueError("a tool argument name is not ASCII")
    workspaces = d.get("workspacePaths") or []
    top = d.get("cwd") or (workspaces[0] if workspaces and isinstance(workspaces[0], str) else "")
    cwd, known = top, True
    if "Cwd" in args and args["Cwd"] not in (None, ""):
        # Only run_command has a Cwd. On another tool it would move where the guard looks, not where the host acts.
        if tool != "run_command" or not isinstance(args["Cwd"], str):
            raise ValueError("Cwd is only read for run_command")
        if not d.get("cwd"):
            cwd = args["Cwd"]        # the IDE: no payload cwd, and its run_command runs in Cwd
        elif _same_folder(args["Cwd"], d["cwd"]) is False:
            known = False            # the CLI sends both; which one it runs in is not measured, so neither is assumed
    base = {"v": 1, "agent": "antigravity", "event": "pre_tool", "cwd": cwd, "tool_name": tool,
            "session_id": d.get("conversationId") or ""}
    if not known:
        base["execution_cwd_known"] = False
    if tool in WRITE_TOOLS:
        # Creating a new file takes no backup; replacing or editing one does.
        path = args["Path" if tool in CLI_WRITE_TOOLS else "TargetFile"]
        if not isinstance(path, str) or not path.strip():
            raise ValueError("file tool requires a nonempty path")
        new_file = args.get("Overwrite") is False and (
            tool == "write_to_file" or (tool == "write_file" and not args.get("Append")))
        return dict(base, kind="write", paths=[path], ops=["add" if new_file else "update"])
    if tool == "manage_task":
        # send_input types Input into a running task (possibly a shell): judged as a command, in an unknown folder,
        # because earlier input may have moved that shell (cd ..). list, status and kill run nothing new.
        action = args.get("Action")
        if action not in TASK_ACTIONS:
            raise ValueError("manage_task action {!r} is not one the guard knows".format(action))
        if action != "send_input":
            return dict(base, kind="other")
        return dict(base, kind="shell", shell=None, command=args["Input"], execution_cwd_known=False)


        return dict(base, kind="shell", shell=None, command=args["Input"])
    if tool == "run_workflow":
        # Translate inline Script or on-disk ScriptPath into a bash-quoted `python -c` command (normalizing
        # top-level await/return) so Skyguard's Python AST write/delete/launch rules judge it, and fail closed
        # when Script/ScriptPath is ambiguous, unreadable, oversized, or unparseable.
        return dict(base, kind="shell", shell="bash", command=_workflow_command(args, cwd))
    if tool in SHELL_TOOLS:
        # The hook launcher shell is separate from the tool's shell. Let the engine infer the command dialect.
        return dict(base, kind="shell", shell=None, command=args["CommandLine"])
    if tool == MCP_TOOL:
        # Every MCP call arrives through this one dispatcher (measured, CLI 1.6.1); a plugin's server is named
        # <plugin>_<serverKey>. The engine judges by server and tool name, so a call it cannot name is refused.
        server, name, arguments = args.get("ServerName"), args.get("ToolName"), args.get("Arguments")
        if not all(isinstance(part, str) and part.strip() == part != "" for part in (server, name)):
            raise ValueError("call_mcp_tool requires a nonempty ServerName and ToolName without surrounding spaces")
        if "__" in name:
            raise ValueError("call_mcp_tool ToolName must not contain __, which the engine splits names on")
        if arguments is not None and not isinstance(arguments, dict):
            raise ValueError("call_mcp_tool Arguments must be a JSON object")
        return dict(base, kind="mcp", mcp_tool="mcp__{}__{}".format(server, name), mcp_args=json.dumps(arguments or {}))
    # UNMAPPED TOOLS ARE NOT GUARDED: anything that reaches this line is sent as kind other, which the engine
    # allows unjudged. Only a tool that neither writes nor runs anything may end up here.
    return dict(base, kind="other")


def render_block(reason):
    return (json.dumps({"decision": "deny", "reason": reason}), 0, "")


def render_allow(context):
    out = {"decision": "allow"}
    if context:
        out["reason"] = context
    return (json.dumps(out), 0, "")


# The host supports ask and force_ask. Preserve this adapter's explicit refusal for engine asks.
render_ask = None
# SLOTS-END

ENGINE_BUDGET_S = 20      # the engine's own watchdog (SKYGUARD_ENGINE_TIMEOUT)
ADAPTER_TIMEOUT_S = 25    # this adapter's deadline. Your agent's hook timeout MUST be longer than this.
MARKER = "SKYGUARD-OK\n"
_UNSAFE = re.compile(r"[^A-Za-z0-9 ._:/()=,+-]")


def _root():
    d = os.path.dirname(os.path.abspath(__file__))
    for _ in range(6):
        if os.path.isfile(os.path.join(d, "tools", "skyguard", "run.py")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return ""


def _hb_dir(root):
    return os.path.join(root, ".claude", "backups", ".hook-heartbeat", "adapted",
                        re.sub(r"[^A-Za-z0-9._-]", "_", AGENT_NAME))


def _hb(root, stage, inv, detail=""):
    """Best-effort heartbeat; never decides anything."""
    if not root:
        return
    try:
        d = _hb_dir(root)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "pre-tool." + stage), "w") as f:
            f.write("{:.6f} {} {}\n".format(time.time(), inv, detail))
    except Exception:
        pass


def _engine(req_json, root, inv):
    run_py = os.path.join(root, "tools", "skyguard", "run.py")
    env = dict(os.environ)
    env.setdefault("SKYGUARD_ENGINE_TIMEOUT", str(ENGINE_BUDGET_S))
    cp = subprocess.run(
        [sys.executable, run_py, "neutral", "pre-tool", "--root", root, "--root-win", root,
         "--project", root, "--invocation", inv, "--telemetry", _hb_dir(root)],
        input=req_json.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=float(os.environ.get("SKYGUARD_ADAPTER_TIMEOUT_S", ADAPTER_TIMEOUT_S)), env=env)
    if cp.returncode != 0:
        raise RuntimeError("engine exited {}".format(cp.returncode))
    text = cp.stdout.decode("utf-8")
    if not text.startswith(MARKER):
        raise RuntimeError("engine answered without the marker")
    v = json.loads(text[len(MARKER):])
    if (not isinstance(v, dict) or type(v.get("v")) is not int or v.get("v") != 1
            or v.get("decision") not in ("allow", "ask", "deny")
            or not all(isinstance(v.get(key), str) for key in ("reason", "context", "status", "code"))
            or v.get("status") not in ("evaluated", "partial", "failed")):
        raise RuntimeError("engine verdict malformed")
    return v


def _checked(t):
    ok = (isinstance(t, tuple) and len(t) == 3 and isinstance(t[0], str)
          and isinstance(t[1], int) and not isinstance(t[1], bool) and isinstance(t[2], str))
    if not ok:
        raise RuntimeError("a render slot did not return (stdout text, exit code, stderr text)")
    return t


def _render(v):
    decision = v["decision"]
    reason = str(v.get("reason", ""))
    context = str(v.get("context", ""))
    if decision == "deny":
        return _checked(render_block(reason))
    if decision == "ask":
        if render_ask is not None:
            return _checked(render_ask(reason))
        return _checked(render_block(ASK_PREFIX + reason))
    return _checked(render_allow(context))


def _block_for_failure(why):
    reason = ("GUARD INERT: the adapter could not get a verdict from the toolkit engine ({}). NOTHING was "
              "checked: this is a refusal, not a decision. Tell the user.").format(_UNSAFE.sub("", why)[:120])
    try:
        return _checked(render_block(reason))
    except BaseException:
        return STATIC_BLOCK


def _emit(out, code, err):
    """Write UTF-8 BYTES, never text: a piped Windows stdout is cp1252 and raises on a reason it cannot encode,
    and this runs outside main()'s try. Any failure falls back to STATIC_BLOCK on raw file descriptors."""
    try:
        o, e = out.encode("utf-8", "replace"), err.encode("utf-8", "replace")
        sys.stdout.buffer.write(o)
        sys.stdout.buffer.flush()
        if e:
            sys.stderr.buffer.write(e)
            sys.stderr.buffer.flush()
    except BaseException:
        try:
            so, code, se = STATIC_BLOCK
            os.write(1, so.encode("utf-8", "replace"))
            if se:
                os.write(2, se.encode("utf-8", "replace"))
        except BaseException:
            code = 2
    sys.exit(code)


def main():
    real_stdout = sys.stdout
    sys.stdout = io.StringIO()      # a slot's print() must never reach the agent: only _emit writes stdout
    root = _root()
    inv = "1.{}-{}".format(os.getpid(), int(time.time() * 1000) % 100000)
    try:
        _hb(root, "invoked", inv)
        raw = sys.stdin.buffer.read()
        if not root:
            raise RuntimeError("cannot locate the toolkit root")
        if not raw.strip():
            raise RuntimeError("empty payload")
        req = map_payload(raw)
        if not isinstance(req, dict):
            raise RuntimeError("map_payload did not return a dict")
        v = _engine(json.dumps(req), root, inv)
        out, code, err = _render(v)
        _hb(root, "emitted", inv, v["decision"])
    except BaseException as e:
        out, code, err = _block_for_failure(e.__class__.__name__ + " " + str(e))
        _hb(root, "failed", inv, e.__class__.__name__)
    sys.stdout = real_stdout
    _emit(out, code, err)


if __name__ == "__main__":
    main()
