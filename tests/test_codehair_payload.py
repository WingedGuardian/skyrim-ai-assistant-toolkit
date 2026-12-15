"""The release verifier must reject changed, missing and extra vendored CodeHair bytes, and a broken lock."""
import importlib.util
import json
import shutil

import pytest

from conftest import REPO


def check(root):
    spec = importlib.util.spec_from_file_location("codehair_payload_check", REPO / "tools/check-release-payload.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [problem for _label, problem in module.check_codehair(root) if problem]


@pytest.fixture
def payload(tmp_path):
    (tmp_path / "tools/vendor").mkdir(parents=True)
    shutil.copytree(REPO / "tools/vendor/codehair", tmp_path / "tools/vendor/codehair",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(REPO / "tools/codehair.lock.json", tmp_path / "tools/codehair.lock.json")
    assert not check(tmp_path), "control: the exact vendored copy must verify"
    return tmp_path


def test_changed_vendored_bytes_refuse(payload):
    f = payload / "tools/vendor/codehair/codehair/checks/secrets.py"
    f.write_bytes(f.read_bytes() + b"\n# changed\n")
    assert check(payload)


def test_missing_vendored_file_refuses(payload):
    (payload / "tools/vendor/codehair/LICENSE").unlink()
    assert check(payload)


def test_extra_vendored_file_refuses(payload):
    (payload / "tools/vendor/codehair/codehair/unowned.py").write_text("# unexpected")
    assert check(payload)


def test_a_lock_without_a_revision_refuses(payload):
    lock = payload / "tools/codehair.lock.json"
    data = json.loads(lock.read_text(encoding="ascii"))
    data["revision"] = "main"
    lock.write_text(json.dumps(data), encoding="ascii")
    assert check(payload)


def test_an_unexplained_patch_refuses(payload):
    lock = payload / "tools/codehair.lock.json"
    data = json.loads(lock.read_text(encoding="ascii"))
    data["patched"][0]["why"] = ""
    lock.write_text(json.dumps(data), encoding="ascii")
    assert check(payload)


def test_bytecode_beside_the_vendored_code_is_not_an_extra_file(payload):
    """Verifying an extracted release runs its tools, and Python may leave __pycache__ there: not a vendored file."""
    cache = payload / "tools/vendor/codehair/codehair/__pycache__"
    cache.mkdir()
    (cache / "cli.cpython-310.pyc").write_bytes(b"\0")
    assert not check(payload)


@pytest.mark.parametrize("damage", ["stale", "absent"])
def test_a_patch_reason_not_written_for_the_shipped_bytes_refuses(payload, damage):
    lock = payload / "tools/codehair.lock.json"
    data = json.loads(lock.read_text(encoding="ascii"))
    if damage == "stale":
        data["patched"][0]["sha256"] = "0" * 64
    else:
        del data["patched"][0]["sha256"]
    lock.write_text(json.dumps(data), encoding="ascii")
    assert check(payload)
