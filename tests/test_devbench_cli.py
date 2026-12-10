"""Behavioral tests for tools/devbench-cli.sh against a mock DevBench server.

The exit codes are the contract -- anything scripting this wrapper branches on
them -- so they are asserted, not just the human-readable text.

Why this suite exists: from v3.3 to v3.5.1 `alive` diffed the frame counter
across two `inspect` calls, but every DevBench tool call runs on the game's main
thread and 504s after 5s when that thread is stuck. On a genuine hang the probe
hung too, and the result was indistinguishable from a closed game. The check
failed in precisely the case it existed for, and nothing caught it for three
releases.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import BASH, REPO, scratch_dir

CLI = REPO / "tools" / "devbench-cli.sh"
MOCK = Path(__file__).resolve().parent / "mock_devbench.py"


# Everything devbench-cli.sh shells out to, minus jq. `bash` is here because
# the test itself execs it.
NEEDED = ["bash", "curl", "sed", "head", "tr", "cat", "sleep", "env", "dirname", "awk"]

_nojq_dir: Path | None = None


def _path_without_jq() -> str:
    """A PATH with everything the script needs except jq.

    Dropping whole PATH entries that contain jq works on Windows, where jq sits
    in its own WinGet/choco directory. It is wrong on Linux: jq lives in
    /usr/bin alongside bash, curl and coreutils, so dropping that directory
    takes the interpreter with it and the run dies with
    "No such file or directory: 'bash'" having tested nothing.
    """
    if os.name == "nt":
        keep = []
        for entry in os.environ.get("PATH", "").split(os.pathsep):
            if not entry:
                continue
            d = Path(entry)
            if (d / "jq").exists() or (d / "jq.exe").exists():
                continue
            keep.append(entry)
        return os.pathsep.join(keep)

    global _nojq_dir
    if _nojq_dir is None:
        _nojq_dir = Path(scratch_dir("toolkit-nojq-"))
        for name in NEEDED:
            real = shutil.which(name)
            if real:
                # A COPY (Linux CI run 38187755448): the test harness barrier refuses a symlink to a file outside the
                # fixture -- writing through it would write /usr/bin/bash -- so symlink_to raised and left the
                # directory without curl for every later test.
                shutil.copy2(real, _nojq_dir / name)
    return str(_nojq_dir)


def held_dead_port():
    """A port guaranteed to refuse connections, held open for the caller.

    Binding without listening is what makes this reliable: the port cannot be
    grabbed by another process while the test runs, and a connect attempt is
    refused rather than accepted. The old "bind port 0, close it, assume it
    stays free" approach was a race that would surface as a spurious failure.
    """
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    return s, s.getsockname()[1]


def _wait_until_listening(port: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            s.settimeout(0.25)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.05)
    return False


class Server:
    def __init__(self, mode: str):
        # Port 0: the server binds, then tells us which port it got. Choosing a
        # port here and hoping it is still free when the child binds it is a
        # race that shows up as an intermittent "never started listening".
        self.proc = subprocess.Popen(
            [sys.executable, str(MOCK), "0", mode],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        line = self.proc.stdout.readline().strip()
        if not line.startswith("PORT="):
            self.stop()
            raise RuntimeError(f"mock server ({mode}) did not announce a port: {line!r}")
        self.port = int(line.split("=", 1)[1])
        if not _wait_until_listening(self.port):
            self.stop()
            raise RuntimeError(f"mock server ({mode}) never started listening")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


@pytest.fixture
def server(request):
    s = Server(request.param)
    yield s
    s.stop()


def run_cli(*args, port: int, mask_jq: bool = False):
    env = dict(os.environ)
    env.pop("DEVBENCH_FORCE", None)          # an exported override would turn every refusal test green-for-nothing
    env["DEVBENCH_PORT"] = str(port)
    if mask_jq:
        env["PATH"] = _path_without_jq()
        # Prove the mask worked. If jq were still reachable this test would run
        # the jq path and pass while claiming to cover the fallback -- a test
        # that examines nothing must never report success.
        probe = subprocess.run([BASH, "-c", "command -v jq"], env=env,
                               capture_output=True, text=True)
        assert probe.returncode != 0, (
            f"jq still resolvable after masking: {probe.stdout.strip()!r}")
    return subprocess.run(
        [BASH, str(CLI), *args],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=120,
    )


# ----------------------------------------------------------------- liveness

@pytest.mark.parametrize("server", ["running"], indirect=True)
def test_running_game_reports_running(server):
    r = run_cli("alive", port=server.port)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RUNNING" in r.stdout


@pytest.mark.parametrize("server", ["paused"], indirect=True)
def test_paused_game_is_not_called_a_hang(server):
    """A frozen frame alone is not evidence of a hang -- menus and loading
    screens freeze it too. The old check cried wolf every time."""
    r = run_cli("alive", port=server.port)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "NOT ADVANCING" in r.stdout
    assert "HUNG" not in r.stdout, "a pause was reported as a hang"


@pytest.mark.parametrize("server", ["hung"], indirect=True)
def test_starved_main_thread_is_reported_as_hung(server):
    """Frame frozen AND pendingTasks piling up while lastTaskFrame stalls."""
    r = run_cli("alive", port=server.port)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "HUNG" in r.stdout or "STARVED" in r.stdout


@pytest.mark.parametrize("server", ["notingame"], indirect=True)
def test_no_save_loaded_is_its_own_state(server):
    """frame < 0 means the server is up but nothing is loaded -- distinct from
    both running and hung, and it gets its own exit code."""
    r = run_cli("alive", port=server.port)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "NOT IN GAME" in r.stdout


@pytest.mark.parametrize("server", ["legacy"], indirect=True)
def test_pre_1_11_devbench_falls_back_and_says_so(server):
    """Older DevBench has no /api/health. The wrapper must degrade to the legacy
    frame diff rather than fail, and must say that it did."""
    r = run_cli("alive", port=server.port)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "RUNNING" in r.stdout
    assert "predates" in r.stderr or "legacy" in r.stderr.lower()


def test_dead_port_is_distinguishable_from_a_hang():
    """No server at all: exit 1, with the closed-game message."""
    sock, port = held_dead_port()
    try:
        r = run_cli("alive", port=port)
    finally:
        sock.close()
    assert r.returncode == 1
    assert "no response" in (r.stdout + r.stderr).lower()
    # Both runtimes get a route to a running game, not only VR.
    assert "tools/vr-headless.sh" in r.stderr and "tools/skyrim-launch.py run --owner NAME --queue" in r.stderr
    assert "skse64.log" in r.stderr


# ----------------------------------------------------------- HTTP semantics

@pytest.mark.parametrize("server", ["busy504"], indirect=True)
def test_504_is_reported_as_a_busy_main_thread(server):
    """504 means the server is fine and the game is busy. Before v3.5.1 any
    JSON body counted as success and this printed as though it worked."""
    r = run_cli("state", port=server.port)
    assert r.returncode != 0, "a 504 was treated as success"
    assert "504" in r.stderr


@pytest.mark.parametrize("server", ["badarg400"], indirect=True)
def test_400_is_reported_as_a_bad_argument(server):
    r = run_cli("inspect", "vm", port=server.port)
    assert r.returncode != 0, "a 400 was treated as success"
    assert "400" in r.stderr


# ------------------------------------------------------------------- no jq

@pytest.mark.parametrize("server,code,words", [("running", 0, ("RUNNING",)), ("hung", 2, ("HUNG", "STARVED")),
                                               ("notingame", 3, ("NOT IN GAME",))], indirect=["server"])
def test_liveness_still_works_without_jq(server, code, words):
    """jget's no-jq branch is hand-rolled sed and is the least-exercised code in
    the script; every verdict must survive losing jq -- the SAME verdict as with jq
    (v4.0.0 review L4a L7: any of 0/2/3 used to pass, so a hang read as running passed)."""
    r = run_cli("alive", port=server.port, mask_jq=True)
    assert "instance:" in r.stdout, r.stdout + r.stderr
    assert r.returncode == code, r.stdout + r.stderr
    assert any(w in r.stdout for w in words), r.stdout


# ----------------------------------------------------------------- the safety gate in front of every write

def _gated(mode, args, tmp_path, monkeypatch, mask_jq=False):
    """Run a write command against a mock in `mode`; return the result and the writes the mock received."""
    log = tmp_path / "requests.log"
    monkeypatch.setenv("MOCK_LOG", str(log))
    s = Server(mode)
    try:
        r = run_cli(*args, port=s.port, mask_jq=mask_jq)
    finally:
        s.stop()
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    writes = [x for x in lines if x.startswith("/api/tool/console") or
              (x.startswith("/api/tool/papyrus") and "IsInKillMove" not in x)]
    return r, writes


@pytest.mark.parametrize("mode,why", [
    ("paused", "not advancing"), ("hung", "not advancing"), ("notingame", "no save loaded"),
    ("loading", "load is in progress"), ("blocked", "Tutorial Menu"), ("killmove", "kill move"),
])
@pytest.mark.parametrize("args", [("exec", "player.getav health"), ("call", "Utility", "GetCurrentGameTime"),
                                  ("notify", "hello"), ("tool", "menu", '{"action":"accept"}')])
def test_writes_refuse_and_send_nothing_when_unsafe(mode, why, args, tmp_path, monkeypatch):
    r, writes = _gated(mode, args, tmp_path, monkeypatch)
    assert r.returncode == 7, r.stdout + r.stderr          # 7, not 4: 4 is DevBench's 400 (a retry will not help)
    assert why in r.stderr and "refusing to act" in r.stderr
    assert writes == [], writes


@pytest.mark.parametrize("args", [("exec", "player.getav health"), ("notify", "hello")])
def test_a_write_with_no_devbench_at_all_exits_1_not_7(args):
    """Review 2026-12-09: a write with the game closed used to exit 7 ("wait and retry"), so an agent could retry
    for ever. No answer at all is exit 1, as before 4.5.0, with the closed-game message."""
    sock, port = held_dead_port()
    try:
        r = run_cli(*args, port=port)
    finally:
        sock.close()
    assert r.returncode == 1, r.stdout + r.stderr
    assert "no response" in r.stderr.lower()


def test_a_write_while_the_main_thread_is_busy_is_7(tmp_path, monkeypatch):
    """A 504 from the safety check means the game is busy now: wait and retry (7), not 'not running' (1)."""
    r, writes = _gated("busy504", ("exec", "player.getav health"), tmp_path, monkeypatch)
    assert r.returncode == 7, r.stdout + r.stderr
    assert writes == [], writes


def test_a_safe_game_lets_the_write_through(tmp_path, monkeypatch):
    r, writes = _gated("running", ("exec", "player.getav health"), tmp_path, monkeypatch)
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(writes) >= 1 and '"exec"' in writes[0]


def test_force_skips_the_check_visibly(tmp_path, monkeypatch):
    r, writes = _gated("paused", ("exec", "--force", "player.getav health"), tmp_path, monkeypatch)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--force" in r.stderr and writes


def test_reads_are_never_gated(tmp_path, monkeypatch):
    for args in (("inspect", "state"), ("tool", "inspect", '{"kind":"state"}')):
        r, _ = _gated("paused", args, tmp_path, monkeypatch)
        assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("mode,code,why", [("running", 0, "SAFE"), ("blocked", 7, "Tutorial Menu"),
                                          ("killmove", 7, "in a kill move")])
@pytest.mark.parametrize("mask_jq", [False, True])
def test_safe_reports_the_reason(mode, code, why, mask_jq, tmp_path, monkeypatch):
    r, _ = _gated(mode, ("safe",), tmp_path, monkeypatch, mask_jq=mask_jq)
    assert r.returncode == code, r.stdout + r.stderr
    assert why in r.stdout


@pytest.mark.parametrize("mask_jq", [False, True])
@pytest.mark.parametrize("args,key,want", [
    (("exec", 'help "Foo" 4'), "command", 'help "Foo" 4'),
    (("exec", "say a" + chr(92) + "b"), "command", "say a" + chr(92) + "b"),
    (("notify", 'the "hero" is here'), "args", ['the "hero" is here']),
    # Other control characters: jq escapes them, the no-jq path drops them; either way the body is valid JSON.
    (("notify", "bell" + chr(7) + "here" + chr(27)), "args", ["bell" + chr(7) + "here" + chr(27)]),
])
def test_writes_send_valid_json_with_and_without_jq(args, key, want, mask_jq, tmp_path, monkeypatch):
    # review 2026-12-08: without jq the body was built by interpolation, so a quote broke the JSON (DevBench: 400)
    log = tmp_path / "requests.log"
    monkeypatch.setenv("MOCK_LOG", str(log))
    s = Server("running")
    try:
        r = run_cli(*args, port=s.port, mask_jq=mask_jq)
    finally:
        s.stop()
    assert r.returncode == 0, r.stdout + r.stderr
    sent = [json.loads(x.split(" ", 1)[1]) for x in log.read_text(encoding="utf-8").splitlines()
            if x.startswith(("/api/tool/console", "/api/tool/papyrus")) and "IsInKillMove" not in x]
    if mask_jq and isinstance(want, list):
        want = ["".join(c for c in w if c in "\t\n" or ord(c) >= 32) for w in want]
    assert sent and sent[0][key] == want, sent
