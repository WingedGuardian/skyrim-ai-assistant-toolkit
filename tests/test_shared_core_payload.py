"""Independent artifact verifier must reject incomplete, changed and extra core bytes."""
import importlib.util
import json
import shutil

import pytest

from conftest import REPO


def check(root):
    spec = importlib.util.spec_from_file_location("shared_payload_check", REPO / "tools/check-release-payload.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [problem for _label, problem in module.check_shared_core(root) if problem]


@pytest.fixture
def payload(tmp_path):
    (tmp_path / "tools").mkdir()
    shutil.copytree(REPO / "tools/modding_harness", tmp_path / "tools/modding_harness",
                    ignore=shutil.ignore_patterns("__pycache__"))   # bytecode from this run is not the payload
    shutil.copy2(REPO / "tools/modding-harness.lock.json", tmp_path / "tools/modding-harness.lock.json")
    assert not check(tmp_path), "control: the exact vendored source must verify"
    return tmp_path


def test_changed_core_bytes_refuse(payload):
    file = payload / "tools/modding_harness/preservation.py"
    file.write_bytes(file.read_bytes() + b"\n# changed\n")
    assert check(payload)


def test_missing_core_module_refuses(payload):
    (payload / "tools/modding_harness/approval.py").unlink()
    assert check(payload)


@pytest.mark.parametrize("name", ["background_desktop.py", "installation.py"])
def test_a_core_vendored_without_a_public_module_refuses(payload, name):
    """Lock and files agree, so only the checker's own list can tell that the module is missing."""
    lock = payload / "tools/modding-harness.lock.json"
    pinned = json.loads(lock.read_text(encoding="ascii"))
    del pinned["files"]["tools/modding_harness/" + name]
    lock.write_text(json.dumps(pinned), encoding="ascii")
    (payload / "tools/modding_harness" / name).unlink()
    assert check(payload) == ["shared-core public/runtime files missing from manifest"]


def test_extra_core_file_refuses(payload):
    (payload / "tools/modding_harness/unowned.py").write_text("# unexpected")
    assert check(payload)
