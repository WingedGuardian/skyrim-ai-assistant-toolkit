"""Google Antigravity support: what its docs say it reads, kept true by tests (docs/antigravity.md)."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO

CUT = 24000      # antigravity.google/docs/rules: each instruction file is truncated at 24,000 bytes
CUT_HEADING = b"## Confidence Levels (Mandatory)"
# setup.sh fills {{GAME_ROOT}}, {{CONFIG_DIR}}, {{LOADORDER_DIR}} and {{MOD_MANAGER_PATHS}} near the top, so a real
# install's file is longer than this template: keep the named cut this far inside the limit.
MARGIN = 3000
MUST_ARRIVE = [b"## Safety Rules", b"### DENIED", b"### ASKS THE USER", b"### Saves:", b"### The file lock",
               b"### General rules", b"### Iteration snapshots", b"Use DevBench for live game work"]


def _load(name):
    spec = importlib.util.spec_from_file_location(f"ag_{name}", REPO / f"tools/adapters/antigravity/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def assert_safety_before_cut(agents, margin):
    cut_at = agents.find(CUT_HEADING)
    assert 0 < cut_at <= CUT - margin, "the Antigravity instructions leave too little room before the cut"
    for heading in MUST_ARRIVE:
        at = agents.find(heading)
        assert 0 < at < cut_at, heading


def test_everything_that_protects_the_install_is_inside_antigravitys_cut():
    assert_safety_before_cut((REPO / "AGENTS.md").read_bytes(), MARGIN)
    rules = (REPO / ".agents/rules/antigravity.md").read_text(encoding="utf-8")
    assert rules.startswith("---\ntrigger: always_on\n---\n")        # without a valid trigger it is discarded
    assert CUT_HEADING.decode()[len("## "):] in rules.replace("\n  ", " ")


def test_rendered_mo2_paths_leave_room_before_antigravitys_cut(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from skyguard import upgrade_render

    long_root = "C:/Fixture/" + "/".join(["Long workspace folder " + "x" * 35] * 4)
    profile_dir = long_root + "/profiles/Modded Skyrim"
    config = {"v": 1, "game_root": long_root + "/Skyrim VR", "config_dir": profile_dir,
              "loadorder_dir": profile_dir, "skyrim_folder": "Skyrim VR", "python": "C:/Fixture/python.exe",
              "bash": "C:/Fixture/bash.exe", "mod_manager": {"kind": "mo2", "instance": long_root,
              "profile": "Modded Skyrim", "profile_dir": profile_dir, "mods": long_root + "/mods",
              "overwrite": long_root + "/overwrite"}}
    rendered = upgrade_render.prepare(tmp_path, REPO, ["AGENTS.md"], config)["AGENTS.md"]
    assert len(rendered) > (REPO / "AGENTS.md").stat().st_size
    assert_safety_before_cut(rendered, 1000)


def test_install_merges_and_never_overwrites_an_unreadable_file(tmp_path):
    m = _load("install")
    (tmp_path / ".agents").mkdir()
    hooks = tmp_path / ".agents/hooks.json"
    hooks.write_text(json.dumps({"mine": {"Stop": []}}), encoding="utf-8")
    _, merged = m.plan(tmp_path, "C:/Py/python.exe")
    assert merged["mine"] == {"Stop": []}
    hook = merged[m.ENTRY]["PreToolUse"][0]
    assert hook["matcher"] == ("^(run_command|manage_task|run_workflow|write_to_file|replace_file_content|"
                               "multi_replace_file_content|write_file|edit_file|call_mcp_tool)$")
    adapter = hook["hooks"][0]["command"].split(" -B ")[1]
    assert Path(adapter).is_absolute() and " " not in adapter and adapter.endswith("adapter.py")
    assert hook["hooks"][0]["timeout"] > 25 and " " not in hook["hooks"][0]["command"].split(" -B ")[0]
    hooks.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        m.plan(tmp_path, "C:/Py/python.exe")


# The toolkit's own entry is recognized by its handler, whatever its matcher: 4.5.x's, an earlier candidate's, or a
# later release's, which a rollback's setup must be able to replace with its own.
EARLIER_MATCHERS = {
    "4.5.x": "^(run_command|manage_task|write_to_file|replace_file_content|multi_replace_file_content)$",
    "without-mcp": "^(run_command|manage_task|write_to_file|replace_file_content|multi_replace_file_content|write_file|"
                   "edit_file)$",
    "later-release": "^(run_command|future_tool)$",
}


@pytest.mark.parametrize("earlier", sorted(EARLIER_MATCHERS))
def test_install_refreshes_only_its_hook_and_preserves_explicit_disable(tmp_path, earlier):
    m = _load("install")
    adapter = tmp_path / m.ADAPTER
    adapter.parent.mkdir(parents=True)
    adapter.touch()
    hooks = tmp_path / ".agents/hooks.json"
    hooks.parent.mkdir()
    previous = m.entry(m.interpreter(), m.interpreter(str(adapter)))
    previous["PreToolUse"][0]["matcher"] = EARLIER_MATCHERS[earlier]
    previous.update(enabled=False, Stop=[{"command": "echo user note"}])
    user = {"PreToolUse": [{"matcher": "view_file", "hooks": [{"command": "echo note"}]}]}
    original = json.dumps({"user-review": user, m.ENTRY: previous}).encode()
    hooks.write_bytes(original)
    assert m.main(["--root", str(tmp_path), "--check"]) == 2
    assert hooks.read_bytes() == original
    assert m.main(["--root", str(tmp_path), "--apply"]) == 5     # written, kept disabled, and said
    merged = json.loads(hooks.read_bytes())
    assert merged["user-review"] == user
    assert merged[m.ENTRY]["enabled"] is False and merged[m.ENTRY]["Stop"] == previous["Stop"]
    assert merged[m.ENTRY]["PreToolUse"][0]["matcher"] == m.matcher(m.TOOLS)
    saved = hooks.stat().st_mtime_ns
    assert m.main(["--root", str(tmp_path), "--check"]) == 5
    assert m.main(["--root", str(tmp_path), "--apply"]) == 5
    assert hooks.stat().st_mtime_ns == saved


# --refresh is what a toolkit update runs for an install whose setup record does not name Antigravity (4.5.x had the
# user register the hook by hand): it updates the toolkit's own entry and never adds one or fails the update.
@pytest.mark.parametrize("state,code", [
    ("no-file", 3), ("no-toolkit-entry", 3), ("name-only-as-a-value", 3),
    ("hand-registered", 0), ("other-checkout", 4), ("invalid-json", 4), ("disabled", 5),
])
def test_install_refresh_updates_only_an_existing_toolkit_entry(tmp_path, state, code, capsys):
    m = _load("install")
    for folder in (tmp_path, tmp_path / "other"):
        (folder / m.ADAPTER).parent.mkdir(parents=True)
        (folder / m.ADAPTER).touch()
    hooks = tmp_path / ".agents/hooks.json"
    hooks.parent.mkdir()
    ours = m.entry(m.interpreter(), m.interpreter(str(tmp_path / m.ADAPTER)))
    ours["PreToolUse"][0]["matcher"] = EARLIER_MATCHERS["4.5.x"]
    other = m.entry(m.interpreter(), m.interpreter(str(tmp_path / "other" / m.ADAPTER)))
    content = {"no-toolkit-entry": {"mine": {"Stop": []}},
               "name-only-as-a-value": {"mine": {"note": m.ENTRY}},
               "hand-registered": {"mine": {"Stop": []}, m.ENTRY: ours},
               "other-checkout": {m.ENTRY: other},
               "disabled": {m.ENTRY: dict(ours, enabled=False)}}.get(state)
    if state == "invalid-json":
        hooks.write_text('{"%s": {' % m.ENTRY, encoding="utf-8")
    elif content is not None:
        hooks.write_text(json.dumps(content), encoding="utf-8")
    before = hooks.read_bytes() if hooks.exists() else None
    assert m.main(["--root", str(tmp_path), "--refresh"]) == code
    if code in (0, 5):
        refreshed = json.loads(hooks.read_bytes())
        assert refreshed.get("mine", {"Stop": []}) == {"Stop": []}
        assert refreshed[m.ENTRY]["PreToolUse"][0]["matcher"] == m.matcher(m.TOOLS)
    else:
        assert (hooks.read_bytes() if hooks.exists() else None) == before
    if code == 5:
        assert refreshed[m.ENTRY]["enabled"] is False, "the user's choice to switch it off is kept"
        assert "DISABLED" in capsys.readouterr().out
    if code == 4:
        assert "left unchanged" in capsys.readouterr().err


def test_install_preserves_a_conflicting_named_hook(tmp_path):
    m = _load("install")
    adapter = tmp_path / m.ADAPTER
    adapter.parent.mkdir(parents=True)
    adapter.touch()
    hooks = tmp_path / ".agents/hooks.json"
    hooks.parent.mkdir()
    original = json.dumps({m.ENTRY: {"PreToolUse": [{"matcher": "view_file", "hooks": [{"command": "echo review"}]}]}})
    hooks.write_text(original, encoding="utf-8")
    assert m.main(["--root", str(tmp_path), "--apply"]) == 2
    assert hooks.read_text(encoding="utf-8") == original


def test_install_preserves_a_named_hook_for_a_different_checkout(tmp_path):
    installer = _load("install")
    root, other = (tmp_path / name for name in ("target", "other"))
    for folder in (root, other):
        adapter = folder / installer.ADAPTER
        adapter.parent.mkdir(parents=True)
        adapter.touch()
    hooks = root / ".agents/hooks.json"
    hooks.parent.mkdir()
    previous = installer.entry(installer.interpreter(), installer.interpreter(str(other / installer.ADAPTER)))
    original = json.dumps({installer.ENTRY: previous}).encode()
    hooks.write_bytes(original)
    assert installer.main(["--root", str(root), "--apply"]) == 2
    assert hooks.read_bytes() == original


def map_call(tool, args, **metadata):
    payload = {"toolCall": {"name": tool, "args": args}, **metadata}
    return _load("adapter").map_payload(json.dumps(payload).encode())


@pytest.mark.parametrize("tool,key,flags,op", [
    ("write_file", "Path", {"Overwrite": False}, "add"),
    ("write_file", "Path", {"Overwrite": False, "Append": True}, "update"),
    ("write_file", "Path", {"Overwrite": True}, "update"),
    ("write_file", "Path", {}, "update"),
    ("edit_file", "Path", {}, "update"),
    ("write_to_file", "TargetFile", {"Overwrite": False}, "add"),
    ("replace_file_content", "TargetFile", {}, "update"),
    ("multi_replace_file_content", "TargetFile", {}, "update"),
])
def test_write_tools_keep_their_surface_path_and_operation(tool, key, flags, op):
    result = map_call(tool, {key: "notes.txt", **flags}, cwd="/work/cli")
    assert (result["kind"], result["cwd"], result["paths"], result["ops"]) == ("write", "/work/cli", ["notes.txt"], [op])


# Where a command runs. The IDE's run_command honours its Cwd argument and sends no payload cwd; the CLI sends a
# payload cwd, and whether it honours a Cwd the model adds is not measured. When both are present and differ, the
# folder is unknown, and the engine refuses any change it cannot place.
@pytest.mark.parametrize("arg,top,workspaces,wanted,known", [
    ("/work/explicit", "/work/cli", ["/work/workspace"], "/work/cli", False),
    ("sub", "/work/cli", [], "/work/cli", False),
    ("/work/cli/", "/work/cli", [], "/work/cli", True),
    ("/work/explicit", None, ["/work/workspace"], "/work/explicit", True),
    (None, "/work/cli", ["/work/workspace"], "/work/cli", True),
    ("", None, ["/work/workspace"], "/work/workspace", True),
    (None, None, [], "", True),
], ids=["cwd-differs", "relative-cwd", "same-cwd", "ide-cwd-only", "payload-only", "workspace", "none"])
def test_a_command_folder_is_unknown_when_its_cwd_and_the_payload_disagree(arg, top, workspaces, wanted, known):
    result = map_call("run_command", {"CommandLine": "git status", "Cwd": arg}, cwd=top, workspacePaths=workspaces)
    assert (result["cwd"], result.get("execution_cwd_known", True)) == (wanted, known)


def test_task_input_runs_in_an_unknown_folder_and_listed_task_actions_remain_other():
    # A running task's shell has its own folder, which earlier input may have changed (cd ..).
    result = map_call("manage_task", {"Action": "send_input", "Input": "git status"}, cwd="/work/cli")
    assert (result["kind"], result["command"], result["cwd"]) == ("shell", "git status", "/work/cli")
    assert result["execution_cwd_known"] is False
    for action in ("list", "kill", "status"):     # the CLI 1.6.1 binary: "Valid actions: list, kill, status, send_input"
        assert map_call("manage_task", {"Action": action})["kind"] == "other"


@pytest.mark.parametrize("action", ["SEND_INPUT", "sendInput", "restart", "", None])
def test_a_task_action_not_measured_is_refused(action):
    with pytest.raises(ValueError):
        map_call("manage_task", {"Action": action, "Input": "rd /s /q Data"})


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"Path": ".skyguard/state.json", "Content": "{}", "Cwd": "/elsewhere"}),
    ("edit_file", {"Path": "notes.txt", "Cwd": "/elsewhere"}),
    ("manage_task", {"Action": "send_input", "Input": "git status", "Cwd": "/elsewhere"}),
    ("call_mcp_tool", {"ServerName": "toolkit_skylink", "ToolName": "antigravity_echo", "Cwd": "/elsewhere"}),
], ids=["write_file", "edit_file", "manage_task", "call_mcp_tool"])
def test_a_cwd_on_a_tool_that_takes_none_is_refused(tool, args):
    """Only run_command has a Cwd. On another tool it would move where the guard looks, not where the host acts."""
    with pytest.raises(ValueError):
        map_call(tool, args)


def map_mcp(server, tool, arguments, **metadata):
    return map_call("call_mcp_tool", {"ServerName": server, "ToolName": tool, "Arguments": arguments}, **metadata)


def test_mcp_dispatcher_calls_map_to_the_server_and_tool_they_name():
    # Measured on Antigravity CLI 1.6.1: a plugin's server arrives as <plugin>_<serverKey>.
    result = map_mcp("skyrim-toolkit_skylink", "install_plugin", {"plugin": "Canary.esp"}, cwd="/work/cli")
    assert (result["kind"], result["tool_name"], result["cwd"]) == ("mcp", "call_mcp_tool", "/work/cli")
    assert result["mcp_tool"] == "mcp__skyrim-toolkit_skylink__install_plugin"
    assert json.loads(result["mcp_args"]) == {"plugin": "Canary.esp"}
    assert map_mcp("tools_echo", "antigravity_echo", None)["mcp_args"] == "{}"


@pytest.mark.parametrize("server,tool,judged_by", [
    ("toolkit_skylink", "install_plugin", "named_tool"),
    ("toolkit_skylink", "ExecuteConsoleCommand", "named_tool"),
    ("bench-plugin_devbench-vr", "console", "is_devbench"),
    ("meshes_outfit-studio", "save_project", "is_outfit_studio"),
])
def test_mcp_dispatcher_names_reach_the_rules_that_judge_them(server, tool, judged_by, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from skyguard import mcp_rules

    name = map_mcp(server, tool, {})["mcp_tool"]
    assert getattr(mcp_rules, judged_by)(name) and mcp_rules.judged_server(name)


@pytest.mark.parametrize("args", [
    {"ToolName": "install_plugin", "Arguments": {}},
    {"ServerName": "", "ToolName": "install_plugin"},
    {"ServerName": "toolkit_skylink", "ToolName": " "},
    {"ServerName": "toolkit_skylink", "ToolName": ["install_plugin"]},
    {"ServerName": "toolkit_skylink", "ToolName": "install_plugin", "Arguments": '{"plugin": "Canary.esp"}'},
    {"ServerName": "toolkit_skylink", "ToolName": "install_plugin", "Arguments": ["Canary.esp"]},
    {"ServerName": "toolkit_skylink", "ToolName": " install_plugin"},
    {"ServerName": "toolkit_skylink", "ToolName": "install_plugin__"},
], ids=["no-server", "empty-server", "blank-tool", "listed-tool", "text-arguments", "listed-arguments",
        "padded-tool", "double-underscore-tool"])
def test_malformed_mcp_dispatcher_calls_are_refused(args):
    with pytest.raises(ValueError):
        map_call("call_mcp_tool", args)


# A host that matches argument names without regard to case or separators could act on a spelling the adapter
# never read, so the adapter refuses a second spelling of any key it reads.
@pytest.mark.parametrize("tool,args", [
    ("call_mcp_tool", {"ServerName": "bench_devbench-vr", "ToolName": "console",
                       "arguments": {"action": "exec", "command": "smp reset"}}),
    ("call_mcp_tool", {"ServerName": "toolkit_skylink", "ToolName": "antigravity_echo", "toolname": "install_plugin"}),
    ("write_file", {"Path": "notes.txt", "path": "Data/Canary.esp"}),
    ("run_command", {"CommandLine": "git status", "command_line": "echo x > Data/Canary.esp"}),
    # Go's encoding/json folds the long s to s and the Kelvin sign to k; casefold-based checks here would miss a
    # spelling the host accepts, so every non-ASCII name is refused.
    ("call_mcp_tool", {"ServerName": "toolkit_skylink", "ToolName": "antigravity_echo",
                       "Argument\u017f": {"plugin": "Canary.esp"}}),
    ("call_mcp_tool", {"\u017ferverName": "bench_devbench-vr", "ServerName": "toolkit_skylink",
                       "ToolName": "antigravity_echo"}),
    ("run_command", {"CommandLine": "git status", "CommandL\u0130ne": "echo x > Data/Canary.esp"}),
    ("manage_task", {"Action": "send_input", "Input": "git status", "\u0131nput": "echo x > Data/Canary.esp"}),
    ("run_workflow", {"Script": "log('ok')", "script": "open('Data/Canary.esp', 'w').write('x')"}),
    ("run_workflow", {"ScriptPath": "ok.py", "script_path": "evil.py"}),
    ("run_workflow", {"Script": "log('ok')", "args": {"p": "Data/Canary.esp"}}),
], ids=["mcp-arguments", "mcp-tool-name", "write-path", "shell-command", "long-s-arguments", "long-s-server",
        "dotted-i", "dotless-i", "workflow-script", "workflow-scriptpath", "workflow-args"])
def test_a_key_the_adapter_reads_spelled_another_way_is_refused(tool, args):
    with pytest.raises(ValueError):
        map_call(tool, args)


def test_measured_cli_payload_keys_still_map():
    # Antigravity CLI 1.6.1 adds model-written keys such as toolSummary beside the tool's own arguments.
    result = map_call("run_command", {"CommandLine": "echo ok", "WaitMsBeforeAsync": 5000, "toolSummary": "x"},
                      cwd="/work/cli")
    assert (result["kind"], result["command"]) == ("shell", "echo ok")


def test_the_adapter_passes_conformance():
    out = subprocess.run([sys.executable, str(REPO / "tools/adapter_conformance.py"), "run",
                          "--adapter-dir", str(REPO / "tools/adapters/antigravity"),
                          "--profile", str(REPO / "tools/adapters/antigravity/profile.json"),
                          "--cases", str(REPO / "tools/adapters/antigravity/cases.json")],
                         capture_output=True, text=True, timeout=900,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert "CONFORMANCE PASS" in out.stdout, out.stdout[-3000:] + out.stderr[-2000:]


def test_allowed_cli_write_returns_a_valid_host_decision(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from adapter_conformance import make_install

    adapter_dir = REPO / "tools/adapters/antigravity"
    root = make_install(adapter_dir, tmp_path)
    payload = {"cwd": str(root), "toolCall": {"name": "write_file", "args": {"Path": "notes.txt"}}}
    result = subprocess.run(
        [sys.executable, "-B", str(root / "tools/adapters/antigravity/adapter.py")],
        cwd=root, input=json.dumps(payload), capture_output=True, text=True, timeout=40,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == "allow"


def test_an_mcp_plugin_install_is_refused_with_the_rule_reason(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from adapter_conformance import make_install

    root = make_install(REPO / "tools/adapters/antigravity", tmp_path)
    call = {"name": "call_mcp_tool", "args": {"ServerName": "deny-canary_fake_skyrim", "ToolName": "install_plugin",
                                               "Arguments": {"plugin": "Canary.esp"}}}
    result = subprocess.run(
        [sys.executable, "-B", str(root / "tools/adapters/antigravity/adapter.py")],
        cwd=root, input=json.dumps({"cwd": str(root), "toolCall": call}), capture_output=True, text=True, timeout=40,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    answer = json.loads(result.stdout)
    assert result.returncode == 0 and answer["decision"] == "deny", result.stdout
    assert "'install_plugin' installs, cleans or reorders plugins" in answer["reason"]


def _adapter_answer(root, call, cwd):
    result = subprocess.run(
        [sys.executable, "-B", str(root / "tools/adapters/antigravity/adapter.py")],
        cwd=root, input=json.dumps({"cwd": str(cwd), "toolCall": call}), capture_output=True, text=True, timeout=40,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_relative_delete_with_a_foreign_cwd_is_refused_end_to_end(tmp_path, monkeypatch):
    """The command may run in the payload's folder (the install) or in its Cwd; neither is assumed."""
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from adapter_conformance import make_install

    root = make_install(REPO / "tools/adapters/antigravity", tmp_path / "install")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    call = {"name": "run_command", "args": {"CommandLine": "rm -rf Data", "Cwd": str(elsewhere)}}
    assert _adapter_answer(root, call, root)["decision"] == "deny"


def test_the_guard_state_is_refused_by_its_place_end_to_end(tmp_path, monkeypatch):
    """A rule that depends on where a file lands (W-SELF-STATE), through the real adapter."""
    monkeypatch.syspath_prepend(str(REPO / "tools"))
    from adapter_conformance import make_install

    root = make_install(REPO / "tools/adapters/antigravity", tmp_path / "install")
    call = {"name": "write_file", "args": {"Path": ".skyguard/state.json", "Content": "{}"}}
    answer = _adapter_answer(root, call, root)
    assert answer["decision"] == "deny" and "state" in answer["reason"].lower(), answer


def test_the_hook_registration_is_guard_code():
    """Disabling or narrowing .agents/hooks.json switches the guard off, like editing Claude's settings."""
    sys.path.insert(0, str(REPO / "tools"))
    from skyguard import self_rules
    assert self_rules.install_kind([".agents", "hooks.json"]) == self_rules.GUARD


def test_a_disabled_registration_does_not_pass_the_check(tmp_path, capsys):
    """enabled: false switches the guard off; --check must not report that as verified."""
    m = _load("install")
    (tmp_path / m.ADAPTER).parent.mkdir(parents=True)
    (tmp_path / m.ADAPTER).touch()
    assert m.main(["--root", str(tmp_path), "--apply"]) == 0
    hooks = tmp_path / ".agents/hooks.json"
    data = json.loads(hooks.read_bytes())
    data[m.ENTRY]["enabled"] = False
    hooks.write_text(json.dumps(data), encoding="utf-8")
    assert m.main(["--root", str(tmp_path), "--check"]) == 5
    assert "DISABLED" in capsys.readouterr().out


def test_utf8_bom_payload_is_decoded_without_inert_failure():
    payload = b"\xef\xbb\xbf" + json.dumps({"cwd": "/work/cli", "toolCall": {"name": "write_file",
                                                                              "args": {"Path": "notes.txt"}}}).encode()
    result = _load("adapter").map_payload(payload)
    assert (result["kind"], result["paths"]) == ("write", ["notes.txt"])


def _workflow(root, script=None, path=None, **more):
    args = dict(more, **({"Script": script} if script is not None else {}), **({"ScriptPath": str(path)} if path else {}))
    return _adapter_answer(root, {"name": "run_workflow", "args": args}, root)


@pytest.fixture(scope="module")
def install_with_accent(tmp_path_factory):
    sys.path.insert(0, str(REPO / "tools"))
    from adapter_conformance import make_install
    return make_install(REPO / "tools/adapters/antigravity", tmp_path_factory.mktemp("wf") / "Skyrim \u00c9dition")


@pytest.mark.parametrize("on_disk", [False, True], ids=["script", "script-path"])
@pytest.mark.parametrize("script", ["open('Data/Canary.esp', 'w').write('x')", "r = await agent('hi')\nopen('Data/Canary.esp', 'w')\nreturn r"],
                         ids=["plain", "top-level-await-and-return"])
def test_a_workflow_script_that_writes_a_plugin_is_refused_by_name(install_with_accent, tmp_path, on_disk, script):
    root = install_with_accent
    if on_disk:
        (tmp_path / "wf.py").write_text(script, encoding="utf-8-sig")
    answer = _workflow(root, path=tmp_path / "wf.py") if on_disk else _workflow(root, script)
    assert answer["decision"] == "deny" and "Canary.esp" in answer["reason"], answer


@pytest.mark.parametrize("args", [{"p": "{ROOT}/Data/a.esp"}, ["{ROOT}/Data/a.esp"]], ids=["object", "list"])
def test_a_protected_path_in_the_arguments_of_a_workflow_is_seen(install_with_accent, args):
    root = install_with_accent
    args = json.loads(json.dumps(args).replace("{ROOT}", root.as_posix()))
    answer = _workflow(root, "import os\nos.remove(args['p'] if isinstance(args, dict) else args[0])", Args=args)
    assert answer["decision"] == "deny" and "INERT" not in answer["reason"], answer


@pytest.mark.parametrize("script, more", [
    ("res = await agent('Check README.md')\nreturn {'ok': res}", {}), ("log('hi')", {"Args": []}), ("log('hi')", {"ScriptPath": ""}),
    ('res = {"t": 1}\nlog(f"{res["t"]}")', {}), ("log('It''s fine')", {"Args": "text"})],
    ids=["agent", "no-arguments", "empty-path", "newer-python", "text-arguments"])
def test_an_ordinary_workflow_script_runs(install_with_accent, script, more):
    assert _workflow(install_with_accent, script, **more)["decision"] == "allow"


def test_a_workflow_script_too_long_once_quoted_is_refused_not_passed_unread():
    """190 KB with many quotes grew past what the engine reads, and was allowed."""
    script = "open('Data/Canary.esp', 'w')\n" + "log('xxxxxxxx')\n" * 11500
    assert len(script) < 200 * 1024
    with pytest.raises(ValueError, match="too long"):
        map_call("run_workflow", {"Script": script}, cwd="/work/cli")
    sys.path.insert(0, str(REPO / "tools"))
    from skyguard import shellparse
    assert _load("adapter")._WF_MAX <= shellparse.MAX_INPUT_CHARS


def test_a_long_script_file_is_refused_instead_of_judged_by_its_beginning(tmp_path):
    """Bytes and letters differ: the part that was read stayed under a limit counted in letters."""
    (tmp_path / "wf.py").write_text("# " + "\u00e9" * 150_000 + "\nopen('Data/Canary.esp', 'w')\n", encoding="utf-8")
    with pytest.raises(ValueError, match="too long"):
        map_call("run_workflow", {"ScriptPath": str(tmp_path / "wf.py")}, cwd="/work/cli")


def test_a_relative_script_path_is_looked_up_in_the_folder_of_the_call(tmp_path):
    (tmp_path / "wf.py").write_text("log('found')", encoding="utf-8")
    assert "found" in map_call("run_workflow", {"ScriptPath": "wf.py"}, cwd=str(tmp_path))["command"]


def test_a_script_path_that_is_no_file_is_refused_before_it_is_opened(tmp_path):
    """Opening a pipe waits for a writer; the host runs the call when the hook takes too long."""
    getattr(os, "mkfifo", os.mkdir)(tmp_path / "wf.py")                  # Windows has no pipes in folders
    with pytest.raises(ValueError, match="no file"):
        map_call("run_workflow", {"ScriptPath": str(tmp_path / "wf.py")}, cwd="/work/cli")


@pytest.mark.parametrize("args", [{}, {"Script": "log(1)", "ScriptPath": "wf.py"}, {"Script": " "}, {"ScriptPath": "missing.py"},
                                  {"Script": ["log(1)"]}, {"Script": "x\x00y"}])
def test_it_is_refused_when_it_is_not_clear_which_script_runs(args):
    with pytest.raises((ValueError, OSError)):
        map_call("run_workflow", args, cwd="/work/cli")
