"""tools/mailbox-wake.sh: Claude Code's turn-end hook that wakes an idle session when agent-mailbox mail arrives.

The hook is registered with `asyncRewake`: it runs in the background, and exit 2 with a line on stderr wakes the
session. The shared core's `mailbox.py wait` says "wake" with exit 10 and the line on stdout. The wrapper's one job is
to turn exactly that into exit 2, and everything else into exit 0: Python itself exits 2 when it cannot open the
script, and a wrapper that passed that through would wake the session at every turn end, with no limit able to act.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / "tools" / "mailbox-wake.sh"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="no bash to run the hook wrapper")

#: Stands in for tools/modding_harness/mailbox.py: says what the test tells it to, and leaves a mark that it ran.
STUB = '''import os, sys
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "RAN"), "w").write(" ".join(sys.argv[1:]) + "\\n" + sys.stdin.read())
sys.stdout.write(os.environ.get("STUB_OUT", ""))
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
'''


def _install(tmp_path: Path, python=sys.executable, stub=True) -> Path:
    root = tmp_path / "install"
    (root / "tools" / "modding_harness").mkdir(parents=True)
    shutil.copy2(WRAPPER, root / "tools" / "mailbox-wake.sh")
    if stub:
        (root / "tools" / "modding_harness" / "mailbox.py").write_text(STUB, encoding="utf-8")
    if python is not None:
        (root / "skyrim-paths.env").write_text("SKYGUARD_PYTHON='{}'\n".format(Path(python).as_posix()), encoding="utf-8")
    return root


def _store(tmp_path: Path, sessions=True) -> Path:
    store = tmp_path / "mailbox"
    if sessions:
        (store / "sessions").mkdir(parents=True)
        (store / "sessions" / "claude-skyrim.json").write_text("{}", encoding="utf-8")
    return store


def _run(root: Path, store, payload=None, timeout=60, **env):
    full = {k: v for k, v in os.environ.items() if k not in ("MODDING_HARNESS_MAILBOX_WAKE", "STUB_OUT", "STUB_EXIT")}
    full["MODDING_HARNESS_MAILBOX_DIR"] = str(store)
    full.update(env)
    raw = json.dumps(payload or {"session_id": "sid-1", "hook_event_name": "Stop"})
    return subprocess.run([BASH, str(root / "tools" / "mailbox-wake.sh")], input=raw, capture_output=True, text=True,
                          env=full, timeout=timeout, cwd=str(root))


def _ran(root: Path) -> bool:
    return (root / "tools" / "modding_harness" / "RAN").exists()


def test_a_wake_from_the_core_becomes_exit_2_with_the_line_on_stderr(tmp_path):
    root = _install(tmp_path)
    r = _run(root, _store(tmp_path), STUB_EXIT="10", STUB_OUT="MAILBOX: unread mail is waiting for this session (x).\n")
    assert r.returncode == 2, r
    assert r.stderr.strip() == "MAILBOX: unread mail is waiting for this session (x)."
    assert r.stdout == ""
    ran = (root / "tools" / "modding_harness" / "RAN").read_text(encoding="utf-8")
    assert ran.startswith("wait\n") and '"session_id": "sid-1"' in ran          # the hook's payload reaches the core


@pytest.mark.parametrize("code,out", [
    ("2", "MAILBOX: python could not open the script and printed this anyway\n"),   # the interpreter's own exit 2
    ("0", "MAILBOX: nothing to wake for\n"),
    ("1", "MAILBOX: a crash\n"),
    ("10", ""),                                                                     # the wake code with no line
    ("10", "something that is not the mailbox's line\n"),
    ("137", "MAILBOX: killed\n"),
], ids=["python-exit-2", "exit-0", "exit-1", "wake-code-no-line", "wake-code-other-text", "killed"])
def test_anything_else_is_exit_0_and_silent(tmp_path, code, out):
    root = _install(tmp_path)
    r = _run(root, _store(tmp_path), STUB_EXIT=code, STUB_OUT=out)
    assert (r.returncode, r.stderr, r.stdout) == (0, "", ""), r
    assert _ran(root)


def test_a_missing_core_script_is_exit_0(tmp_path):
    """`python <missing file>` exits 2: the very case the wake code was moved away from."""
    root = _install(tmp_path, stub=False)
    r = _run(root, _store(tmp_path))
    assert (r.returncode, r.stderr) == (0, ""), r


def test_an_interpreter_that_is_not_there_is_exit_0(tmp_path):
    root = _install(tmp_path, python=tmp_path / "no" / "python.exe")
    r = _run(root, _store(tmp_path), STUB_EXIT="10", STUB_OUT="MAILBOX: x\n")
    assert (r.returncode, r.stderr) == (0, ""), r
    assert not _ran(root)


def test_no_recorded_interpreter_is_exit_0(tmp_path):
    root = _install(tmp_path, python=None)
    r = _run(root, _store(tmp_path), STUB_EXIT="10", STUB_OUT="MAILBOX: x\n")
    assert r.returncode == 0 and not _ran(root)


@pytest.mark.parametrize("case", ["no mailbox folder", "no session ever joined", "switched off by file",
                                  "switched off by environment"],
                         ids=["no-folder", "no-session", "off-file", "off-environment"])
def test_nothing_to_wait_for_starts_no_python(tmp_path, case):
    """Every turn end runs this hook; when the mailbox is unused or waking is off it costs one bash start."""
    root = _install(tmp_path)
    store = _store(tmp_path, sessions=case != "no session ever joined")
    env = {"STUB_EXIT": "10", "STUB_OUT": "MAILBOX: x\n"}
    if case == "no mailbox folder":
        store = tmp_path / "nowhere"
    if case == "no session ever joined":
        (store / "sessions").mkdir(parents=True)
    if case == "switched off by file":
        (store / "wake").mkdir()
        (store / "wake" / "OFF").write_text("off\n", encoding="utf-8")
    if case == "switched off by environment":
        env["MODDING_HARNESS_MAILBOX_WAKE"] = "off"
    r = _run(root, store, **env)
    assert (r.returncode, r.stderr) == (0, ""), r
    assert not _ran(root)


def test_the_wrapper_is_a_valid_lf_script():
    """A CRLF copy makes bash exit 2 on a syntax error, which the host would read as a wake at every turn end."""
    assert b"\r" not in WRAPPER.read_bytes()
    assert subprocess.run([BASH, "-n", str(WRAPPER)], capture_output=True, timeout=30).returncode == 0


def test_the_hook_is_registered_to_run_in_the_background_for_longer_than_a_waiter_lives():
    sys.path.insert(0, str(REPO / "tools"))
    from modding_harness import mailbox
    for source in (REPO / "agent" / "targets" / "claude" / "settings.json", REPO / ".claude" / "settings.json"):
        stop = json.loads(source.read_text(encoding="utf-8"))["hooks"]["Stop"]
        entries = [h for group in stop for h in group["hooks"] if "mailbox-wake.sh" in h["command"]]
        assert len(entries) == 1, source
        entry = entries[0]
        assert entry["command"] == 'bash "$CLAUDE_PROJECT_DIR/tools/mailbox-wake.sh"'
        assert entry["asyncRewake"] is True
        assert entry["timeout"] > mailbox.WAIT_MAX_S, "the host would end the waiter before it ends itself"


def test_the_wake_hook_is_a_guard_file_and_part_of_every_release():
    """It is registered to run by itself at every turn end, so an agent's edit to it is judged like any hook's, a
    guarded update asks before replacing it, and a release without it would register a hook that is not there."""
    sys.path.insert(0, str(REPO / "tools"))
    import importlib.util
    from skyguard import self_rules, update_check
    assert self_rules.install_kind(["tools", "mailbox-wake.sh"]) == self_rules.GUARD
    assert "tools/mailbox-wake.sh" in update_check.GUARD_GLOBS
    spec = importlib.util.spec_from_file_location("check_release_payload", REPO / "tools" / "check-release-payload.py")
    payload = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(payload)
    assert "tools/mailbox-wake.sh" in payload.CORE_REQUIRED
    assert "tools/mailbox-wake.sh" in (REPO / "GUARD-FILES.sha256").read_text(encoding="utf-8")


def test_real_mail_for_this_session_wakes_it_through_the_real_core(tmp_path):
    """End to end: the shipped wrapper, the vendored core, a real store, a session found by its session id."""
    sys.path.insert(0, str(REPO / "tools"))
    from modding_harness import mailbox
    root = _install(tmp_path, stub=False)
    shutil.rmtree(root / "tools" / "modding_harness")
    shutil.copytree(REPO / "tools" / "modding_harness", root / "tools" / "modding_harness",
                    ignore=shutil.ignore_patterns("__pycache__"))
    box = mailbox.Mailbox(tmp_path / "mailbox")
    sender = box.join("codex-skyrim", host="codex", project=str(root))
    me = box.join("claude-skyrim", host="claude", project=str(root), session_id="sid-1")
    try:
        sender.send("claude-skyrim", "the build passed")
        mail = next((tmp_path / "mailbox" / "inbox" / "claude-skyrim").glob("*.json"))
        old = time.time() - 60                              # past the grace fresh mail gets
        os.utime(mail, (old, old))
        r = _run(root, tmp_path / "mailbox", timeout=120)
        assert r.returncode == 2, r
        assert r.stderr.startswith("MAILBOX: unread mail is waiting for this session (claude-skyrim)."), r.stderr
        assert "the build passed" not in r.stderr           # the line carries no mail text
        again = subprocess.run([sys.executable, "-B", "-c",
                                "import sys; sys.path.insert(0, sys.argv[1]); from modding_harness import mailbox;"
                                "print(repr(mailbox.Mailbox(sys.argv[2]).claim_wake('claude-skyrim')))",
                                str(root / "tools"), str(tmp_path / "mailbox")], capture_output=True, text=True,
                               timeout=60)
        assert again.stdout.strip() == "''", again              # that mail wakes nobody a second time
    finally:
        me.close()
        sender.close()
