"""Read persisted Wrye/asterisk order and TES4 headers; never rewrite an authority file."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import struct

from . import Refusal, cosave_order
from .files import contained, plain_plugin, sha
from modding_harness.durable import identity

BASE = ("Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm")
# SkyrimVRESL DataHandler.h and tesfilehooks.h define this as a separate file type.
VR_OVERLAY = 1 << 20
MO2_PLUGINS_ENCODING = "mbcs" if os.name == "nt" else "cp1252"


def plugin_header(path, *, include_version=False):
    with Path(path).open("rb") as stream:
        raw = stream.read(24)
        if len(raw) != 24 or raw[:4] != b"TES4":
            raise Refusal("Not a readable TES4 plugin: " + str(path))
        size, flags = struct.unpack_from("<II", raw, 4)
        if size > 16 * 1024 * 1024:
            raise Refusal("Unreasonable TES4 header size: " + str(path))
        body = stream.read(size)
    if len(body) != size:
        raise Refusal("Truncated TES4 header: " + str(path))
    masters, pos, extended = [], 0, None
    version = None
    while pos < len(body):
        if pos + 6 > len(body):
            raise Refusal("Truncated TES4 subrecord: " + str(path))
        sig, length = body[pos:pos + 4], struct.unpack_from("<H", body, pos + 4)[0]
        pos += 6
        if sig == b"XXXX":
            if length != 4 or pos + 4 > len(body) or extended is not None:
                raise Refusal("Malformed extended TES4 subrecord: " + str(path))
            extended = struct.unpack_from("<I", body, pos)[0]
            pos += 4
            continue
        if extended is not None:
            length, extended = extended, None
        if pos + length > len(body):
            raise Refusal("Truncated TES4 subrecord payload: " + str(path))
        if sig == b"MAST":
            masters.append(plain_plugin(body[pos:pos + length].rstrip(b"\0").decode("cp1252")))
        elif include_version and sig == b"HEDR" and length >= 4:
            version = round(struct.unpack_from("<f", body, pos)[0], 2)
        pos += length
    if extended is not None:
        raise Refusal("Dangling extended TES4 subrecord: " + str(path))
    header = {"flags": flags, "masters": masters,
              "master": bool(flags & 1) or Path(path).suffix.lower() in (".esm", ".esl"),
              "light": bool(flags & 0x200) or Path(path).suffix.lower() == ".esl"}
    if include_version:
        header["version"] = version
    return header


def parse_plugins(raw, *, encoding="cp1252"):
    text = raw.decode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else encoding)
    rows, seen = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        active = line.startswith("*")
        name = line[1:] if active else line
        if name.lower().endswith(".ghost"):
            name = name[:-6]
        name = plain_plugin(name)
        if name.casefold() in seen:
            raise Refusal("Duplicate plugin in authoritative plugins.txt: " + name)
        seen.add(name.casefold())
        rows.append((name, active))
    return rows


@dataclass
class Snapshot:
    names: list
    paths: dict
    headers: dict
    fingerprint: str
    source: str
    inactive: list
    stamps: list


# Issue 11: the base archive lists the backend sees.
# The backend (READ, houseCARL 4e28505 src/housecarl-core/ArchiveDiscovery.cs:92-110, ReadBaseArchiveNames, called at
# src/housecarl-mcp/LoadOrderService.cs:547-548 with gamePath = the Data folder's parent) reads the WHOLE first
# Skyrim.ini that lists sResourceArchiveList/2, profile folder before game dir (:102); it never merges files. The
# gateway hands it a profile Skyrim.ini that write_profile fills from the lists resolved here, so these lists are
# exactly what it reads. Its game-dir fallback is reached only when they are empty: the root lists none, or repeats a
# key with differing values (marked uncertain below).
# What the ENGINE reads is not measured here. Applied, lowest first, per edition (MAIN_INI):
#   1. the game-root Skyrim.ini: the backend's own whole-file fallback (ArchiveDiscovery.cs:96); on VR also the INI
#      shipped beside the exe (Wrye Bash dev game/skyrimvr/__init__.py:55 default_ini_file, which Wrye uses only as a
#      template for a missing INI, never as a layer);
#   2. the edition's main user INI: Skyrim.ini on SE, SkyrimVR.ini on VR. That is Wrye's main INI (skyrimvr:56
#      dropdown_inis[0]), the only non-plugin INI bosh/__init__.py:2516-2517 passes to get_bsas_from_inis, where the
#      first INI with each key wins (game/__init__.py:698-710).
# The main INI overrides the root key by key. Neither source models that layering (Wrye never reads the root, the
# backend takes one whole file), so a result mixing keys from both files is marked uncertain, not complete.
# Fingerprinted but never applied, marking coverage incomplete when they name archives: SkyrimPrefs.ini (Wrye reads
# no archives from it), the OTHER edition's main INI (a Documents Skyrim.ini on VR, whose reading by the VR engine is
# unknown; a SkyrimVR.ini on SE), SkyrimCustom.ini, a game-root SkyrimVR.ini, plugin-named INIs. Built-in engine
# defaults, an explicitly empty value and other VR keys are likewise marked, never applied.
BASE_KEYS = ("sResourceArchiveList", "sResourceArchiveList2")
VR_KEY, VR_FALLBACK = "sVrResourceArchiveList", "Skyrim_VR - Main.bsa"  # Wrye Bash skyrimvr Ini.engine_overrides
MAIN_INI = {"SE": "Skyrim.ini", "VR": "SkyrimVR.ini"}
MAIN_INI["AE"] = MAIN_INI["SE"]         # the CLI offers AE, which reads the same INIs as SE
USER_INIS = ("Skyrim.ini", "SkyrimVR.ini", "SkyrimPrefs.ini")


def archive_keys(raw):
    """[Archive] *ResourceArchiveList* keys of one INI: {casefolded key: [(spelled key, value), ...]} in file order."""
    text = raw.decode("utf-8-sig") if raw.startswith(b"\xef\xbb\xbf") else raw.decode("cp1252", errors="replace")
    found, inside = {}, False
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in ";#":
            continue
        if line[0] == "[":
            inside = line.casefold() == "[archive]"
            continue
        key, eq, value = line.partition("=")
        key = key.strip()
        if inside and eq and "resourcearchivelist" in key.casefold():
            found.setdefault(key.casefold(), []).append((key, value.strip()))
    return found


def archive_inputs(config, plugin_paths, roots):
    """Read every INI that can name a base archive once; return (coverage, fingerprint material)."""
    data, user = Path(config["data_dir"]), Path(config["config_dir"])
    game_ini = data.parent / "Skyrim.ini"
    main = MAIN_INI[config["edition"]]
    applied = [("game-root", game_ini), ("user", user / main)]
    unqualified = [("user", user / n) for n in USER_INIS if n != main] + [("custom", user / "SkyrimCustom.ini")]
    if config["edition"] == "VR":
        unqualified.append(("game-root", data.parent / "SkyrimVR.ini"))
    for name in plugin_paths:   # a plugin-named INI from the same supplier walk as the plugins (VFS winner first)
        stem = Path(name).stem + ".ini"
        hit = next((Path(r) / stem for r in [*roots, data] if (Path(r) / stem).is_file()), None)
        if hit:
            unqualified.append(("plugin", hit))
    sources, uncertain, lists, seen = [], [], {}, set()
    for role, path in applied + unqualified:
        key = str(path.resolve()).casefold()
        if key in seen:
            continue
        seen.add(key)
        raw = path.read_bytes() if path.is_file() else None
        sources.append({"role": role, "path": str(path), "present": raw is not None,
                        "sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None,
                        "applied": (role, path) in applied})
        if raw is None:
            continue
        keys = archive_keys(raw)
        if (role, path) not in applied:
            if any(v for rows in keys.values() for _k, v in rows):
                uncertain.append(path.name + " names resource archives; whether the engine loads them is not "
                                 "qualified, so they were not applied: " + str(path))
            continue
        allowed = {k.casefold() for k in BASE_KEYS + ((VR_KEY,) if config["edition"] == "VR" else ())}
        for folded, rows in keys.items():
            if len({v for _k, v in rows}) > 1:
                uncertain.append(str(path) + " sets " + rows[0][0] + " more than once with different values.")
            if folded not in allowed:
                if any(v for _k, v in rows):
                    uncertain.append(str(path) + " sets unqualified archive key " + rows[0][0] + "; not applied.")
                continue
            value = rows[-1][1]
            if value:
                lists[folded] = {"value": value, "source": str(path)}
            elif folded in lists:
                uncertain.append(str(path) + " sets " + rows[0][0] + " explicitly empty; the engine's reading of an "
                                 "empty value is not qualified, so the lower value from " + lists[folded]["source"]
                                 + " was kept.")
    if config.get("asset_provider") == "mo2":
        settings = Path(config["plugins_txt"]).parent / "settings.ini"
        raw = settings.read_bytes() if settings.is_file() else None
        sources.append({"role": "mo2-settings", "path": str(settings), "present": raw is not None,
                        "sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None, "applied": False})
        local = raw is not None and any(
            line.strip().replace(" ", "").casefold() == "localsettings=true"
            for line in raw.decode("utf-8-sig", errors="replace").splitlines())
        if not local:
            uncertain.append("The MO2 profile does not set LocalSettings=true, so the game reads Documents INIs that "
                             "this integration did not capture: " + str(settings))
    resolved = {k: lists.get(k.casefold(), {"value": "", "source": None}) for k in BASE_KEYS}
    if config["edition"] == "VR":
        resolved[VR_KEY] = lists.get(VR_KEY.casefold(), {"value": VR_FALLBACK, "source": "engine fallback"})
    mixed = {resolved[k]["source"] for k in BASE_KEYS if resolved[k]["value"]}
    if len(mixed) > 1:
        uncertain.append("The base archive lists come from more than one INI (" + ", ".join(sorted(mixed)) + "); "
                         "the engine's key-by-key layering of the user INI over the game-root INI is not qualified.")
    if not any(resolved[k]["value"] for k in BASE_KEYS):
        uncertain.append("No captured INI lists sResourceArchiveList/sResourceArchiveList2; the engine's built-in "
                         "defaults are not modelled, so base-game archives are not in the asset scan.")
    coverage = {"complete": not uncertain, "lists": resolved, "sources": sources, "uncertain": uncertain}
    return coverage, json.dumps(sources, sort_keys=True).encode()


def read_order(config, *, hash_contents=False):
    """Resolve current active files once for House Carl and skyrim-winner."""
    edition = config["edition"]
    if edition not in ("VR", "SE", "AE"):
        raise Refusal("Unsupported Skyrim runtime for load-order resolution: " + edition)
    data = Path(config["data_dir"])
    source = Path(config["plugins_txt"])
    raw = source.read_bytes()
    provider = config.get("asset_provider")
    mo2 = provider in ("mo2", "mo2-vfs")
    rows = parse_plugins(raw, encoding=MO2_PLUGINS_ENCODING) if mo2 else parse_plugins(raw)
    priority = config.get("asset_roots", [])
    disk = {p.name.casefold(): p for p in data.iterdir()
            if p.is_file() and p.suffix.lower() in (".esp", ".esm", ".esl")}
    extra = b""
    profile = source.parent
    if mo2:
        mods_raw = (profile / "modlist.txt").read_bytes()
        extra += mods_raw
        priority = [str(Path(config["mods_dir"]) / line[1:].strip())
                    for line in mods_raw.decode("utf-8-sig").splitlines()
                    if line.startswith("+") and not line.strip().endswith("_separator")]
        if any(not contained(p, config["mods_dir"]) or not Path(p).is_dir() for p in priority):
            raise Refusal("Enabled MO2 mod is missing or outside the configured mods directory.")
        if config.get("overwrite_dir"):
            priority.insert(0, config["overwrite_dir"])
        for directory in reversed(priority):
            if Path(directory).is_dir():
                for p in Path(directory).iterdir():
                    if p.is_file() and p.suffix.lower() in (".esp", ".esm", ".esl"):
                        disk[p.name.casefold()] = p
        order_raw = (profile / "loadorder.txt").read_bytes()
        extra += order_raw
        active_set = {n.casefold() for n, enabled in rows if enabled}
        # MO2 writes loadorder.txt in UTF-8 and plugins.txt in the Windows code page.
        try:
            order_rows = parse_plugins(order_raw, encoding="utf-8-sig")
        except UnicodeDecodeError:
            order_rows = parse_plugins(order_raw, encoding=MO2_PLUGINS_ENCODING)
        order_names = [name for name, _ in order_rows]
        missing = active_set - {n.casefold() for n in order_names}
        if missing:
            raise Refusal("MO2 profile order omits checked plugins: " + ", ".join(sorted(missing)))
        rows = [(n, n.casefold() in active_set) for n in order_names]
    fixed = list(BASE) + (["SkyrimVR.esm"] if edition == "VR" else [])
    ccc = data.parent / "Skyrim.ccc"
    if edition != "VR" and ccc.is_file():
        ccc_raw = ccc.read_bytes()
        extra += ccc_raw
        fixed += [n for n, _active in parse_plugins(ccc_raw)]
    fixed = list(dict.fromkeys(disk[n.casefold()].name for n in fixed if n.casefold() in disk))
    if not fixed or fixed[0].casefold() != "skyrim.esm":
        raise Refusal("Skyrim.esm is missing from the configured Data folder.")
    active = fixed + [n for n, enabled in rows if enabled and n.casefold() not in {x.casefold() for x in fixed}]
    paths, headers, content = {}, {}, {}
    for name in active:
        if name.casefold() not in disk:
            raise Refusal("Enabled plugin missing from deployed Data: " + name)
        path = disk[name.casefold()]
        if provider == "mo2-vfs":
            virtual = data / path.name
            if not virtual.is_file() or not virtual.samefile(path):
                raise Refusal("MO2 virtual Data cannot see the profile's active file: " + path.name
                              + ". Run skyrim-winner inside that MO2 profile.")
        before = identity(path)
        paths[path.name] = path
        headers[path.name] = plugin_header(path)
        if hash_contents:
            content[path.name] = sha(path)
        if identity(path) != before:
            raise Refusal("Plugin changed during capture; retry: " + path.name)
    light_supported = edition != "VR" or any(
        (Path(p) / "SKSE/Plugins/skyrimvresl.dll").is_file() for p in [data, *priority]
    )
    if not light_supported and any(h["light"] for h in headers.values()):
        raise Refusal("Light plugins on VR require installed Skyrim VR ESL Support; not found.")
    if edition == "VR" and light_supported:
        overlays = [n for n, h in headers.items() if h["flags"] & VR_OVERLAY]
        if overlays:
            raise Refusal("VR overlay plugin slot assignment is unsupported: " + ", ".join(overlays))
    # Both authorities preserve order within the master and regular blocks.
    # Use runtime evidence for VR's implicit prefix when the DLC order can vary.
    fixed_set = {n.casefold() for n in fixed}
    names = fixed + sorted([n for n in paths if n.casefold() not in fixed_set],
                           key=lambda n: not headers[n]["master"])
    evidence_path = config.get("runtime_order") or os.environ.get("SKYRIM_RUNTIME_ORDER")
    uncertain, dlc_order, dlc_problem = [], None, ""
    if evidence_path:
        evidence_bytes = Path(evidence_path).read_bytes()
        names = validate_runtime_order(evidence_bytes, edition, names, fixed_set)
        extra += evidence_bytes
    elif edition == "VR":
        # Skyrim VR loads its DLC masters in an order that differs between installations, always after Update.esm
        # and before SkyrimVR.esm. The newest co-save shows the order the engine used. Without one, keep the default
        # order but name them, so each consumer can refuse just the answers that rest on their relative order.
        dlc = {n.casefold() for n in BASE[2:]}
        uncertain = [n for n in fixed if n.casefold() in dlc]
        if len(uncertain) < 2:
            uncertain = []
        else:
            masters, dlc_order, dlc_problem = cosave_order.find_order(
                fixed, uncertain, names, max(disk[n.casefold()].stat().st_mtime_ns for n in fixed),
                root=config.get("root") or Path(__file__).resolve().parents[2], environ=os.environ,
                config_dir=None if mo2 else config.get("config_dir"), mo2_profile=profile if mo2 else None)
            names = masters + names[len(fixed):]
            if dlc_order:
                uncertain = []
    enabled = {n.casefold() for n in names}
    positions = {n.casefold(): i for i, n in enumerate(names)}
    for name, h in headers.items():
        missing = [m for m in h["masters"] if m.casefold() not in enabled]
        if missing:
            raise Refusal(name + " has inactive/missing masters: " + ", ".join(missing))
        if any(positions[m.casefold()] >= positions[name.casefold()] for m in h["masters"]):
            raise Refusal(name + " loads before one of its masters; resolve the order in its authority.")
    if source.read_bytes() != raw:
        raise Refusal("Authoritative plugins.txt changed during capture; retry.")
    if mo2:
        if ((profile / "loadorder.txt").read_bytes() != order_raw
                or (profile / "modlist.txt").read_bytes() != mods_raw):
            raise Refusal("MO2 profile changed during capture; retry.")
    slots = {"names": names, "full": [n for n in names if not headers[n]["light"]],
             "light": [n for n in names if headers[n]["light"]], "lightSupported": light_supported,
             "uncertain": uncertain, "dlcOrder": dlc_order, "dlcProblem": dlc_problem}
    if len(slots["full"]) > (254 if light_supported else 255) or len(slots["light"]) > 4096:
        raise Refusal("Active plugin counts exceed the runtime's FormID slots.")
    return slots, rows, paths, headers, content, priority, raw, extra


def validate_runtime_order(raw, edition, names, fixed_set):
    evidence = json.loads(raw)
    same_runtime = ("SE", "AE") if edition in ("SE", "AE") else ("VR",)
    if not isinstance(evidence, dict) or evidence.get("edition") not in same_runtime:
        raise Refusal("Runtime order evidence does not match the selected Skyrim edition.")
    ordered = evidence.get("plugins")
    if not isinstance(ordered, list):
        raise Refusal("Runtime order evidence must list plugins in engine load order.")
    keys = [plain_plugin(n).casefold() for n in ordered]
    current = {n.casefold(): n for n in names}
    if len(keys) != len(current) or set(keys) != set(current):
        raise Refusal("Runtime order evidence does not match the active plugin set.")
    if (set(keys[:len(fixed_set)]) != fixed_set or keys[0] != "skyrim.esm"
            or [k for k in keys if k not in fixed_set] != [k for k in current if k not in fixed_set]):
        raise Refusal("Runtime order evidence disagrees with the current profile order.")
    return [current[k] for k in keys]


def capture(config):
    slots, rows, paths, headers, content, priority, raw, extra = read_order(config, hash_contents=True)
    names = slots["names"]
    source = Path(config["plugins_txt"])
    stamps = [(n, paths[n].stat().st_size, paths[n].stat().st_mtime_ns) for n in names]
    for name in ("Skyrim.ini", "SkyrimVR.ini", "SkyrimPrefs.ini"):
        p = Path(config["config_dir"]) / name
        extra += p.read_bytes() if p.is_file() else b""
    coverage, archive_material = archive_inputs(config, names, priority)
    extra += archive_material
    digest = hashlib.sha256(raw + extra + json.dumps([config["edition"], stamps, headers, content], sort_keys=True).encode()).hexdigest()
    for name, path in paths.items():
        before = identity(path)
        if sha(path) != content[name] or identity(path) != before:
            raise Refusal("Plugin bytes changed during capture; retry: " + name)
    if source.read_bytes() != raw:
        raise Refusal("Wrye-managed plugins.txt changed during capture; retry.")
    snap = Snapshot(names, paths, headers, digest, str(source), [n for n, a in rows if not a], stamps)
    snap.asset_roots = priority
    snap.uncertain_dlc = slots["uncertain"]
    snap.dlc_order, snap.dlc_problem = slots["dlcOrder"], slots["dlcProblem"]
    snap.archive_coverage = coverage
    return snap


def write_profile(snapshot, folder, config):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    texts = {"loadorder.txt": "\n".join(snapshot.names) + "\n",
             "plugins.txt": "\n".join("*" + n for n in snapshot.names) + "\n",
             "modlist.txt": "\n".join("+" + str(p) for p in getattr(snapshot, "asset_roots", [])) + "\n"}
    # The pinned backend reads only the profile Skyrim.ini's [Archive] lists (ArchiveDiscovery.cs). Write the lists
    # resolved at capture, from the captured bytes, so the backend never re-reads a live INI; fold the VR list in.
    lists = snapshot.archive_coverage["lists"]
    second = lists["sResourceArchiveList2"]["value"]
    if config["edition"] == "VR":
        second = ",".join(v for v in (second, lists[VR_KEY]["value"]) if v)
    texts["Skyrim.ini"] = ("[Archive]\nsResourceArchiveList=" + lists["sResourceArchiveList"]["value"]
                           + "\nsResourceArchiveList2=" + second + "\n")
    for name, text in texts.items():
        p = folder / name
        if not p.exists() or p.read_text(encoding="utf-8") != text:
            p.write_text(text, encoding="utf-8", newline="\n")
    return folder
