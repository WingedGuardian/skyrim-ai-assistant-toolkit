"""Exercise SKSE file, plugin, and chunk boundaries through the CLI."""
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COSAVE = ROOT / "tools" / "cosave-info.py"


def run(*args):
    return subprocess.run([sys.executable, str(COSAVE), *args],
                          capture_output=True, text=True)


def file_header(count, version=1):
    return struct.pack("<4sIIII", b"SKSE", version, 0x02000600, 0x01040F00, count)


def chunk(opcode, payload):
    if isinstance(opcode, bytes):
        opcode = int.from_bytes(opcode, "big")
    return struct.pack("<III", opcode, 1, len(payload)) + payload


def plugin(uid, *chunks):
    body = b"".join(chunks)
    return struct.pack("<III", uid, len(chunks), len(body)) + body


def inspect(tmp_path, data, expected_exit):
    f = tmp_path / "input.skse"
    f.write_bytes(data)
    result = run(str(f))
    assert result.returncode == expected_exit, (result.stdout, result.stderr)
    assert f.read_bytes() == data
    return json.loads(result.stdout)


def test_cosave_accepts_a_structurally_valid_cosave(tmp_path):
    data = file_header(3) + plugin(0, chunk(b"PLGN", b"ipl")) + plugin(
        0x1234, chunk(b"PLGN", b"abcde"), chunk(0xff, b"xyz"),
    ) + plugin(0x1235)
    out = inspect(tmp_path, data, 0)
    assert out["complete"]
    assert out["declaredPluginCount"] == out["pluginCount"] == 3
    assert [entry["uid"] for entry in out["plugins"]] == ["0x00000000", "0x00001234", "0x00001235"]
    assert out["chunkCount"] == 3
    assert [(p["chunkCount"], p["payloadBytes"]) for p in out["plugins"]] == [(1, 3), (2, 8), (0, 0)]
    assert out["distinctOpcodes"] == 2
    assert [(row["opcode"], row["count"], row["bytes"]) for row in out["inventory"]] == [
        ("PLGN", 2, 8), ("0x000000ff", 1, 3),
    ]
    assert out["coveragePct"] == 100
    assert out["bytesCovered"] == len(data)
    assert out["resyncs"] == 0
    assert out["diagnostics"] == []


def test_cosave_counts_chunks_at_the_scale_of_the_vr_audit(tmp_path):
    # Independent synthetic payloads using the published issue's record counts.
    blocks = [
        plugin(0x5356414e, *(chunk(b"STAT", b"abc") for _ in range(52))),
        plugin(0x53504944, *(chunk(b"OTFT", b"ijk") for _ in range(367))),
        plugin(0x50335045, *(chunk(b"TYPE", b"xyz") for _ in range(39))),
    ]
    out = inspect(tmp_path, file_header(3) + b"".join(blocks), 0)
    assert [p["uidTag"] for p in out["plugins"]] == ["SVAN", "SPID", "P3PE"]
    assert [p["chunkCount"] for p in out["plugins"]] == [52, 367, 39]
    assert out["chunkCount"] == 458
    assert out["coveragePct"] == 100


def test_cosave_accepts_an_empty_inventory(tmp_path):
    out = inspect(tmp_path, file_header(0), 0)
    assert out["complete"]
    assert out["pluginCount"] == out["chunkCount"] == 0


def test_cosave_degrades_on_a_stub_that_parses_no_chunks(tmp_path):
    out = inspect(tmp_path, file_header(0) + bytes(48), 1)
    assert out["chunkCount"] == 0
    assert out["diagnostics"] == [{"code": "trailing-file-bytes", "offset": 20, "length": 48}]


def test_cosave_degrades_and_keeps_the_next_plugin(tmp_path):
    # The first chunk's claimed extent crosses its plugin boundary into plugin 2.
    # Its body contains a plausible chunk header, which must never be inventoried.
    first = plugin(1, struct.pack("<III", 0x41424344, 1, 200) + chunk(b"FAKE", b"x"))
    second = plugin(2, chunk(b"GOOD", bytes(2048)))
    out = inspect(tmp_path, file_header(2) + first + second, 1)
    assert not out["complete"]
    assert out["coveragePct"] > 90
    assert out["chunkCount"] == 1
    assert out["inventory"][0]["opcode"] == "GOOD"
    assert out["diagnostics"] == [{"code": "chunk-outside-plugin", "offset": 32, "plugin": 0}]


@pytest.mark.parametrize(("body", "expected_codes"), [
    (bytes(11), ["truncated-plugin-header", "plugin-count-mismatch"]),
    (plugin(1, chunk(b"DATA", b"xyz"))[:-1], ["truncated-plugin-payload", "chunk-outside-plugin"]),
    (struct.pack("<III", 1, 1, 3) + bytes(3), ["truncated-chunk-header"]),
    (struct.pack("<III", 1, 0, 3) + bytes(3), ["unaccounted-plugin-bytes"]),
])
def test_cosave_reports_specific_damage(tmp_path, body, expected_codes):
    out = inspect(tmp_path, file_header(1) + body, 1)
    assert out["chunkCount"] == 0
    assert [item["code"] for item in out["diagnostics"]] == expected_codes


def test_cosave_refuses_a_file_that_is_not_a_cosave(tmp_path):
    out = inspect(tmp_path, b"this is plainly not an SKSE co-save", 2)
    assert not out["ok"]


def test_cosave_refuses_a_file_too_short_to_unpack(tmp_path):
    out = inspect(tmp_path, b"SKSE", 2)
    assert not out["ok"]


def test_cosave_refuses_an_unknown_format(tmp_path):
    out = inspect(tmp_path, file_header(0, version=2), 2)
    assert out["formatVersion"] == 2
    assert not out["ok"]


def test_cosave_refuses_a_missing_file():
    r = run("/nonexistent/nope.skse")
    assert r.returncode == 2, r.stdout


def test_cosave_refuses_with_no_arguments():
    r = run()
    assert r.returncode == 2, r.stdout
