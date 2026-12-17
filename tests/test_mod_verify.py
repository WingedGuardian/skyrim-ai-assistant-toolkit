"""tools/mod-verify.py: the toolkit's way to run the vendored CodeHair (tools/vendor/codehair) on a mod package.

What the wrapper adds over `python -m codehair`, each pinned here:
  - it runs only the vendored copy the lock describes (tools/codehair.lock.json): an edited, missing or added file
    is refused, so a report always comes from the reviewed checker;
  - a package (or --out) in or under a folder named Data is refused: a plugin there makes the Papyrus finder read
    the whole folder and extract every archive's scripts;
  - verify and scan put default reports, caches and temp files in --out, and nothing is written beside the checker;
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
import zipfile
from pathlib import Path, PureWindowsPath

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

    write_report = True

    def __init__(self, cmd, **kw):
        type(self).calls.append((cmd, kw))
        self.stdout = io.BytesIO(b"RESULT: fake\n")
        self.returncode = None
        if type(self).write_report and "--json" in cmd:
            Path(cmd[cmd.index("--json") + 1]).parent.mkdir(parents=True, exist_ok=True)
            Path(cmd[cmd.index("--json") + 1]).write_text("{}", encoding="utf-8")

    def wait(self, timeout=None):
        self.returncode = type(self).rc
        return self.returncode

    def poll(self):
        return self.returncode


@pytest.fixture()
def fake(monkeypatch):
    mod = _load(MV)
    _FakePopen.calls, _FakePopen.rc, _FakePopen.write_report = [], 0, True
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


def _scripted_pkg(tmp_path):
    """CodeHair's own clean fixture: a plugin, a .pex and its .psc, so the Papyrus finder and CH-SCR-004 both run."""
    sys.path.insert(0, str(REPO / "tools" / "vendor" / "codehair"))
    try:
        from bench import fixtures
    finally:
        sys.path.pop(0)
    return Path(fixtures.build_clean(str(tmp_path / "scripted")))


def test_nothing_is_written_beside_the_vendored_checker(tmp_path):
    kit = _kit(tmp_path)
    before = _files(kit / "tools" / "vendor")
    r = _run(kit / "tools" / "mod-verify.py", "verify", _scripted_pkg(tmp_path), "--out", tmp_path / "out",
             "--target", "vr")
    assert r.returncode in (0, 3), r.stdout + r.stderr         # 3: --strict, no Champollion here
    assert (tmp_path / "out" / "report.json").is_file()
    assert _files(kit / "tools" / "vendor") == before


def test_parser_does_not_write_bytecode(tmp_path):
    kit = _kit(tmp_path)
    before = _files(kit)
    # Ignore the test harness's PYTHONDONTWRITEBYTECODE, as in a normal Python invocation.
    r = subprocess.run([sys.executable, "-I", str(kit / "tools/mod-verify.py"), "rules"],
                       capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 0, r.stderr
    assert _files(kit) == before


def test_parser_ignores_bytecode_beside_verified_sources(tmp_path):
    import py_compile

    kit = _kit(tmp_path)
    cli = kit / "tools/vendor/codehair/codehair/cli.py"
    old = tmp_path / "old.py"
    old.write_text("raise AssertionError('stale parser')", encoding="utf-8")
    cache = importlib.util.cache_from_source(str(cli))
    py_compile.compile(str(old), cfile=cache, doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    r = _run(kit / "tools/mod-verify.py", "rules")
    assert r.returncode == 0, r.stderr


def test_command_help_succeeds(tmp_path):
    r = _run(MV, "rules", "--help", cwd=tmp_path)
    assert r.returncode == 0 and "usage:" in r.stdout, r.stdout + r.stderr


def test_rules_cannot_write_into_data(tmp_path):
    target = tmp_path / "Data" / "rules.txt"
    target.parent.mkdir()
    r = _run(MV, "rules", "-o", target)
    assert r.returncode == 2 and not target.exists(), r.stderr


@pytest.mark.parametrize("flag", ["--js", "--markdown", "-o"])
def test_report_cannot_replace_package_content(tmp_path, flag):
    pkg = _pkg(tmp_path)
    target = pkg / "README.txt"
    before = target.read_bytes()
    args = ["manifest", pkg, flag, target] if flag == "-o" else [
        "scan", pkg, "--out", tmp_path / "out", flag + "=" + str(target)]
    r = _run(MV, *args)
    assert target.read_bytes() == before
    assert r.returncode == 2 and "package" in r.stderr and not (tmp_path / "out").exists(), r.stderr


def test_report_cannot_replace_zip(tmp_path):
    pkg = tmp_path / "package.zip"
    with zipfile.ZipFile(pkg, "w") as archive:
        archive.writestr("README.txt", "hello")
    before = pkg.read_bytes()
    r = _run(MV, "scan", pkg, "--out", tmp_path / "out", "--json", pkg)
    assert pkg.read_bytes() == before
    assert r.returncode == 2 and "package" in r.stderr, r.stderr


@pytest.mark.parametrize("name", ["report.json", "report.md", "tmp", "tmp/codehair-mif-cache"])
def test_redirected_default_destinations_are_checked(fake, tmp_path, monkeypatch, name):
    pkg, out = _pkg(tmp_path), tmp_path / "out"
    resolve = Path.resolve

    def redirected(path):
        if path != out / name:
            return resolve(path)
        return pkg / "README.txt" if name.startswith("report.") else tmp_path / "redirected"

    monkeypatch.setattr(Path, "resolve", redirected)
    assert fake.main(["scan", str(pkg), "--out", str(out)]) == 2
    assert not _FakePopen.calls and not out.exists()


@pytest.mark.parametrize("path", ["tmp", "tmp/codehair-mif-cache", "tmp/codehair-mif-cache/bsa"])
def test_package_cannot_be_in_the_temporary_directory(fake, tmp_path, capsys, path):
    out = tmp_path / "out"
    pkg = _pkg(out, path)

    assert fake.main(["verify", str(pkg), "--target", "se", "--out", str(out)]) == 2
    assert "is in the temporary directory" in capsys.readouterr().err
    assert not _FakePopen.calls
    assert sorted(p.name for p in pkg.iterdir()) == ["README.txt"]


def test_reports_cannot_overwrite_each_other(fake, tmp_path):
    out = tmp_path / "out"
    assert fake.main(["scan", str(_pkg(tmp_path)), "--out", str(out), "--markdown", str(out / "report.json")]) == 2
    assert not _FakePopen.calls


def test_json_to_stdout_needs_no_file(tmp_path):
    r = _run(MV, "scan", _pkg(tmp_path), "--out", tmp_path / "out", "--json", "-", cwd=tmp_path)
    assert r.returncode == 0 and "findings" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "-").exists()


def test_manifest_and_scan_pass_through(tmp_path):
    pkg = _pkg(tmp_path)
    r = _run(MV, "manifest", pkg, "-o", tmp_path / "m.json", "--version", "1.0.0")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "README.txt" in (tmp_path / "m.json").read_text(encoding="utf-8")
    r = _run(MV, "scan", pkg, "--out", tmp_path / "sc")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "sc" / "report.json").is_file()


def test_modules_planted_in_the_current_folder_or_on_pythonpath_are_not_run_by_the_child(tmp_path):
    """The child CodeHair runs in, started from a hostile folder with a hostile PYTHONPATH put back into its
    environment: -I keeps both off its path. (The wrapper's own interpreter is the caller's: no script can protect
    the process that is starting it.)"""
    evil = tmp_path / "evil"
    evil.mkdir()
    marker = tmp_path / "planted-ran"
    for name in ("runpy.py", "json.py"):
        (evil / name).write_text("open({!r}, 'w').close()\nraise SystemExit(9)\n".format(str(marker)),
                                 encoding="utf-8")
    mod = _load(MV)
    cmd, env = mod.build(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--target", "se"])
    r = subprocess.run(cmd, env=dict(env, PYTHONPATH=str(evil)), cwd=str(evil), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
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
    # The error names --out even when report paths are disabled and the scratch paths would also be refused.
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "Data" / "reports", "--target", "se",
             "--json", "-", "--markdown", "-")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "--out " in r.stderr and "folder named Data" in r.stderr, r.stderr
    assert not (tmp_path / "Data").exists()


@pytest.mark.parametrize("cmd", ["verify", "scan"])
def test_verify_and_scan_need_out(tmp_path, cmd):
    r = _run(MV, cmd, _pkg(tmp_path), *(["--target", "se"] if cmd == "verify" else []))
    assert r.returncode == 2 and "--out" in r.stderr, r.stdout + r.stderr


def test_verify_needs_the_target_runtime(tmp_path):
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "out")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "say which runtime" in r.stderr and all(t in r.stderr for t in ("se", "ae", "vr", "--target")), r.stderr
    assert not (tmp_path / "out").exists(), "a refused run leaves nothing behind"


@pytest.mark.parametrize("cfg", ['{}', '{"fail_on": "major"}', '{"target": "xbox"}'])
def test_a_config_that_does_not_name_a_valid_target_is_refused(tmp_path, cfg):
    (tmp_path / "codehair.json").write_text(cfg, encoding="utf-8")
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "out", "--config", tmp_path / "codehair.json")
    assert r.returncode == 2 and "target" in r.stderr and "mod-verify" in r.stderr, r.stdout + r.stderr
    assert not (tmp_path / "out").exists()


def test_a_package_name_outside_the_ansi_code_page_still_gets_its_report(tmp_path):
    pkg = _pkg(tmp_path, "pakiet-\u0141\u00f3d\u017a-\u041c\u043e\u0434")      # Polish + Cyrillic: not in cp1252
    r = _run(MV, "verify", pkg, "--out", tmp_path / "out", "--target", "se")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "out" / "report.json").is_file()


@pytest.mark.parametrize("flag", ["--json", "--markdown"])
def test_a_report_path_in_data_is_refused(tmp_path, flag):
    r = _run(MV, "verify", _pkg(tmp_path), "--out", tmp_path / "out", "--target", "se", flag,
             tmp_path / "Data" / "r.txt")
    assert r.returncode == 2 and "folder named Data" in r.stderr, r.stdout + r.stderr
    assert not (tmp_path / "Data").exists()


def test_a_manifest_into_data_is_refused(tmp_path):
    r = _run(MV, "manifest", _pkg(tmp_path), "-o", tmp_path / "data" / "m.json")
    assert r.returncode == 2 and "folder named Data" in r.stderr, r.stdout + r.stderr


@pytest.mark.parametrize("inside", ["", "reports"])
def test_an_out_folder_inside_the_package_is_refused(tmp_path, inside):
    pkg = _pkg(tmp_path)
    r = _run(MV, "verify", pkg, "--out", pkg / inside if inside else pkg, "--target", "se")
    assert r.returncode == 2 and "package" in r.stderr, r.stdout + r.stderr


@pytest.mark.parametrize("layout", [("SkyrimSE.exe",), ("SkyrimVR.exe",), ("Data/Skyrim.esm",), ("Skyrim.esm",)])
def test_a_game_install_is_refused(tmp_path, layout):
    game = tmp_path / "Skyrim Special Edition"
    for rel in layout:
        (game / rel).parent.mkdir(parents=True, exist_ok=True)
        (game / rel).write_bytes(b"x")
    r = _run(MV, "verify", game, "--out", tmp_path / "out", "--target", "se")
    assert r.returncode == 2 and "game" in r.stderr, r.stdout + r.stderr


def test_a_relative_package_inside_a_data_folder_is_refused(tmp_path, monkeypatch):
    data = tmp_path / "Data"
    _pkg(data)
    monkeypatch.chdir(data)
    assert _load(MV).under_data(Path("pkg")) == data.resolve()
    r = _run(MV, "verify", "pkg", "--out", tmp_path / "out", "--target", "se", cwd=str(data))
    assert r.returncode == 2 and "folder named Data" in r.stderr, r.stdout + r.stderr


def test_a_network_share_named_data_counts_as_a_data_folder(fake):
    # Exercise the Windows path grammar on every host without contacting a network share.
    root = PureWindowsPath(r"\\pc\DaTa")
    assert fake.data_ancestor(root) == root
    assert fake.data_ancestor(root / "mods" / "x.zip") == root
    assert fake.data_ancestor(PureWindowsPath(r"\\pc\Mods\x.zip")) is None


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
    for key in ("TEMP", "TMP", "TMPDIR"):
        assert Path(env[key]).resolve().is_relative_to(out.resolve()), (key, env[key])
    assert "PYTHONPATH" not in env and "PYTHONHOME" not in env


def test_child_creation_flags_for_both_platforms(fake):
    assert fake.child_creation_flags("nt") == 0x08000000
    assert fake.child_creation_flags("posix") == 0


def test_the_child_is_isolated_and_has_no_console_window(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    fake.main(["scan", str(_pkg(tmp_path)), "--out", str(tmp_path / "out")])
    (cmd, kw), = _FakePopen.calls
    assert cmd[0] == sys.executable and "-I" in cmd[1:3] and "-B" in cmd[1:3], cmd
    xopts = [cmd[i + 1] for i, a in enumerate(cmd[:cmd.index("-c")]) if a == "-X"]
    assert "utf8" in xopts, "-I ignores PYTHONIOENCODING; only -X utf8 keeps a non-ASCII report from crashing"
    prefix = next(o.split("=", 1)[1] for o in xopts if o.startswith("pycache_prefix="))
    assert not Path(prefix).resolve().is_relative_to((REPO / "tools" / "vendor").resolve()), prefix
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


def test_the_configs_own_gate_and_champollion_are_kept(fake, tmp_path, monkeypatch):
    toolkit_champ = tmp_path / "Champollion.exe"
    toolkit_champ.write_bytes(b"MZ")                     # the toolkit has one, and the config still wins
    monkeypatch.setattr(fake, "CHAMPOLLION", toolkit_champ)
    cfg = tmp_path / "codehair.json"
    cfg.write_text('{"target": "vr", "fail_on": "major", "champollion": "C:/tools/Champollion.exe"}',
                   encoding="utf-8")
    fake.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--config", str(cfg)])
    (cmd, _kw), = _FakePopen.calls
    assert "--fail-on" not in cmd and "--champollion" not in cmd, cmd


@pytest.mark.parametrize("given,key,value", [
    (["--fail-on=major"], "--fail-on", "major"), (["--fail", "major"], "--fail-on", "major"),
    (["--json=mine.json"], "--json", "mine.json"), (["--target=ae"], "--target", "ae"),
])
def test_equals_and_abbreviated_options_are_the_callers(fake, tmp_path, given, key, value):
    argv = ["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out")] + given
    if key != "--target":
        argv += ["--target", "se"]
    assert fake.main(argv) in (0, 4)
    (cmd, _kw), = _FakePopen.calls
    assert key not in cmd[cmd.index("verify"):] or cmd[cmd.index(key) + 1] == value, cmd
    assert any(a in (key + "=" + value, value) for a in cmd), cmd


def test_an_interrupted_run_stops_codehair(fake, tmp_path, monkeypatch):
    killed = []
    monkeypatch.setattr(fake, "_stop_tree", lambda proc: killed.append(proc))

    class Interrupted(_FakePopen):
        def __init__(self, cmd, **kw):
            super().__init__(cmd, **kw)
            self.stdout = mock_stdout = io.BytesIO()
            mock_stdout.readline = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
    monkeypatch.setattr(fake.subprocess, "Popen", Interrupted)
    with pytest.raises(KeyboardInterrupt):
        fake.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--target", "se"])
    assert len(killed) == 1


def test_previous_report_cannot_turn_a_crash_into_findings(fake, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "report.json").write_text("{}", encoding="utf-8")
    _FakePopen.rc, _FakePopen.write_report = 1, False
    assert fake.main(["scan", str(_pkg(tmp_path)), "--out", str(out)]) == 4


def test_a_crash_before_the_report_is_not_reported_as_findings(fake, tmp_path, capsys):
    _FakePopen.rc, _FakePopen.write_report = 1, False
    assert fake.main(["verify", str(_pkg(tmp_path)), "--out", str(tmp_path / "out"), "--target", "se"]) == 4
    assert "without writing its report" in capsys.readouterr().err


def test_an_unreadable_vendored_file_is_a_refusal_not_a_crash(fake, monkeypatch):
    real = Path.read_bytes

    def flaky(path):
        if path.name == "rules.py":
            raise PermissionError("locked")
        return real(path)
    monkeypatch.setattr(Path, "read_bytes", flaky)
    assert any("rules.py" in p for p in fake.vendor_problems())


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
