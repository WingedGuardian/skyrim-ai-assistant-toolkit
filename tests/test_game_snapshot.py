"""game_snapshot: capture through DevBench's read-only inspect, and a diff that matches list entries by id."""
import json
import subprocess
import sys

import pytest

from conftest import REPO
sys.path.insert(0, str(REPO / "tools"))
import game_snapshot as gs  # noqa: E402

MOCK = REPO / "tests" / "mock_devbench.py"


def snap(**kinds):
    return {"kinds": kinds}


def test_identical_snapshots_have_no_differences():
    a = snap(player={"level": 41, "perks": [{"formId": "0x1", "name": "Armsman"}]})
    assert gs.diff(a, json.loads(json.dumps(a))) == []


def test_reordered_list_entries_are_matched_by_id_not_position():
    a = snap(inventory=[{"formId": "0x1", "count": 1}, {"formId": "0x2", "count": 5}])
    b = snap(inventory=[{"formId": "0x2", "count": 5}, {"formId": "0x1", "count": 1}])
    assert gs.diff(a, b) == []


def test_added_removed_and_changed_entries_are_reported():
    a = snap(inventory=[{"formId": "0x1", "count": 1}, {"formId": "0x2", "count": 5}])
    b = snap(inventory=[{"formId": "0x2", "count": 4}, {"formId": "0x3", "count": 1}])
    kinds = {(k, p) for k, p, _, _ in gs.diff(a, b)}
    assert ("removed", "inventory[formId=0x1].count") in kinds
    assert ("added", "inventory[formId=0x3].count") in kinds
    assert ("changed", "inventory[formId=0x2].count") in kinds


def test_volatile_fields_are_ignored():
    assert gs.diff(snap(state={"frame": 1, "level": 3}), snap(state={"frame": 99, "level": 3})) == []


def test_capture_uses_only_inspect_and_refuses_without_a_loaded_save(tmp_path, monkeypatch):
    log = tmp_path / "requests.log"
    monkeypatch.setenv("MOCK_LOG", str(log))
    proc = subprocess.Popen([sys.executable, str(MOCK), "0", "running"], stdout=subprocess.PIPE, text=True)
    try:
        port = int(proc.stdout.readline().strip().split("=", 1)[1])
        out = tmp_path / "before.json"
        taken = gs.capture(out, "http://127.0.0.1:{}".format(port))
        assert set(taken["kinds"]) == set(gs.KINDS) and out.is_file()
    finally:
        proc.terminate(); proc.wait(timeout=10)
    paths = {line.split(" ", 1)[0] for line in log.read_text(encoding="utf-8").splitlines()}
    assert paths == {"/api/tool/inspect"}


def test_cli_exit_codes(tmp_path, capsys):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(snap(player={"level": 41})))
    b.write_text(json.dumps(snap(player={"level": 42})))
    assert gs.main(["diff", str(a), str(a)]) == 0
    assert gs.main(["diff", str(a), str(b)]) == 1
    assert "player.level" in capsys.readouterr().out
    assert gs.main(["diff", str(a)]) == 2


def _serve(mode):
    proc = subprocess.Popen([sys.executable, str(MOCK), "0", mode], stdout=subprocess.PIPE, text=True)
    return proc, "http://127.0.0.1:{}".format(int(proc.stdout.readline().strip().split("=", 1)[1]))


@pytest.mark.parametrize("mode,why", [("busy504", "HTTP 504"), ("notingame", "no save is loaded"),
                                      ("loading", "load was in progress")])
def test_a_busy_game_or_no_save_fails_the_capture_and_writes_nothing(mode, why, tmp_path):
    # review 2026-12-08: a 504 was stored as {"_error"}, so a before/after pair taken while busy diffed as equal
    proc, base = _serve(mode)
    try:
        with pytest.raises(gs.Incomplete, match=why):
            gs.capture(tmp_path / "s.json", base)
    finally:
        proc.terminate(); proc.wait(timeout=10)
    assert not (tmp_path / "s.json").exists()


def test_capture_records_the_game_it_read(tmp_path):
    proc, base = _serve("running")
    try:
        taken = gs.capture(tmp_path / "s.json", base)
    finally:
        proc.terminate(); proc.wait(timeout=10)
    assert taken["game"]["pid"] == 4242 and taken["game"]["exe"] == "SkyrimVR.exe"


def test_diff_refuses_a_snapshot_holding_a_failed_read(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(snap(inventory={"_error": "HTTP 504"})))
    b.write_text(json.dumps(snap(inventory={"_error": "HTTP 504"})))
    assert gs.main(["diff", str(a), str(b)]) == 2


def test_a_repeated_id_keeps_the_rest_of_the_list_matched_by_id():
    a = snap(inventory=[{"formId": "0x1", "count": 1}, {"formId": "0x1", "count": 2}, {"formId": "0x2", "count": 5}])
    b = snap(inventory=[{"formId": "0x2", "count": 5}, {"formId": "0x1", "count": 1}, {"formId": "0x1", "count": 2}])
    assert gs.diff(a, b) == []


def test_the_port_comes_from_the_configured_game_folder(tmp_path, monkeypatch):
    """4.5.0 review S3: a toolkit outside the game folder reads the game's runtime.json, not its own folder's."""
    game = tmp_path / "game"
    runtime = game / "Data" / "SKSE" / "Plugins" / "devbench" / "runtime.json"
    runtime.parent.mkdir(parents=True)
    runtime.write_text('{"port": 8931}', encoding="utf-8")
    monkeypatch.delenv("DEVBENCH_PORT", raising=False)
    monkeypatch.setenv("SKYRIM_GAME_ROOT", str(game))
    assert gs.port() == 8931
    runtime.unlink()
    (game / "SkyrimVR.exe").write_bytes(b"")
    assert gs.port() == 8921
