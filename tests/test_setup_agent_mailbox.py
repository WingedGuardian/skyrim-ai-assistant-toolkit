"""setup.sh and the agent mailbox: registered for the agents the run configures, left out once removed by hand, and a
refusal is a warning rather than a failed setup."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import REPO, make_game, run_setup

WIN = sys.platform == "win32"
MARK = b"# agent-mailbox: added by modding-agent-harness mcp_registration"


def _out(r):
    return r.stdout + r.stderr


def test_setup_registers_the_mailbox_for_claude_code_with_this_install_s_core(tmp_path):
    game = make_game(tmp_path)
    r = run_setup(game, args=("--agent", "claude"))
    assert r.returncode == 0, _out(r)[-3000:]
    assert "Agent mailbox: sessions of different agents on this PC can message each other" in _out(r)
    entry = json.loads((game / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["agent-mailbox"]
    assert entry["command"] and entry["args"][2:5] == ["serve", "--label", "skyrim"]
    assert entry["args"][1].replace("\\", "/").lower().endswith("/game/tools/modding_harness/mailbox.py")
    local = json.loads((game / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert "agent-mailbox" in local["enabledMcpjsonServers"] and "mcp__agent-mailbox" in local["permissions"]["allow"]
    assert (game / ".codex" / "config.toml").read_bytes() == (REPO / ".codex" / "config.toml").read_bytes()


def test_codex_gets_the_block_only_where_its_hooks_are_configured(tmp_path):
    game = make_game(tmp_path)
    r = run_setup(game, args=("--agent", "all"))
    assert r.returncode in (0, 1), _out(r)[-3000:]
    assert (MARK in (game / ".codex" / "config.toml").read_bytes()) == WIN      # Codex support is Windows-only


def test_codex_gets_no_block_when_its_hooks_are_not_configured(tmp_path):
    game = make_game(tmp_path)
    (game / ".codex" / "hooks.json").unlink()                       # setup: "MISSING: .codex/hooks.json"
    r = run_setup(game, args=("--agent", "all"))
    assert "MISSING: .codex/hooks.json" in _out(r), _out(r)[-3000:]
    assert MARK not in (game / ".codex" / "config.toml").read_bytes()


@pytest.mark.skipif(not WIN, reason="Codex is configured only on Windows, so elsewhere there is no block anyway")
def test_codex_gets_no_block_when_one_of_its_hook_scripts_is_missing(tmp_path):
    """Its tools are auto-approved, so only where the toolkit's Codex hooks are whole (HOOKS_MISSING_CODEX = 0)."""
    game = make_game(tmp_path)
    (game / ".codex" / "hooks" / "skyguard-entry.sh").unlink()
    r = run_setup(game, args=("--agent", "all"))
    assert "MISSING: .codex/hooks/skyguard-entry.sh" in _out(r), _out(r)[-3000:]
    assert "Configured: .codex/hooks.json" in _out(r)                         # Codex itself was configured
    assert MARK not in (game / ".codex" / "config.toml").read_bytes()


def test_opencode_gets_the_server_its_plugin_looks_for(tmp_path):
    game = make_game(tmp_path)
    r = run_setup(game, args=("--agent", "opencode"))
    assert "message each other" in _out(r), _out(r)[-3000:]
    entry = json.loads((game / ".opencode" / "opencode.json").read_text(encoding="utf-8"))["mcp"]["agent-mailbox"]
    assert entry["type"] == "local" and entry["enabled"] is True and entry["command"][3:6] == ["serve", "--label", "skyrim"]
    assert "createMailbox" in (game / ".opencode" / "plugins" / "agent-mailbox.js").read_text(encoding="utf-8")


def test_antigravity_gets_the_server_once_its_own_hook_is_registered(tmp_path):
    game = make_game(tmp_path)
    r = run_setup(game, args=("--agent", "antigravity"))
    assert r.returncode == 0, _out(r)[-3000:]
    entry = json.loads((game / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]["agent-mailbox"]
    assert entry["args"][2:5] == ["serve", "--label", "skyrim"]
    assert (game / ".agents" / "hooks.json").is_file()
    assert not (game / ".mcp.json").exists() or "agent-mailbox" not in (game / ".mcp.json").read_text(encoding="utf-8")


def test_a_mailbox_removed_by_hand_stays_out_on_the_next_setup(tmp_path):
    game = make_game(tmp_path)
    assert run_setup(game, args=("--agent", "claude")).returncode == 0
    subprocess.run([sys.executable, "-B", str(game / "tools" / "agent-mailbox.py"), "remove", "--hosts", "claude"],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    assert "agent-mailbox" not in json.loads((game / ".mcp.json").read_text(encoding="utf-8")
                                             if (game / ".mcp.json").exists() else "{}").get("mcpServers", {})
    r = run_setup(game, args=("--agent", "claude"))
    assert r.returncode == 0, _out(r)[-3000:]
    assert "left out, as `python tools/agent-mailbox.py remove` asked" in _out(r)
    assert not (game / ".mcp.json").exists()


def test_a_foreign_mailbox_entry_is_a_warning_not_a_failed_setup(tmp_path):
    game = make_game(tmp_path)
    (game / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-mailbox": {"command": "theirs"}}}),
                                    encoding="utf-8")
    r = run_setup(game, args=("--agent", "claude"))
    assert r.returncode == 0, _out(r)[-3000:]
    assert "claude: REFUSED" in _out(r)
    assert "WARNING: the agent mailbox is not set up for every agent (exit 1, above)" in _out(r)
    assert json.loads((game / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["agent-mailbox"] == \
        {"command": "theirs"}
