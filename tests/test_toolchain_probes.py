import shutil
import subprocess
import sys

import pytest

from conftest import REPO

sys.path.insert(0, str(REPO / "tools"))
import toolchain_probes as probes


@pytest.mark.parametrize(("output", "code", "works"), [
    ("Caprica Papyrus Compiler v0.3.0\n", 1, True),
    ("Caprica loader failed\n", 0, False),
    ("Unrecognized option\n", 7, False),
])
def test_native_probe_requires_the_tools_banner(tmp_path, monkeypatch, capsys, output, code, works):
    def run(args, **kwargs):
        assert kwargs["creationflags"] == probes.NO_WINDOW
        assert kwargs["timeout"] == 15
        return subprocess.CompletedProcess(args, code, stdout=output, stderr="")

    monkeypatch.setattr(probes.subprocess, "run", run)
    assert probes.probe("Caprica", ["Caprica.exe", "--help"],
                        r"^Caprica Papyrus Compiler\s+v?\d.*", tmp_path) is works
    assert ("CANNOT START" in capsys.readouterr().out) is not works


def test_missing_and_unsupported_tools_have_distinct_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probes, "WINDOWS", False)
    monkeypatch.setattr(probes, "executable", lambda *args: None)
    monkeypatch.setattr(probes, "find_7zip", lambda: (None, "not installed"))
    monkeypatch.setattr(probes.importlib.util, "find_spec", lambda _: None)
    monkeypatch.delenv("SEVENZIP", raising=False)
    assert probes.probes(tmp_path)
    rows = capsys.readouterr().out
    assert "XEditLib / koffi       not supported (Windows tool)" in rows
    assert "PyFFI                  not installed (optional)" in rows


@pytest.mark.parametrize("xedit_binding", ["node_modules/xeditlib", "tools/xelib/xelib.js"])
def test_installed_bindings_use_read_only_commands(tmp_path, monkeypatch, xedit_binding):
    monkeypatch.setattr(probes, "WINDOWS", True)
    monkeypatch.setattr(probes, "executable", lambda *args: None)
    monkeypatch.setattr(probes, "find_7zip", lambda: (None, "not installed"))
    monkeypatch.setattr(probes.importlib.util, "find_spec", lambda _: object())
    monkeypatch.delenv("SEVENZIP", raising=False)
    binding = tmp_path / xedit_binding
    if binding.suffix == ".js":
        binding.parent.mkdir(parents=True)
        binding.touch()
    else:
        binding.mkdir(parents=True)
    (tmp_path / "tools/pynifly/io_scene_nifly").mkdir(parents=True)
    calls = {}

    def record(label, command, expectation, root):
        assert root == tmp_path
        calls[label] = command
        return True

    monkeypatch.setattr(probes, "probe", record)
    assert probes.probes(tmp_path)
    assert calls["XEditLib / koffi"][1].endswith("probe-binding.js")
    assert "from pyn import pynifly" in calls["PyNifly"][-2]
    assert "time.clock = time.perf_counter" in calls["PyFFI"][-1]


def test_binding_probe_uses_installed_local_fallback(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is unavailable")
    binding = tmp_path / "tools/xelib/xelib.js"
    binding.parent.mkdir(parents=True)
    binding.write_text("require('koffi'); exports.init = () => { throw Error('must not initialize'); };\n",
                       encoding="utf-8")
    npm = tmp_path / "node_modules/xeditlib/index.js"
    npm.parent.mkdir(parents=True)
    npm.write_text("throw Error('bad npm binding');\n", encoding="utf-8")
    koffi = tmp_path / "node_modules/koffi/index.js"
    koffi.parent.mkdir()
    koffi.write_text("module.exports = {};\n", encoding="utf-8")
    probe = REPO / "tools/xelib/probe-binding.js"
    result = subprocess.run([node, str(probe), str(tmp_path)], capture_output=True, text=True, timeout=15,
                            creationflags=probes.NO_WINDOW)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "XEditLib / koffi ready"


def test_broken_explicit_sevenzip_is_not_treated_as_optional(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probes, "WINDOWS", False)
    monkeypatch.setattr(probes, "executable", lambda *args: None)
    monkeypatch.setattr(probes, "find_7zip", lambda: (None, "configured executable is missing"))
    monkeypatch.setattr(probes.importlib.util, "find_spec", lambda _: None)
    monkeypatch.setenv("SEVENZIP", str(tmp_path / "missing-7z"))
    assert not probes.probes(tmp_path)
    assert "configured executable is missing" in capsys.readouterr().out
