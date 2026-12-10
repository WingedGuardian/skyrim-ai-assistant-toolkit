"""S-LAUNCH-OUTSIDE-QUEUE (user ruling 2026-12-09): a command that itself starts the game or SteamVR is refused,
narrowly: only a start, never a command that merely names the program."""
import json
import sys
from types import SimpleNamespace

import pytest

from conftest import REPO
sys.path.insert(0, str(REPO / "tools"))
from skyguard import engine, paths, queue_launch  # noqa: E402
from skyguard.adapters import codex  # noqa: E402
from skyguard.audit import Audit  # noqa: E402

GAME = r"C:\Games\Skyrim Install VR"           # a synthetic folder, never the real install

STARTS = {
    "braced-var-start": '"${GAME}/sksevr_loader.exe"',
    "braced-var-start-unquoted": "${GAME}/SkyrimVR.exe",
    "brace-block-start": "{ ./sksevr_loader.exe; }",
    "escaped-brace-spans-segments": r"echo \${ ; ./sksevr_loader.exe ; echo }",
    "dollar-brace-across-lines": "echo $${\n./sksevr_loader.exe\necho }",
    "unclosed-brace-then-start": "echo ${GAME ; SkyrimVR.exe",
    "quoted-brace-in-default": "echo ${x:-'}'} ; ./sksevr_loader.exe",
    "dquoted-brace-in-default": 'echo ${x:-"}"} && ./sksevr_loader.exe',
    "substitution-in-default": "echo ${x:-$(./sksevr_loader.exe)}",
    "command-substitution": "echo $(./sksevr_loader.exe)",
    "backtick-substitution": "echo `./sksevr_loader.exe`",
    "quoted-substitution": 'echo "$(./sksevr_loader.exe)"',
    "quoted-substitution-chain": 'echo "$(true; ./sksevr_loader.exe)"',
    "quoted-substitution-cd": 'echo "$(cd /g && ./sksevr_loader.exe)"',
    "nested-substitution": 'echo "$(echo $(./sksevr_loader.exe))"',
    "after-substitution": 'x=$(pwd); ./sksevr_loader.exe',
    "steam-url": 'start "" "steam://rungameid/611670"',
    "steam-run": "explorer.exe steam://run/611670",
    "applaunch": r'"C:\Program Files (x86)\Steam\steam.exe" -applaunch 611670',
    "steamvr-url": "start steam://rungameid/250820",
    "se-applaunch": "steam.exe -applaunch 489830",
    "gog-galaxy-rungame": r'"C:\Program Files (x86)\GOG Galaxy\GalaxyClient.exe" /command=runGame /gameId=1711230643 '
                          r'/path="D:\GOG Games\Skyrim Anniversary Edition"',
    "gog-galaxy-id-first": "GalaxyClient.exe /gameId=1711230643 /command=runGame",
    "gog-galaxy-ae-upgrade-id": "GalaxyClient.exe /command=runGame /gameId=1162721350",
    "gog-galaxy-via-start": r'start "" "C:\Program Files (x86)\GOG Galaxy\GalaxyClient.exe" /command=runGame /gameId=1711230643',
    "gog-galaxy-start-process": r'Start-Process "C:\Program Files (x86)\GOG Galaxy\GalaxyClient.exe" '
                                '-ArgumentList "/command=runGame /gameId=1711230643"',
    "epic-url": 'start "" "com.epicgames.launcher://apps/ac82db5035584c7f8a2c548d98c86b2c?action=launch&silent=true"',
    "epic-url-triple": "Start-Process 'com.epicgames.launcher://apps/ns%3Aitem%3Aac82db5035584c7f8a2c548d98c86b2c?action=launch&silent=true'",
    "epic-url-second-app": "explorer.exe com.epicgames.launcher://apps/5d600e4f59974aeba0259c7734134e27?action=launch",
    "loader-direct": rf'"{GAME}\sksevr_loader.exe"',
    "loader-relative": "./sksevr_loader.exe &",
    "game-bare": "SkyrimVR.exe",
    "cmd-start": rf'cmd /c start "" /d "{GAME}" sksevr_loader.exe',
    "cmd-c": rf'cmd.exe /c "{GAME}\SkyrimVR.exe"',
    "ps-variable-start": '$g = "' + GAME + r'"; Start-Process -FilePath "$g\sksevr_loader.exe" -WorkingDirectory $g',
    "start-process": rf'Start-Process -FilePath "{GAME}\sksevr_loader.exe" -WorkingDirectory "{GAME}"',
    "saps": rf"saps '{GAME}\SkyrimVR.exe'",
    "call-operator": rf'& "{GAME}\sksevr_loader.exe"',
    "invoke-item": rf'Invoke-Item "{GAME}\SkyrimVR.exe"',
    "steamvr-startup": r'& "C:\Program Files (x86)\Steam\steamapps\common\SteamVR\bin\win64\vrstartup.exe"',
    "after-cd": rf'cd "{GAME}" && ./sksevr_loader.exe',
    "if-then": "if true; then SkyrimVR.exe; fi",
    "timeout-prefix": "timeout 5 SkyrimSE.exe",
    "se-loader": "skse64_loader.exe",
    "bash-c": 'bash -lc "./sksevr_loader.exe"',
    "pwsh-command": "pwsh -NoProfile -Command \"Start-Process 'SkyrimVR.exe'\"",
    "ps-assigned-start": rf'$p = Start-Process -PassThru "{GAME}\sksevr_loader.exe"',
    "ps-if-else-start": rf'if (Get-Process SkyrimVR -EA 0) {{ "running" }} else {{ Start-Process "{GAME}\sksevr_loader.exe" }}',
}

DATA = {
    "braced-var-hash": "sha256sum ${GAME}/SkyrimVR.exe",
    "braced-var-ls": "ls -la ${G}/sksevr_loader.exe",
    "braced-var-copy": "cp ${GAME}/skse64_loader.exe /tmp/",
    "ps-braced-env": r"Get-FileHash ${env:G}\SkyrimVR.exe",
    "braced-default": "sha256sum ${GAME:-/games/skyrim}/SkyrimVR.exe",
    "braced-pair": "ls ${A}${B}/sksevr_loader.exe",
    "braced-substitute": "echo ${P//x/y}/SkyrimVR.exe",
    "escaped-dollar-brace": r"echo \${GAME}/SkyrimVR.exe",
    "substitution-reads": "h=$(sha256sum ${GAME}/SkyrimVR.exe)",
    "quoted-substitution-reads": 'echo "$(tasklist | grep SkyrimVR)"',
    "hash-of-pwd-substitution": 'sha256sum "$(pwd)/SkyrimVR.exe"',
    "ps-hash-of-location": r'Get-FileHash "$(Get-Location)\SkyrimVR.exe"',
    "backtick-pwd-hash": 'sha256sum `pwd`/SkyrimVR.exe',
    "backtick-date-echo": 'echo `date` SkyrimVR.exe',
    "copy-from-pwd": 'cp "$(pwd)/sksevr_loader.exe" bak/',
    "ps-env-in-substitution": r'Get-FileHash "$($env:G)\SkyrimVR.exe"',
    "single-quoted-text": "echo '$(./sksevr_loader.exe)'",
    "tasklist": 'tasklist /FI "IMAGENAME eq SkyrimVR.exe" /NH',
    "get-process": "Get-Process SkyrimVR -ErrorAction SilentlyContinue",
    "kill": "taskkill /IM SkyrimVR.exe /F",
    "hash": rf'sha256sum "{GAME}/SkyrimVR.exe"',
    "copy": rf'cp "{GAME}/sksevr_loader.exe" /tmp/backup.exe',
    "test-path": rf'Test-Path "{GAME}\sksevr_loader.exe"',
    "grep": "grep -rn sksevr_loader tools/",
    "echo": "echo SkyrimVR.exe is the game",
    "git": "git log -S vrstartup.exe",
    "python-runs-queue": "python tools/vr-headless.py run --desktop background --owner a --queue",
    "bash-queue": "bash tools/vr-headless.sh run --desktop background --owner a --queue --test-file C:/x.yaml",
    "steam-store-page": "start https://store.steampowered.com/app/611670",
    "other-app": "start steam://rungameid/392160",
    "python-script": "python runner.py --game SkyrimVR.exe",
    "ls-dir": rf'ls "{GAME}"',
    "folder-named-vrserver": "cd C:/work/vrserver-notes && ls",
    "bash-c-read": 'bash -lc "tasklist | grep -i skyrimvr.exe"',
    "ps-assigned-read": "$p=Get-Process SkyrimVR -ErrorAction SilentlyContinue; if($p){ $p.Id }",
    "ps-assigned-string": '$v="$env:APPDATA\\Vortex\\skyrimvr"; Get-ChildItem $v',
    "quoted-path-assignment": 'S="C:/scratch/SkyrimVR Devkit/SkyrimVR Devkit.ahk"; wc -l "$S"',
    "python-c-escaped": 'python -c "import json; print(\\"SkyrimVR\\")"',
    "heredoc-body": "cat > notes.txt <<'EOF'\nStart-Process steam://rungameid/250820\nSkyrimVR.exe\nEOF",
    "echo-steam-link": "echo steam://rungameid/611670",
    "echo-galaxy-line": 'echo "GalaxyClient.exe /command=runGame /gameId=1711230643"',
    "galaxy-other-game": "GalaxyClient.exe /command=runGame /gameId=1207658924",
    "galaxy-library-page-only": "GalaxyClient.exe /command=launch /gameId=1711230643",
    "galaxy-id-prefix-of-another": "GalaxyClient.exe /command=runGame /gameId=17112306439",
    "epic-other-app": 'start "" "com.epicgames.launcher://apps/Guppy?action=launch&silent=true"',
    "epic-store-link": "start com.epicgames.launcher://apps/ac82db5035584c7f8a2c548d98c86b2c?action=show",
    "grep-epic-id": "grep -rn ac82db5035584c7f8a2c548d98c86b2c?action=launch notes/",
    "pwsh-string-expression": "powershell -NoProfile -Command \"'SkyrimVR remaining: ' + (@(Get-Process SkyrimVR).Count)\"",
}


def req(command, kind="shell"):
    return SimpleNamespace(kind=kind, command=command)


@pytest.mark.parametrize("name", sorted(STARTS))
def test_a_command_that_starts_the_game_is_found(name):
    assert queue_launch.finding(req(STARTS[name])), name


@pytest.mark.parametrize("name", sorted(DATA))
def test_a_command_that_only_names_the_game_is_not(name):
    assert queue_launch.finding(req(DATA[name])) == "", name


def test_only_shell_commands_are_judged():
    assert queue_launch.finding(req("SkyrimVR.exe", kind="write")) == ""
    assert queue_launch.finding(req("")) == ""


@pytest.fixture()
def game(tmp_path):
    g = tmp_path / "Game"
    (g / "Data").mkdir(parents=True)
    (g / "SkyrimVR.exe").write_bytes(b"e")
    return g


def _codex(game, command):
    g = game.as_posix()
    request = codex.to_request(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "shell", "cwd": g,
                                           "tool_input": {"command": ["bash", "-lc", command]}}), sys.platform)
    audit = Audit(g)
    v = engine.pre_tool(request, g, lambda: paths.roots(g, "", {}), audit)
    return v, {rid for rid, _ in audit.fired}


def test_the_engine_refuses_a_start_and_names_the_queue(game):
    v, fired = _codex(game, "./sksevr_loader.exe")
    assert v.decision == "deny" and "S-LAUNCH-OUTSIDE-QUEUE" in fired
    assert "vr-headless.py run" in v.reason and "--queue" in v.reason
    assert "skyrim-launch.py run --owner NAME --queue" in v.reason      # SE/AE: a route that works (user, 2026-12-09)
    assert v.code.endswith("S-LAUNCH-OUTSIDE-QUEUE")


def test_the_engine_lets_a_read_through(game):
    v, fired = _codex(game, 'tasklist /FI "IMAGENAME eq SkyrimVR.exe"')
    assert "S-LAUNCH-OUTSIDE-QUEUE" not in fired


def test_a_broken_detector_allows_and_says_so(game, monkeypatch):
    def boom(_req):
        raise RuntimeError("detector broke")
    monkeypatch.setattr(queue_launch, "finding", boom)
    audit = Audit(game.as_posix())
    v = engine._outside_queue(SimpleNamespace(kind="shell", command="SkyrimVR.exe"), audit)
    assert v is None
    assert "FAILED: the launch-outside-queue check raised RuntimeError" in audit.path.read_text(encoding="utf-8")


def test_claude_code_refuses_a_start_through_its_own_hook(tmp_path):
    """The real Claude Code hook wrapper (protect-bash.sh -> skyguard), not only the engine call."""
    from test_detached_launch import _claude
    decision, reason = _claude(tmp_path, "protect-bash.sh",
                               {"tool_name": "PowerShell",
                                "tool_input": {"command": 'Start-Process "steam://rungameid/250820"'}})
    assert decision == "deny" and "--queue" in reason
    decision, _ = _claude(tmp_path, "protect-bash.sh",
                          {"tool_name": "Bash", "tool_input": {"command": 'tasklist | grep -i "SkyrimVR|vrserver"'}})
    assert decision != "deny"


def test_a_powershell_backtick_is_an_escape_not_a_substitution():
    """Round 3: in PowerShell `n is a newline escape, not a command substitution."""
    req = SimpleNamespace(kind="shell", shell="powershell", command='Write-Output "hash:`n$G' + chr(92) + 'SkyrimVR.exe"')
    assert queue_launch.finding(req) == ""
    bash = SimpleNamespace(kind="shell", shell="bash", command="echo `./sksevr_loader.exe`")
    assert queue_launch.finding(bash)
