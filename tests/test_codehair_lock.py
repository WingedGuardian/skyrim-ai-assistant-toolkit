"""scripts/codehair-lock.py (maintainer-only): every local difference from upstream CodeHair carries a reason written
for THAT version of the file, and the lock is made only from a clean upstream checkout at the stated revision."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO

QUIET = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, **QUIET).stdout


@pytest.fixture()
def kit(tmp_path):
    """A toolkit copy holding only what the generator reads, and an upstream git checkout that differs from the
    vendored copy in one file."""
    root = tmp_path / "kit"
    (root / "scripts").mkdir(parents=True)
    (root / "tools" / "vendor").mkdir(parents=True)
    shutil.copy2(REPO / "scripts" / "codehair-lock.py", root / "scripts" / "codehair-lock.py")
    vendor = root / "tools" / "vendor" / "codehair"
    (vendor / "codehair").mkdir(parents=True)
    (vendor / "codehair" / "cli.py").write_text("print('patched')\n", encoding="utf-8")
    (vendor / "LICENSE").write_text("MIT\n", encoding="utf-8")
    up = tmp_path / "upstream"
    (up / "codehair").mkdir(parents=True)
    (up / "codehair" / "cli.py").write_text("print('upstream')\n", encoding="utf-8")
    (up / "LICENSE").write_text("MIT\n", encoding="utf-8")
    _git(up.parent, "init", "-q", str(up))
    _git(up, "-c", "core.autocrlf=false", "add", "-A")
    _git(up, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "upstream")
    rev = _git(up, "rev-parse", "HEAD").strip()
    lock = {"v": 1, "project": "codehair", "revision": rev, "version": "0.0.1", "files": {},
            "patched": [{"path": "tools/vendor/codehair/codehair/cli.py", "why": "fix 1"}]}
    (root / "tools" / "codehair.lock.json").write_text(json.dumps(lock), encoding="ascii")
    return root, up, rev


def _lock(root, up, rev):
    return subprocess.run([sys.executable, "-B", str(root / "scripts" / "codehair-lock.py"), str(up), rev, "0.0.1"],
                          capture_output=True, text=True, timeout=60, **QUIET)


def test_a_reason_is_kept_with_the_hash_it_was_written_for(kit):
    root, up, rev = kit
    r = _lock(root, up, rev)
    assert r.returncode == 0, r.stdout + r.stderr
    entry, = json.loads((root / "tools" / "codehair.lock.json").read_text(encoding="ascii"))["patched"]
    assert entry["why"] == "fix 1"
    assert entry["sha256"] == json.loads((root / "tools" / "codehair.lock.json").read_text(encoding="ascii"))[
        "files"]["tools/vendor/codehair/codehair/cli.py"]


def test_a_patched_file_edited_again_needs_its_reason_rewritten(kit):
    root, up, rev = kit
    assert _lock(root, up, rev).returncode == 0
    (root / "tools/vendor/codehair/codehair/cli.py").write_text("print('patched twice')\n", encoding="utf-8")
    r = _lock(root, up, rev)
    assert r.returncode != 0 and "codehair/cli.py" in r.stdout + r.stderr, r.stdout + r.stderr


def test_the_upstream_checkout_must_be_at_the_stated_revision(kit):
    root, up, _rev = kit
    r = _lock(root, up, "0" * 40)
    assert r.returncode != 0 and "revision" in (r.stdout + r.stderr).lower(), r.stdout + r.stderr


@pytest.mark.parametrize("failure", ["rev-parse", "status"])
def test_failed_git_checks_leave_the_lock_untouched(kit, failure, monkeypatch, capsys):
    root, up, rev = kit
    lock = root / "tools/codehair.lock.json"
    before = lock.read_bytes()
    spec = importlib.util.spec_from_file_location("lock_generator", root / "scripts/codehair-lock.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)

    def git(cmd, **kwargs):
        # Even convincing partial output cannot establish provenance on a failed command.
        result = subprocess.CompletedProcess(cmd, int(failure in cmd), rev if "rev-parse" in cmd else "", "failed")
        if kwargs.get("check"):
            result.check_returncode()
        return result

    monkeypatch.setattr(generator.subprocess, "run", git)
    assert generator.main([str(up), rev, "0.0.1"]) == 1
    assert failure in capsys.readouterr().out
    assert lock.read_bytes() == before


def test_the_upstream_checkout_must_be_clean(kit):
    root, up, rev = kit
    (up / "LICENSE").write_text("edited\n", encoding="utf-8")
    r = _lock(root, up, rev)
    assert r.returncode != 0 and "local changes" in r.stdout + r.stderr, r.stdout + r.stderr
