#!/usr/bin/env python3
"""Read-only inventory of plugin blocks and chunks in an SKSE co-save."""
import json
import os
import struct
import sys

FILE_HEADER = struct.Struct("<4sIIII")
PLUGIN_HEADER = CHUNK_HEADER = struct.Struct("<III")
FORMAT_VERSION = 1

# Recognized SKSE core chunk tags. Plugin UIDs are reported separately.
LEGEND = {
    "PLGN": "plugin list (load order at save time)",
    "MODS": "full mod list (likely)",
    "LMOD": "light plugin (ESL) list",
    "REGS": "SKSE script event registration",
    "REGE": "registration list end",
    "MENR": "menu-open event registrations",
    "KEYR": "key event registrations",
    "CTLR": "control event registrations",
}

def opcode_name(value):
    fourcc = value.to_bytes(4, "big")
    if all(0x20 <= char <= 0x7e for char in fourcc):
        return fourcc.decode("ascii")
    return f"0x{value:08x}"


def read_plugin(stream, number, file_size, diagnostics):
    offset = stream.tell()
    raw = stream.read(PLUGIN_HEADER.size)
    if len(raw) != PLUGIN_HEADER.size:
        diagnostics.append({"code": "truncated-plugin-header", "offset": offset, "plugin": number})
        return None, 0

    uid, declared_chunks, length = PLUGIN_HEADER.unpack(raw)
    end = stream.tell() + length
    covered = PLUGIN_HEADER.size
    chunks = []
    plugin = {
        "uid": f"0x{uid:08x}", "uidTag": opcode_name(uid),
        "offset": offset, "declaredChunkCount": declared_chunks,
        "length": length, "chunks": chunks,
    }
    # A truncated plugin may still contain complete chunks before the damage.
    available_end = min(end, file_size)
    if end > file_size:
        diagnostics.append({"code": "truncated-plugin-payload", "offset": offset, "plugin": number})
    for _ in range(declared_chunks):
        chunk_offset = stream.tell()
        if chunk_offset + CHUNK_HEADER.size > available_end:
            diagnostics.append({
                "code": "truncated-chunk-header", "offset": chunk_offset, "plugin": number,
            })
            break
        raw = stream.read(CHUNK_HEADER.size)
        if len(raw) != CHUNK_HEADER.size:
            diagnostics.append({
                "code": "truncated-chunk-header", "offset": chunk_offset, "plugin": number,
            })
            break
        opcode, version, chunk_length = CHUNK_HEADER.unpack(raw)
        chunk_end = stream.tell() + chunk_length
        if chunk_end > available_end:
            diagnostics.append({
                "code": "chunk-outside-plugin", "offset": chunk_offset, "plugin": number,
            })
            break
        chunks.append({
            "opcode": opcode_name(opcode), "version": version,
            "length": chunk_length, "offset": chunk_offset,
        })
        covered += CHUNK_HEADER.size + chunk_length
        stream.seek(chunk_end)
    else:
        if stream.tell() < available_end:
            diagnostics.append({
                "code": "unaccounted-plugin-bytes", "offset": stream.tell(), "plugin": number,
                "length": available_end - stream.tell(),
            })

    # Resume only at a boundary explicitly declared by a complete plugin header.
    stream.seek(available_end)
    plugin["chunkCount"] = len(chunks)
    plugin["payloadBytes"] = covered - PLUGIN_HEADER.size - len(chunks) * CHUNK_HEADER.size
    return plugin, covered


def survey(path):
    with open(path, "rb") as stream:
        before = os.fstat(stream.fileno())
        size = before.st_size
        raw = stream.read(FILE_HEADER.size)
        if raw[:4] != b"SKSE":
            return {"ok": False, "error": f"not an SKSE cosave (magic={raw[:4]!r})", "size": size}
        if len(raw) != FILE_HEADER.size:
            return {"ok": False, "error": "truncated SKSE header", "size": size}
        _, format_version, skse_version, runtime_version, declared_plugins = FILE_HEADER.unpack(raw)
        if format_version != FORMAT_VERSION:
            return {
                "ok": False, "error": "unsupported SKSE serialization format",
                "size": size, "formatVersion": format_version,
            }

        diagnostics = []
        plugins = []
        covered = FILE_HEADER.size
        for number in range(declared_plugins):
            plugin, plugin_covered = read_plugin(stream, number, size, diagnostics)
            if plugin is None:
                break
            plugins.append(plugin)
            covered += plugin_covered
        if len(plugins) != declared_plugins:
            diagnostics.append({
                "code": "plugin-count-mismatch", "expected": declared_plugins, "read": len(plugins),
            })
        if stream.tell() < size:
            diagnostics.append({
                "code": "trailing-file-bytes", "offset": stream.tell(), "length": size - stream.tell(),
            })
        after = os.fstat(stream.fileno())
        if (after.st_size, after.st_mtime_ns) != (size, before.st_mtime_ns):
            diagnostics.append({"code": "file-changed-during-read"})

    totals = {}
    chunk_count = 0
    for plugin in plugins:
        for chunk in plugin["chunks"]:
            opcode = chunk["opcode"]
            entry = totals.setdefault(opcode, {
                "opcode": opcode, "count": 0, "bytes": 0, "meaning": LEGEND.get(opcode, ""),
            })
            entry["count"] += 1
            entry["bytes"] += chunk["length"]
            chunk_count += 1
    return {
        "ok": True, "op": "cosave-info", "size": size, "magic": "SKSE",
        "formatVersion": format_version, "skseVersion": f"0x{skse_version:08x}",
        "runtimeVersion": f"0x{runtime_version:08x}", "declaredPluginCount": declared_plugins,
        "pluginCount": len(plugins), "plugins": plugins,
        "chunkCount": chunk_count, "distinctOpcodes": len(totals), "resyncs": 0,
        "bytesCovered": covered, "coveragePct": round(100 * covered / size, 1),
        "inventory": sorted(totals.values(), key=lambda entry: -entry["bytes"]),
        "complete": not diagnostics, "diagnostics": diagnostics,
        "note": "Structural survey only. Payload contents and plugin identity depend on the writer.",
    }


def main(argv):
    if not argv:
        print(json.dumps({"ok": False, "error": "usage: cosave-info.py <cosave.skse>"}))
        return 2
    try:
        result = survey(argv[0])
    except OSError as error:
        print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"}))
        return 2
    print(json.dumps(result, indent=2))
    if not result["ok"]:
        return 2
    if not result["complete"]:
        print(json.dumps({"warning": "incomplete co-save structure; inspect diagnostics"}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
