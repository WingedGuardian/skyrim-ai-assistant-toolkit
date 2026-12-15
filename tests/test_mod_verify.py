"""tools/mod-verify.py: the toolkit's way to run the vendored CodeHair (tools/vendor/codehair) on a mod package.

What the wrapper adds over `python -m codehair`, each pinned here:
  - it runs only the vendored copy the lock describes (tools/codehair.lock.json): an edited, missing or added file
    is refused, so a report always comes from the reviewed checker;
  - a package (or --out) in or under a folder named Data is refused: a plugin there makes the Papyrus finder read
    the whole folder and extract every archive's scripts;
  - verify and scan keep every report, cache and temp file inside --out, and nothing is written beside the checker;
  - verify needs the runtime the mod is built for (--target se|ae|vr|le) unless a codehair.json is given: CodeHair
    itself would silently check against SE;
  - the child runs isolated (-I, no PYTHONPATH) and, on Windows, with no console window;
  - the exit code is CodeHair's own.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO

MV = REPO / "tools" / "mod-verify.py"


def _run(script, *args, env=None, cwd=None):
    return subprocess.run([sys.executable, "-B", str(script), *[str(a) for a in args]], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=180, env=env, cwd=cwd)


def _pkg(tmp_path, where="pkg"):
    pkg = tmp_path / where
    pkg.mkdir(parents=True)
    (pkg / "README.txt").write_text("hello\n", encoding="utf-8")
    return pkg


def _kit(tmp_path):
    """The wrapper, its lock and the vendored checker, copied: a toolkit we may break."""
    kit = tmp_path / "kit"
    (kit / "tools").mkdir(parents=True)
    shutil.copy2(MV, kit / "tools" / "mod-verify.py")
    shutil.copy2(REPO / "tools" / "codehair.lock.json", kit / "tools" / "codehair.lock.json")
    shutil.copytree(REPO / "tools" / "vendor" / "codehair", kit / "tools" / "vendor" / "codehair",
                    ignore=shutil.ignore_patterns("__pycache__"))
    return kit


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def _load(script):
    spec = importlib.util.spec_from_file_location("mod_verify_under_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakePopen:
    """Records how the child would be started; prints one line and exits with `rc`."""
    calls = []
    rc = 0

    def __init__(self, cmd, **kw):
        type(self).calls.append((cmd, kw))
        self.stdout = io.BytesIO(b"RESULT: fake\n")
        self.returncode = None

    def wait(self, timeout=None):
        self.returncode = type(self).rc
        return self.returncode


@pytest.fixture()
def fake(monkeypatch):
    mod = _load(MV)
    _FakePopen.calls, _FakePopen.rc = [], 0
    monkeypatch.setattr(mod.subprocess, "Popen", _FakePopen)
    return mod


# ---------------------------------------------------------------- the real checker, end to end

@pytest.mark.parametrize("fail_on,rc", [("none", 0), ("minor", 1)])
def test_a_package_verifies_and_the_exit_code_is_codehairs(tmp_path, fail_on, rc):
    pkg, out = _pkg(tmp_path), tmp_path / "out"
    r = _run(MV, "verify", pkg, "--out", out, "--target", "se", "--fail-on", fail_on)
    assert r.returncode == rc, r.stdout + r.stderr
    assert "RESULT" in r.stdout and "CH-PKG-009" in r.stdout, r.stdout + r.stderr
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert "CH-PKG-009" in json.dumps(report)
    assert (out / "report.md").is_file()


def test_nothing_is_written_beside_the_vendored_checker(tmp_path):
    kit = _kit(tmp_path)
    before = _files(kit / "tools" / "vendor")
    r = _run(kit / "tools" / "mod-verify.py", "verify", _pkg(tmp_path), "--out", tmp_path / "out", "--target", "vr")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _files(kit / "tools" / "vendor") == before


def test_manifest_and_scan_pass_through(tmp_path):
    pkg = _pkg(tmp_path)
    r = _run(MV, "manifest", pkg, "-o", tmp_path / "m.json", "--version", "1.0.0")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "README.txt" in (tmp_path / "m.json").read_text(encoding="utf-8")
    r = _run(MV, "scan", pkg, "--out", tmp_path / "sc")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "sc" / "report.json").is_file()


def test_a_codehair_planted_on_pythonpath_is_not_run(tmp_path):
    evil = tmp_path / "evil" / "codehair"
    evil.mkdir(parents=True)
    marker = tmp_path / "planted-ran"
    (evil / "__init__.py").write_text("", encoding="utf-8")
    (evil / "__main__.py").write_text("open({!r}, 'w').close()\n".format(str(marker)), encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(tmp_path / "evil"))
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "out", "--target", "se", env=env,
             cwd=str(tmp_path / "evil"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not marker.exists()
    assert (tmp_path / "out" / "report.json").is_file()


# ---------------------------------------------------------------- refusals (exit 2, CodeHair never starts)

@pytest.mark.parametrize("where", ["Data/pkg", "data", "game/DATA/sub/pkg"])
def test_a_package_in_a_data_folder_is_refused(tmp_path, where):
    pkg = _pkg(tmp_path, where)
    r = _run(MV, "verify", pkg, "--out", tmp_path / "out", "--target", "se")
    assert r.returncode == 2 and "folder named Data" in r.stderr, r.stdout + r.stderr
    assert not (tmp_path / "out" / "report.json").exists()


def test_an_out_folder_in_data_is_refused(tmp_path):
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "Data" / "reports", "--target", "se")
    assert r.returncode == 2 and "folder named Data" in r.stderr, r.stdout + r.stderr
    assert not (tmp_path / "Data").exists()


@pytest.mark.parametrize("cmd", ["verify", "scan"])
def test_verify_and_scan_need_out(tmp_path, cmd):
    r = _run(MV, cmd, _pkg(tmp_path), "--target", "se")
    assert r.returncode == 2 and "--out" in r.stderr, r.stdout + r.stderr


def test_verify_needs_the_target_runtime(tmp_path):
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "out")
    assert r.returncode == 2, r.stdout + r.stderr
    assert all(t in r.stderr for t in ("se", "ae", "vr", "--target")), r.stderr
    assert not (tmp_path / "out" / "report.json").exists()


def test_a_missing_package_is_refused(tmp_path):
    r = _run(MV, "verify", tmp_path / "nope", "--out", tmp_path / "out", "--target", "se")
    assert r.returncode == 2 and "does not exist" in r.stderr, r.stdout + r.stderr


@pytest.mark.parametrize("argv", [[], ["frobnicate", "x"], ["papyrus", "x"]])
def test_an_unknown_command_is_usage(argv):
    r = _run(MV, *argv)
    assert r.returncode == 2 and "mod-verify: usage:" in r.stderr, r.stdout + r.stderr


def _break(kit, how):
    vendor = kit / "tools" / "vendor" / "codehair"
    if how == "edited":
        with open(vendor / "codehair" / "rules.py", "ab") as f:
            f.write(b"\n# edited\n")
        return "codehair/rules.py"
    if how == "added":
        (vendor / "codehair" / "checks" / "extra.py").write_text("X = 1\n", encoding="utf-8")
        return "codehair/checks/extra.py"
    if how == "missing":
        (vendor / "codehair" / "report.py").unlink()
        return "codehair/report.py"
    (kit / "tools" / "codehair.lock.json").unlink()
    return "codehair.lock.json"


@pytest.mark.parametrize("how", ["edited", "added", "missing", "no-lock"])
def test_a_vendored_checker_that_differs_from_the_lock_is_refused(tmp_path, how):
    kit = _kit(tmp_path)
    named = _break(kit, how)
    r = _run(kit / "tools" / "mod-verify.py", "verify", _pkg(tmp_path), "--out", tmp_path / "out", "--target", "se")
    assert r.returncode == 2 and named in r.stderr, r.stdout + r.stderr
    assert not (tmp_path / "out" / "report.json").exists()


def test_bytecode_beside_the_checker_is_not_an_added_file(tmp_path):
    kit = _kit(tmp_path)
    cache = kit / "tools" / "vendor" / "codehair" / "codehair" / "__pycache__"
    cache.mkdir()
    (cache / "cli.cpython-310.pyc").write_bytes(b"\0")
    r = _run(kit / "tools" / "mod-verify.py", "verify", _pkg(tmp_path), "--out", tmp_path / "out", "--target", "se")
    assert r.returncode == 0, r.stdout + r.stderr


# ---------------------------------------------------------------- how the child is started (in process)

def test_temp_and_the_finder_cache_stay_inside_out(fake, tmp_path):
    out = tmp_path / "out"
    assert fake.main(["verify", str(_pkg(tmp_path)), "--out", str(out), "--target", "se"]) == 0
    (_cmd, kw), = _FakePopen.calls
    env = kw["env"]
    for key in ("TEMP", "TMP", "MOD_ISSUE_FINDER_CACHE"):
        assert Path(env[key]).resolve().is_relative_to(out.resolve()), (key, env[key])
    assert "PYTHONPATH" not in env and "PYTHONHOME" not in env


def test_the_child_is_isolated_and_has_no_console_window(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    fake.main(["scan", str(_pkg(tmp_path)), "--out", str(tmp_path / "out")])
    (cmd, kw), = _FakePopen.calls
    assert cmd[0] == sys.executable and "-I" in cmd[1:3] and "-B" in cmd[1:3], cmd
    assert "PYTHONPATH" not in kw["env"], "a grandchild (the Papyrus finder) would still read it"
    assert kw["stdin"] == subprocess.DEVNULL and kw["stdout"] == subprocess.PIPE
    assert kw.get("creationflags", 0) == (0x08000000 if os.name == "nt" else 0)


def test_the_exit_code_and_output_are_passed_on(fake, tmp_path, capfdbinary):
    _FakePopen.rc = 3
    assert fake.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--target", "ae"]) == 3
    assert b"RESULT: fake" in capfdbinary.readouterr().out


def test_verify_defaults_and_explicit_values_win(fake, tmp_path):
    out = tmp_path / "out"
    fake.main(["verify", str(_pkg(tmp_path)), "--out", str(out), "--target", "vr", "--fail-on", "major",
               "--json", str(tmp_path / "mine.json")])
    (cmd, _kw), = _FakePopen.calls
    args = cmd[cmd.index("verify"):]
    assert args[args.index("--target") + 1] == "vr"
    assert args.count("--fail-on") == 1 and args[args.index("--fail-on") + 1] == "major"
    assert args.count("--json") == 1 and args[args.index("--json") + 1] == str(tmp_path / "mine.json")
    assert args[args.index("--markdown") + 1] == str(out.resolve() / "report.md")
    assert "--strict" in args


def test_fail_on_defaults_to_none(fake, tmp_path):
    fake.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--target", "se"])
    (cmd, _kw), = _FakePopen.calls
    assert cmd[cmd.index("--fail-on") + 1] == "none"


def test_a_config_may_carry_the_target(fake, tmp_path):
    cfg = tmp_path / "codehair.json"
    cfg.write_text('{"target": "vr"}', encoding="utf-8")
    assert fake.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--config", str(cfg)]) == 0
    (cmd, _kw), = _FakePopen.calls
    assert "--target" not in cmd and cmd[cmd.index("--config") + 1] == str(cfg)


@pytest.mark.parametrize("present", [True, False])
def test_the_toolkits_champollion_is_used_when_present(tmp_path, monkeypatch, present):
    kit = _kit(tmp_path)
    champ = kit / "tools" / "Champollion" / "Champollion.exe"
    if present:
        champ.parent.mkdir()
        champ.write_bytes(b"MZ")
    mod = _load(kit / "tools" / "mod-verify.py")
    _FakePopen.calls, _FakePopen.rc = [], 0
    monkeypatch.setattr(mod.subprocess, "Popen", _FakePopen)
    mod.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--target", "se"])
    (cmd, _kw), = _FakePopen.calls
    if present:
        assert Path(cmd[cmd.index("--champollion") + 1]) == champ
    else:
        assert "--champollion" not in cmd
