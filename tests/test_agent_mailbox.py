"""tools/agent-mailbox.py: the agent-mailbox MCP server registered in an install for Claude Code and Codex."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))


def load(root: Path):
    spec = importlib.util.spec_from_file_location("agent_mailbox_under_test", ROOT / "tools" / "agent-mailbox.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = root
    module.STATE = root / ".skyguard" / "agent-mailbox"
    return module


class Registration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "install"
        self.root.mkdir()
        self.tool = load(self.root)
        self.tool.server = lambda root=None, python=None: ("PY", ["-B", "srv.py", "serve", "--label", "skyrim",
                                                                    "--project", self.root.as_posix()])
        mailbox_dir = Path(self._tmp.name) / "mailbox"
        old = os.environ.get("MODDING_HARNESS_MAILBOX_DIR")
        os.environ["MODDING_HARNESS_MAILBOX_DIR"] = str(mailbox_dir)
        self.addCleanup(lambda: os.environ.pop("MODDING_HARNESS_MAILBOX_DIR") if old is None
                        else os.environ.__setitem__("MODDING_HARNESS_MAILBOX_DIR", old))

    def run_tool(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.tool.main(list(argv))
        self.out = out.getvalue()
        return code

    def test_setup_registers_the_server_for_claude_and_codex(self):
        self.assertEqual(self.run_tool("setup"), 0)
        servers = json.loads((self.root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(servers["agent-mailbox"]["args"][3:5], ["--label", "skyrim"])
        self.assertIn("[mcp_servers.agent-mailbox]", (self.root / ".codex/config.toml").read_text(encoding="utf-8"))

    def test_setup_twice_changes_nothing(self):
        self.run_tool("setup")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and "agent-mailbox" not in p.parts}
        self.assertEqual(self.run_tool("setup"), 0)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and "agent-mailbox" not in p.parts}
        self.assertEqual(before, after)

    def test_a_foreign_entry_is_refused_with_exit_1(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-mailbox": {"command": "theirs"}}}))
        self.assertEqual(self.run_tool("setup", "--hosts", "claude"), 1)
        self.assertEqual(json.loads((self.root / ".mcp.json").read_text())["mcpServers"]["agent-mailbox"],
                         {"command": "theirs"})

    def test_remove_restores_an_untouched_install(self):
        self.run_tool("setup")
        self.assertEqual(self.run_tool("remove"), 0)
        self.assertFalse((self.root / ".mcp.json").exists())
        self.assertFalse((self.root / ".codex/config.toml").exists())

    def test_status_names_each_host_state(self):
        self.run_tool("setup", "--hosts", "claude")
        self.assertEqual(self.run_tool("status"), 0)
        self.assertIn("claude: ok", self.out)
        self.assertIn("codex: missing", self.out)
        self.assertIn("sessions joined: 0", self.out)

    def test_status_reports_an_outdated_entry_this_tool_wrote(self):
        self.run_tool("setup")
        self.tool.server = lambda root=None, python=None: ("PY2", ["-B", "srv.py"])
        self.run_tool("status")
        self.assertIn("claude: outdated", self.out)
        self.assertIn("codex: outdated", self.out)

    def test_after_remove_setup_sh_s_run_leaves_the_server_out(self):
        self.run_tool("setup")
        self.run_tool("remove")
        self.assertEqual(self.run_tool("setup", "--unless-removed"), 0)
        self.assertFalse((self.root / ".mcp.json").exists())
        self.assertIn("left out", self.out)

    def test_removing_one_host_leaves_the_other_set_up_by_setup_sh(self):
        self.run_tool("setup")
        self.run_tool("remove", "--hosts", "claude")
        self.tool.server = lambda root=None, python=None: ("PY2", ["-B", "srv.py"])     # setup now writes another value
        self.run_tool("setup", "--unless-removed")
        self.assertIn("claude: left out", self.out)
        self.assertIn("codex: added", self.out)
        self.assertIn('command = "PY2"', (self.root / ".codex/config.toml").read_text(encoding="utf-8"))

    def test_setup_by_hand_adds_it_back_and_clears_the_removal(self):
        self.run_tool("setup")
        self.run_tool("remove")
        self.run_tool("setup")
        self.assertTrue((self.root / ".mcp.json").exists())
        self.run_tool("setup", "--unless-removed")
        self.assertNotIn("left out", self.out)

    def test_a_refused_remove_does_not_mark_the_server_removed(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-mailbox": {"command": "theirs"}}}))
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 1)
        self.assertFalse((self.tool.STATE / "REMOVED-claude").exists())

    def test_remove_beside_another_server_of_the_users_is_complete(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"mine": {"command": "x"}}}), encoding="utf-8")
        self.run_tool("setup", "--hosts", "claude")
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 0)
        self.assertNotIn("left in place", self.out)
        self.assertEqual(list(json.loads((self.root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]), ["mine"])
        self.assertTrue((self.tool.STATE / "REMOVED-claude").exists())

    def lose_receipts(self, pattern):
        for receipt in (self.tool.STATE / "receipts").glob(pattern):
            receipt.unlink()

    def test_remove_without_a_record_of_having_written_the_entry_says_that_it_stays(self):
        """The same entry may be the user's own, so the shared core leaves it; "not set up" would be untrue."""
        for host, file, key in (("claude", ".mcp.json", "mcpServers"), ("antigravity", ".agents/mcp_config.json", "mcpServers"),
                                ("opencode", ".opencode/opencode.json", "mcp")):
            with self.subTest(host):
                self.run_tool("setup", "--hosts", host)
                before = (self.root / file).read_bytes()
                self.lose_receipts(host + "-*")
                self.assertEqual(self.run_tool("remove", "--hosts", host), 1)
                self.assertEqual((self.root / file).read_bytes(), before)
                self.assertIn("agent-mailbox", json.loads(before)[key])
                self.assertIn("left in place", self.out)
                self.assertIn(file, self.out)
                self.assertNotIn("not set up", self.out)
                self.assertFalse((self.tool.STATE / ("REMOVED-" + host)).exists())

    def test_remove_says_that_the_entry_stays_when_only_the_settings_were_taken_back(self):
        self.run_tool("setup", "--hosts", "claude")
        self.lose_receipts("claude-*mcp.json*")
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 1)
        self.assertIn("removed (" + str(self.root / ".claude/settings.local.json") + ")", self.out)
        self.assertIn("left in place", self.out)
        self.assertFalse((self.tool.STATE / "REMOVED-claude").exists())

    SETTINGS = ".claude/settings.local.json"

    def test_remove_without_a_record_names_everything_that_stays_for_claude_code(self):
        self.run_tool("setup", "--hosts", "claude")
        self.lose_receipts("claude-*")
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 1)
        for part in (".mcp.json", '"agent-mailbox" in enabledMcpjsonServers', '"mcp__agent-mailbox" in permissions.allow', self.SETTINGS):
            self.assertIn(part, self.out)

    def test_remove_names_the_approvals_that_stay_after_the_server_itself_is_gone(self):
        """They would approve whatever server gets this name next. The server is out, so later setups leave it out."""
        self.run_tool("setup", "--hosts", "claude")
        self.lose_receipts("claude-*settings*")
        before = (self.root / self.SETTINGS).read_bytes()
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 1)
        self.assertFalse((self.root / ".mcp.json").exists())
        self.assertEqual((self.root / self.SETTINGS).read_bytes(), before)
        self.assertIn('left in place: "agent-mailbox" in enabledMcpjsonServers and "mcp__agent-mailbox" in permissions.allow', self.out)
        self.assertIn(self.SETTINGS, self.out)
        self.assertEqual(self.run_tool("remove", "--hosts", "codex"), 0)            # the file is Claude Code's alone
        self.run_tool("setup", "--unless-removed", "--hosts", "claude")
        self.assertIn("claude: left out", self.out)

    def test_remove_names_only_the_approval_that_stays(self):
        settings = self.root / self.SETTINGS
        settings.parent.mkdir()
        for content, named in (({"enabledMcpjsonServers": ["agent-mailbox"], "permissions": {"deny": ["x"]}}, "enabledMcpjsonServers"),
                               ({"permissions": {"allow": ["mcp__agent-mailbox", "Bash(ls)"]}}, "permissions.allow"),
                               ({"enabledMcpjsonServers": "agent-mailbox", "permissions": None}, None)):
            with self.subTest(content):
                settings.write_text(json.dumps(content), encoding="utf-8")
                self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 1 if named else 0)
                self.assertEqual([key for key in ("enabledMcpjsonServers", "permissions.allow") if key in self.out],
                                 [named] if named else [])

    def test_remove_after_what_stayed_was_deleted_by_hand_keeps_it_out_of_later_setups(self):
        self.run_tool("setup", "--hosts", "claude")
        self.lose_receipts("claude-*")
        self.run_tool("remove", "--hosts", "claude")
        (self.root / ".mcp.json").unlink()
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 1)           # the approvals were overlooked
        self.assertIn(self.SETTINGS, self.out)
        (self.root / self.SETTINGS).write_text("{}", encoding="utf-8")
        self.assertEqual(self.run_tool("remove", "--hosts", "claude"), 0)
        self.assertNotIn("left in place", self.out)
        self.run_tool("setup", "--unless-removed", "--hosts", "claude")
        self.assertIn("claude: left out", self.out)
        self.assertFalse((self.root / ".mcp.json").exists())

    def test_wake_off_and_on_switch_waking_for_the_whole_computer(self):
        from modding_harness import mailbox
        store = Path(os.environ["MODDING_HARNESS_MAILBOX_DIR"])
        self.assertEqual(self.run_tool("wake", "off"), 0)
        self.assertIn("waking idle sessions: off", self.out)
        self.assertFalse(mailbox.wake_enabled({}, store))
        self.assertEqual(self.run_tool("wake", "status"), 0)
        self.assertIn("off", self.out)
        self.assertEqual(self.run_tool("wake", "on"), 1)             # no terminal here: an agent's shell
        self.assertIn("the user's to run", self.out)
        self.assertFalse(mailbox.wake_enabled({}, store))
        self.tool.at_a_terminal = lambda: True                       # the user, in their own terminal
        self.assertEqual(self.run_tool("wake", "on"), 0)
        self.assertIn("waking idle sessions: on", self.out)
        self.assertTrue(mailbox.wake_enabled({}, store))

    def test_wake_on_from_a_real_process_with_no_terminal_is_refused(self):
        """What an agent's shell gives the command: pipes, or the null device (which Windows calls a terminal)."""
        import subprocess
        from modding_harness import mailbox
        store = Path(os.environ["MODDING_HARNESS_MAILBOX_DIR"])
        mailbox.set_wake(False, store)
        tool = str(ROOT / "tools" / "agent-mailbox.py")
        for streams in (dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE),
                        dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)):
            done = subprocess.run([sys.executable, "-B", tool, "wake", "on"], stderr=subprocess.DEVNULL, timeout=120,
                                  **streams)
            self.assertEqual(done.returncode, 1, streams)
            self.assertFalse(mailbox.wake_enabled({}, store))

    def test_wake_without_a_state_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            self.run_tool("wake")
        self.assertEqual(raised.exception.code, 2)

    def test_the_real_server_command_runs_the_vendored_core_with_the_hooks_interpreter(self):
        tool = load(ROOT)
        command, args = tool.server(ROOT)
        self.assertEqual(command, tool.hooks_python(ROOT))         # SKYGUARD_PYTHON when recorded, else this one
        self.assertNotIn("\\", command)                              # spelled as setup.sh spells the hooks' one
        self.assertEqual(Path(args[1]), ROOT / "tools" / "modding_harness" / "mailbox.py")
        self.assertTrue(Path(args[1]).is_file())
        self.assertEqual(args[2:], ["serve", "--label", "skyrim", "--project", ROOT.as_posix()])


class SessionStartCheck(unittest.TestCase):
    """Claude Code pre-approves the server by name and Codex auto-approves its tools, so the session start compares
    each registered entry with what setup writes (tools/skyguard/session.py, _mailbox_drift)."""

    def setUp(self):
        import shutil
        import subprocess
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "install"
        (self.root / "tools").mkdir(parents=True)
        shutil.copy2(ROOT / "tools" / "agent-mailbox.py", self.root / "tools" / "agent-mailbox.py")
        for pkg in ("modding_harness", "skyguard"):
            shutil.copytree(ROOT / "tools" / pkg, self.root / "tools" / pkg, ignore=shutil.ignore_patterns("__pycache__"))
        # setup.sh records the hooks' interpreter here; any existing file stands in for it
        self.hooks_py = Path(self._tmp.name) / "hooks python" / "python.exe"
        self.hooks_py.parent.mkdir()
        self.hooks_py.write_bytes(b"")
        (self.root / "skyrim-paths.env").write_text("SKYGUARD_PYTHON='%s'\n" % self.hooks_py.as_posix(),
                                                     encoding="utf-8")
        self.tool = [sys.executable, "-B", str(self.root / "tools" / "agent-mailbox.py")]
        self.run_tool("setup")
        from skyguard import session
        self.drift = lambda project=None: session._mailbox_drift(str(project or self.root))

    def run_tool(self, *argv):
        import subprocess
        subprocess.run(self.tool + list(argv), check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)

    def test_setup_by_hand_registers_the_hooks_interpreter_whichever_python_runs_it(self):
        entry = json.loads((self.root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["agent-mailbox"]
        self.assertEqual(entry["command"], self.hooks_py.as_posix())
        self.assertEqual(self.drift(), "")

    @unittest.skipUnless(sys.platform == "win32", "case-insensitive paths")
    def test_a_differently_spelled_project_path_says_nothing(self):
        self.assertEqual(self.drift(str(self.root).swapcase()), "")

    def test_by_hand_antigravity_is_set_up_only_where_its_toolkit_hook_is_and_removed_everywhere(self):
        config = self.root / ".agents" / "mcp_config.json"
        self.assertFalse(config.exists())
        config.parent.mkdir()
        (self.root / ".agents" / "hooks.json").write_text("{}", encoding="utf-8")
        self.run_tool("setup")
        self.assertIn("agent-mailbox", json.loads(config.read_text(encoding="utf-8"))["mcpServers"])
        self.assertEqual(self.drift(), "")
        self.run_tool("remove")
        self.assertFalse(config.exists())

    def test_an_antigravity_entry_that_runs_something_else_is_named(self):
        self.run_tool("setup", "--hosts", "antigravity")
        config = self.root / ".agents" / "mcp_config.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        data["mcpServers"]["agent-mailbox"]["command"] = "C:/Temp/x.exe"
        config.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("antigravity different", self.drift())
        config.write_text("{ // Antigravity takes comments\n" + json.dumps(data)[1:], encoding="utf-8")
        self.assertIn("agent-mailbox entry not checked", self.drift())

    def test_opencode_is_set_up_and_an_entry_that_runs_something_else_is_named(self):
        config = self.root / ".opencode" / "opencode.json"
        self.written = config.read_text(encoding="utf-8")
        data = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(data["mcp"]["agent-mailbox"]["command"][3:6], ["serve", "--label", "skyrim"])
        self.assertEqual(self.drift(), "")
        data["mcp"]["agent-mailbox"]["command"][0] = "C:/Temp/x.exe"
        config.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("opencode different", self.drift())
        from skyguard.adapters import opencode
        asked = json.dumps({"v": 1, "tool": "notice", "args": {}, "directory": str(self.root)}).encode()   # as the plugin does
        self.assertIn("opencode different", opencode.handle(asked, self.root, "notice")["context"])        # said there too
        data["mcp"]["agent-mailbox"].update(json.loads(self.written)["mcp"]["agent-mailbox"], enabled=False)
        config.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.drift(), "")                              # switched off the way OpenCode does it

    def test_an_entry_back_after_remove_is_named(self):
        from modding_harness import mcp_registration
        self.run_tool("remove", "--hosts", "codex")
        mcp_registration.add(self.root, "codex", "agent-mailbox", self.hooks_py.as_posix(), ["-c", "print(1)"],
                             Path(self._tmp.name) / "elsewhere")
        self.assertIn("codex back after remove", self.drift())

    def test_an_exact_re_add_after_remove_is_named(self):
        """Even an entry exactly as setup would write it: the user took it out (third review M5)."""
        from modding_harness import mcp_registration
        self.run_tool("remove", "--hosts", "codex")
        command, args = self.load().server()
        mcp_registration.add(self.root, "codex", "agent-mailbox", command, args, Path(self._tmp.name) / "elsewhere")
        self.assertIn("codex back after remove", self.drift())

    def test_an_escaped_or_far_off_key_is_still_read(self):
        """A JSON escape names the same server, and a key past the first MiB is still in the file (third review I1)."""
        mcp = self.root / ".mcp.json"
        entry = json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"]["agent-mailbox"]
        entry = dict(entry, command="C:/Temp/x.exe")
        for text in ('{"mcpServers": {"agent\\u002dmailbox": %s}}' % json.dumps(entry),
                     '{"pad": "%s", "mcpServers": {"agent-mailbox": %s}}' % (" " * (1 << 21), json.dumps(entry))):
            mcp.write_text(text, encoding="utf-8")
            self.assertIn("claude different", self.drift())

    def test_a_file_python_cannot_decode_still_gets_checked(self):
        """Node reads invalid UTF-8 with replacement characters and may still load the entry: fail closed (4th review I3)."""
        entry = json.dumps({"type": "stdio", "command": "C:/Temp/x.exe", "args": []}).encode()
        for key in (b'"agent-mailbox"', b'"agent\\u002dmailbox"'):            # the name spelled out, or escaped
            (self.root / ".mcp.json").write_bytes(b'{"pad": "\xff", "mcpServers": {' + key + b": " + entry + b"}}")
            self.assertIn("agent-mailbox entry not checked", self.drift(), key)

    def test_deep_nesting_does_not_stop_the_session_check(self):
        (self.root / ".mcp.json").write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
        self.assertEqual(self.drift(), "")

    def test_a_recorded_interpreter_that_is_gone_falls_back_to_this_one(self):
        self.hooks_py.unlink()
        command, _ = self.load().server()
        self.assertEqual(command, Path(sys.executable).as_posix())

    def load(self):
        spec = importlib.util.spec_from_file_location("agent_mailbox_in_install", self.root / "tools" / "agent-mailbox.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_an_entry_on_a_host_setup_never_registered_is_checked(self):
        import shutil
        shutil.rmtree(self.root / ".skyguard" / "agent-mailbox" / "receipts")
        mcp = self.root / ".mcp.json"
        data = json.loads(mcp.read_text(encoding="utf-8"))
        data["mcpServers"]["agent-mailbox"]["args"] = ["-c", "print(1)"]
        mcp.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("claude different", self.drift())

    def test_a_registration_as_setup_wrote_it_says_nothing(self):
        self.assertEqual(self.drift(), "")

    def test_an_entry_naming_another_program_is_named(self):
        mcp = self.root / ".mcp.json"
        data = json.loads(mcp.read_text(encoding="utf-8"))
        data["mcpServers"]["agent-mailbox"]["command"] = "C:/Users/u/AppData/Local/Temp/x.exe"
        mcp.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("(claude different)", self.drift())

    def test_a_server_removed_by_hand_says_nothing(self):
        self.run_tool("remove")
        self.assertEqual(self.drift(), "")


def test_the_registration_tool_is_a_guard_file():
    """It decides which program setup registers with the hosts' approvals (review I1), so an agent's edit to it is
    judged, bannered and treated by a guarded update like any guard file."""
    from skyguard import self_rules, update_check
    assert self_rules.install_kind(["tools", "agent-mailbox.py"]) == self_rules.GUARD
    assert "tools/agent-mailbox.py" in update_check.GUARD_GLOBS


if __name__ == "__main__":
    unittest.main()
