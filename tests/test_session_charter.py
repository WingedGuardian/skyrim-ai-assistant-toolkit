"""Session charter and ledger at SessionStart (2026-10-27): the shared core's charter (the session's origin) and its
open ledger are appended after the knowledgebase guard and preferences at every source, within the hosts' budgets."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

from conftest import REPO

sys.path.insert(0, str(REPO / "tools"))
from skyguard import session  # noqa: E402
from modding_harness import charter, ledger  # noqa: E402

SID = "0b7c6733-5bc4-4b6f-af5e-8c64ed2ce4fe"


def _seed(project):
    charter.capture_origin(json.dumps({"session_id": SID, "prompt": "Port the mod to VR"}).encode(), str(project))
    ledger.main(["--workspace", str(project), "--session", SID, "add", "--", "Rebuild the ESP"])


def test_the_charter_and_open_ledger_follow_the_guard_text(tmp_path, capsys):
    _seed(tmp_path)
    capsys.readouterr()
    out = session.with_charter("KB GUARD: ok\nUSER PREFERENCES: x", str(tmp_path), SID)
    assert out.startswith("KB GUARD: ok\nUSER PREFERENCES: x\nSESSION CHARTER")
    assert "> Port the mod to VR" in out
    assert "[Ledger open: 1" in out and "Rebuild the ESP" in out


def test_no_session_id_leaves_the_text_alone(tmp_path):
    assert session.with_charter("KB GUARD: ok", str(tmp_path), "") == "KB GUARD: ok"


def test_a_charter_that_does_not_fit_becomes_a_pointer(tmp_path, capsys):
    _seed(tmp_path)
    capsys.readouterr()
    out = session.with_charter("P" * 7000, str(tmp_path), SID)
    assert "list the open ledger yourself." in out and "Ledger commands, run as" in out
    assert "--session={}".format(SID) in out
    assert ".agent-sessions/{}.md".format(SID) in out
    assert "Port the mod to VR" not in out
    assert len(out.encode("utf-8")) < 8000


def test_a_broken_core_is_reported_in_one_line(tmp_path):
    with mock.patch.object(charter, "render", side_effect=RuntimeError("boom")):
        out = session.with_charter("KB GUARD: ok", str(tmp_path), SID)
    assert out.splitlines()[-1].startswith("SESSION CHARTER: NOT INJECTED")


# ---- tools/session-charter.sh: the per-prompt hook (UserPromptSubmit), outside skyguard ------------------------------
import os  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="no bash")


@pytest.mark.parametrize("filler", [0, 6900], ids=["room", "no room"])
def test_the_start_text_asks_for_the_mission_also_when_it_is_cut_short(tmp_path, filler):
    text = session.with_charter("g" * filler, tmp_path, SID)
    assert "REQUIRED" in text and "mission" in text
    ledger.main(["--workspace", str(tmp_path), "--session", SID, "mission", "--", "Port it"])
    assert "REQUIRED" not in session.with_charter("g" * filler, tmp_path, SID)


def _install(root, python):
    """A minimal install: the hook, the shared core, and skyrim-paths.env naming `python` the way setup.sh's sq() does."""
    (root / "tools").mkdir()
    shutil.copy2(REPO / "tools" / "session-charter.sh", root / "tools" / "session-charter.sh")
    shutil.copytree(REPO / "tools" / "modding_harness", root / "tools" / "modding_harness",
                    ignore=shutil.ignore_patterns("__pycache__"))
    quoted = "'" + str(python).replace("'", "'\\''") + "'"
    (root / "skyrim-paths.env").write_text("SKYRIM_GAME_ROOT='x'\nSKYGUARD_PYTHON=" + quoted + "\n", encoding="utf-8")


def _prompt(root, payload, env_extra=None):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    env["MODDING_HARNESS_MAILBOX_DIR"] = str(Path(root).parent / "mailbox")   # never this machine's real mailbox
    for key, value in (env_extra or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run([BASH, str(root / "tools" / "session-charter.sh")], input=raw, capture_output=True,
                          cwd=str(root), env=env, timeout=120)


@needs_bash
def test_every_prompt_asks_for_the_ledgers_mission_until_it_is_set(tmp_path):
    """The hook used to stop early for a session without a ledger, so no session ever heard that it has one (#96)."""
    root = tmp_path / "game"
    root.mkdir()
    shim = tmp_path / "py'thon"                          # setup.sh quotes the name: the hook must unquote it
    shim.write_text('#!/bin/sh\nexec "{}" "$@"\n'.format(sys.executable), encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    _install(root, shim)
    for text in ("Port the mod to VR", "and the textures"):
        r = _prompt(root, {"session_id": SID, "prompt": text})
        assert r.returncode == 0 and r.stdout.startswith(b"REQUIRED") and b"mission -- '" in r.stdout, r
    assert "> Port the mod to VR" in (root / ".agent-sessions" / (SID + ".md")).read_text(encoding="utf-8")
    ledger.main(["--workspace", str(root), "--session", SID, "mission", "--", "Port it"])
    assert b"REQUIRED" not in _prompt(root, {"session_id": SID, "prompt": "next"}).stdout


@needs_bash
def test_unread_mail_is_named_beside_the_ledger_line(tmp_path):
    from modding_harness import mailbox
    root = tmp_path / "game"
    root.mkdir()
    _install(root, sys.executable)
    box = mailbox.Mailbox(tmp_path / "mailbox")
    me = box.join("claude-skyrim", "claude", str(root), session_id=SID)
    other = box.join("codex-skyrim", "codex", str(root))
    try:
        other.send("claude-skyrim", "the build passed")
        out = _prompt(root, {"session_id": SID, "prompt": "next"}).stdout.decode()
        assert "MAILBOX: 1 unread message for you (claude-skyrim) from codex-skyrim" in out and "REQUIRED" in out
        me.read()
        assert "MAILBOX" not in _prompt(root, {"session_id": SID, "prompt": "and then"}).stdout.decode()
    finally:
        me.close()
        other.close()


@needs_bash
@pytest.mark.parametrize("where", ["default-folder", "backslash-override"])
def test_the_hook_finds_the_mailbox_where_the_core_keeps_it(tmp_path, where):
    """With no override: LOCALAPPDATA on Windows, else XDG_DATA_HOME."""
    from modding_harness import mailbox
    if where == "backslash-override" and sys.platform != "win32":
        pytest.skip("a backslash folder spelling is a Windows case")
    root = tmp_path / "game"
    root.mkdir()
    _install(root, sys.executable)
    data = tmp_path / "data"
    if where == "backslash-override":
        base, extra = tmp_path / "mbx", {"MODDING_HARNESS_MAILBOX_DIR": str(tmp_path / "mbx").replace("/", "\\")}
    elif sys.platform == "win32":
        base, extra = data / "modding-agent-harness" / "mailbox", {"MODDING_HARNESS_MAILBOX_DIR": None,
                                                                   "LOCALAPPDATA": str(data)}
    else:
        base, extra = data / "modding-agent-harness" / "mailbox", {"MODDING_HARNESS_MAILBOX_DIR": None,
                                                                   "XDG_DATA_HOME": str(data)}
    assert mailbox.home({k: v for k, v in extra.items() if v is not None}) == Path(str(base).replace("/", os.sep)) \
        or where == "backslash-override"
    _prompt(root, {"session_id": SID, "prompt": "Port the mod to VR"}, extra)
    box = mailbox.Mailbox(base)
    me = box.join("claude-skyrim", "claude", str(root), session_id=SID)
    other = box.join("codex-skyrim", "codex", str(root))
    try:
        other.send("claude-skyrim", "the build passed")
        r = _prompt(root, {"session_id": SID, "prompt": "next"}, extra)
        assert "MAILBOX: 1 unread message for you (claude-skyrim)" in r.stdout.decode(), r
    finally:
        me.close()
        other.close()


@needs_bash
def test_an_open_ledger_row_is_listed_on_every_prompt(tmp_path):
    root = tmp_path / "game"
    root.mkdir()
    _install(root, sys.executable)
    _prompt(root, {"session_id": SID, "prompt": "Port the mod to VR"})
    ledger.main(["--workspace", str(root), "--session", SID, "add", "--", "Rebuild the ESP"])
    r = _prompt(root, {"session_id": SID, "prompt": "next"})
    assert r.returncode == 0
    out = r.stdout.decode()
    assert out.startswith("[Ledger open: 1") and "Rebuild the ESP" in out


@needs_bash
@pytest.mark.parametrize("payload", [b"", b"not json", b'{"prompt": "no id"}',
                                     json.dumps({"session_id": "../escape", "prompt": "x"}).encode()])
def test_a_bad_payload_prints_nothing_and_writes_nothing(tmp_path, payload):
    root = tmp_path / "game"
    root.mkdir()
    _install(root, sys.executable)
    r = _prompt(root, payload)
    assert (r.returncode, r.stdout) == (0, b"")
    assert not (root / ".agent-sessions").exists()


@needs_bash
@pytest.mark.parametrize("env_text", [None, "SKYGUARD_PYTHON=''\n", "SKYGUARD_PYTHON='/no/such/python'\n"])
def test_no_usable_interpreter_is_silent(tmp_path, env_text):
    root = tmp_path / "game"
    root.mkdir()
    _install(root, sys.executable)
    if env_text is None:
        (root / "skyrim-paths.env").unlink()
    else:
        (root / "skyrim-paths.env").write_text(env_text, encoding="utf-8")
    r = _prompt(root, {"session_id": SID, "prompt": "x"})
    assert (r.returncode, r.stdout) == (0, b"")


def test_the_hook_is_registered_for_every_prompt_and_not_as_a_guard():
    settings = json.loads((REPO / "agent" / "targets" / "claude" / "settings.json").read_text(encoding="utf-8"))
    (group,) = settings["hooks"]["UserPromptSubmit"]
    (entry,) = group["hooks"]
    assert entry["command"] == 'bash "$CLAUDE_PROJECT_DIR/tools/session-charter.sh"'
    assert entry["timeout"] >= 30
    assert not (REPO / ".claude" / "hooks" / "session-charter.sh").exists()


def _protect_bash(root, command):
    payload = {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": command}, "cwd": str(root)}
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_ENV_FILE"}
    r = subprocess.run([sys.executable, "-B", str(REPO / "tools" / "skyguard" / "run.py"), "claude", "protect-bash",
                        "--project", str(root), "--root", str(root), "--root-win", str(root).replace("\\", "/")],
                       input=json.dumps(payload).encode(), capture_output=True, timeout=120, env=env)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode() or "{}")


@pytest.mark.parametrize("verb", ["add -- 'Rebuild the ESP'", "list", "mission -- 'Port the mod to VR'",
                                  "update L123456 --status done --evidence 'built and loaded in game'"])
def test_the_guard_lets_the_session_run_the_printed_ledger_commands(tmp_path, verb):
    """The session changes its ledger only through the command ledger.commands() prints. If protect-bash refused it,
    the ledger would stay empty while every prompt said it was there."""
    root = tmp_path / "game"
    root.mkdir()
    _install(root, sys.executable)
    (root / "skyrim-paths.env").unlink()    # the fixture's dummy game root would make the guard fail closed (inert)
    printed = ledger.commands(str(root), SID)
    command = printed.split("`")[1] + " " + verb
    assert _protect_bash(root, command) == {}, command
    # control: the same engine on the same root does refuse a destructive command
    assert _protect_bash(root, "rm -rf Data")["hookSpecificOutput"]["permissionDecision"] == "deny"
