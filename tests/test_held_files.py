"""W-/S-GAME-FILE-HELD (user ruling 2026-12-09): while a running test holds a GAME file (listed with --game-file), its
restore resets that file whatever changed it, so an agent's edit to it is refused until the test has finished.
Narrowly: only the held game files, only until the restore, and never a read or a copy FROM the file."""
import json
import sys

import pytest

from conftest import REPO
sys.path.insert(0, str(REPO / "tools"))
import shared_claims  # noqa: E402
from skyguard import engine, held_files, paths  # noqa: E402
from skyguard.adapters import codex  # noqa: E402
from skyguard.audit import Audit  # noqa: E402
from skyguard.request import Request  # noqa: E402


@pytest.fixture()
def queue(tmp_path, monkeypatch):
    """A machine with no ledger pin and one queue turn whose test listed a game file and a test file."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    ledger = tmp_path / "queue" / "claims.json"
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(ledger))
    game = tmp_path / "Game"
    settings = game / "SKSE" / "Plugins" / "SkyrimNet" / "config" / "Agents.yaml"
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b"model: a\n")
    test_file = game / "mod.ini"
    test_file.write_bytes(b"a=1\n")
    folder = tmp_path / "queue" / "contexts" / "ticket-1"
    shared_claims._declared_module().DeclaredFiles.capture(folder, "delirium-run", "ticket-1", [test_file],
                                                           game_files=[settings])
    slot = "active_live_test_owner"
    ledger.write_text(json.dumps({"updated": None, slot: "delirium-run", "active_shared_config_owner": None,
                                  "claim_details": {shared_claims.key(slot): {"owner": "delirium-run",
                                                                              "context": str(folder)}}}),
                      encoding="utf-8")
    return {"game": game, "settings": settings, "test_file": test_file, "folder": folder}


def test_the_queue_names_held_game_files_only_until_restored(queue):
    held = shared_claims.held_game_files()
    assert list(held.values()) == ["delirium-run"]
    assert held_files._key(str(queue["settings"])) in held
    assert held_files._key(str(queue["test_file"])) not in held       # a TEST file merges others' edits: not held
    (queue["folder"] / "restored.json").write_text("{}", encoding="ascii")
    assert shared_claims.held_game_files() == {}


def test_no_turn_holds_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("SHARED_CLAIMS_LEDGER", str(tmp_path / "none.json"))
    assert shared_claims.held_game_files() == {}


def _write(queue, path, op="update"):
    g = queue["game"].as_posix()
    request = Request(event="pre_tool", kind="write", paths=(str(path),), ops=(op,), cwd=g, tool_name="Write")
    audit = Audit(g)
    v = engine.pre_tool(request, g, lambda: paths.roots(g, "", {}), audit)
    return v, {rid for rid, _ in audit.fired}


def test_an_edit_to_a_held_game_file_is_refused_and_says_why(queue):
    v, fired = _write(queue, queue["settings"])
    assert v.decision == "deny" and "W-GAME-FILE-HELD" in fired
    assert "Agents.yaml" in v.reason and "delirium-run" in v.reason and "undone" in v.reason


def test_a_relative_spelling_of_the_held_file_is_refused(queue):
    v, fired = _write(queue, "SKSE/Plugins/SkyrimNet/config/Agents.yaml")
    assert "W-GAME-FILE-HELD" in fired


@pytest.mark.parametrize("which", ["test_file", "other"])
def test_an_edit_elsewhere_is_not_judged_by_this_rule(queue, which):
    path = queue["test_file"] if which == "test_file" else queue["game"] / "notes.txt"
    _, fired = _write(queue, path)
    assert "W-GAME-FILE-HELD" not in fired


def _shell(queue, command):
    g = queue["game"].as_posix()
    request = codex.to_request(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "shell", "cwd": g,
                                           "tool_input": {"command": ["bash", "-lc", command]}}), sys.platform)
    audit = Audit(g)
    v = engine.pre_tool(request, g, lambda: paths.roots(g, "", {}), audit)
    return v, {rid for rid, _ in audit.fired}


# Codex refuses a relative mutation target without an absolute workdir (INERT_EXECUTION_CWD), so the commands
# name the file absolutely; the relative spelling is covered by the write-tool test above.
WRITES = {
    "sed-i": "sed -i -b 's/a/b/' '{held}'",          # -b: plain `sed -i` is refused by S-SED-CRLF first
    "append": "echo 'model: b' >> '{held}'",
    "copy-onto": "cp /tmp/new.yaml '{held}'",
    "tee": "echo x | tee '{held}'",
    "powershell-set-content": "pwsh -NoProfile -Command \"Set-Content -Path '{held}' -Value x\"",
}
READS = {
    "cat": "cat '{held}'",
    "grep": "grep model '{held}'",
    "copy-from": "cp '{held}' /tmp/backup.yaml",
    "other-file": "echo x > '{other}'",
}


@pytest.mark.parametrize("name", sorted(WRITES))
def test_a_shell_write_onto_a_held_game_file_is_refused(queue, name):
    v, fired = _shell(queue, WRITES[name].format(held=queue["settings"].as_posix()))
    assert v.decision == "deny" and "S-GAME-FILE-HELD" in fired, name


@pytest.mark.parametrize("name", sorted(READS))
def test_a_shell_read_or_other_write_is_not_judged_by_this_rule(queue, name):
    _, fired = _shell(queue, READS[name].format(held=queue["settings"].as_posix(),
                                                other=queue["settings"].with_name("Other.yaml").as_posix()))
    assert "S-GAME-FILE-HELD" not in fired, name


def test_after_the_restore_the_edit_is_allowed_again(queue):
    (queue["folder"] / "restored.json").write_text("{}", encoding="ascii")
    _, fired = _write(queue, queue["settings"])
    assert "W-GAME-FILE-HELD" not in fired


def test_an_unreadable_queue_allows_and_says_so(queue, monkeypatch):
    def boom():
        raise shared_claims.Unknown("ledger unreadable")
    monkeypatch.setattr(held_files, "held", boom)
    g = queue["game"].as_posix()
    audit = Audit(g)
    request = Request(event="pre_tool", kind="write", paths=(str(queue["settings"]),), cwd=g)
    assert engine._held_game_file(request, audit) is None
    assert "FAILED: the held-game-file check raised Unknown" in audit.path.read_text(encoding="utf-8")


def test_claude_code_refuses_through_its_own_hooks(tmp_path, queue):
    """The real Claude Code hook wrappers (protect-files.sh / protect-bash.sh -> skyguard), not only the engine."""
    import shutil
    from test_detached_launch import _claude
    (tmp_path / "install" / "tools").mkdir(parents=True)
    shutil.copy2(REPO / "tools" / "shared_claims.py", tmp_path / "install" / "tools")   # shipped beside skyguard
    decision, reason = _claude(tmp_path, "protect-files.sh",
                               {"tool_name": "Write", "tool_input": {"file_path": str(queue["settings"]),
                                                                     "content": "model: c\n"}})
    assert decision == "deny" and "undone" in reason
    decision, reason = _claude(tmp_path, "protect-bash.sh",
                               {"tool_name": "Bash", "tool_input": {
                                   "command": "echo x >> '{}'".format(queue["settings"].as_posix())}})
    assert decision == "deny" and "undone" in reason
    decision, _ = _claude(tmp_path, "protect-bash.sh",
                          {"tool_name": "Bash", "tool_input": {"command": "cat '{}'".format(
                              queue["settings"].as_posix())}})
    assert decision != "deny"


def test_the_queue_module_it_reads_is_a_guard_file():
    """Review A-M2: held_files trusts the queue's entry point and its code, so both are hashed and self-protected like the
    guard."""
    from skyguard import self_rules
    hashed = {line.split("  ", 1)[1] for line in (REPO / "GUARD-FILES.sha256").read_text(encoding="utf-8").splitlines() if "  " in line}
    for rel in ("tools/shared_claims.py", "tools/modding_harness/shared_claims.py"):
        assert self_rules.install_kind(rel.split("/")) == self_rules.GUARD
        assert rel in hashed
