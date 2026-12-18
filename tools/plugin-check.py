#!/usr/bin/env python3
"""plugin-check -- is the active load order loadable? A read-only check for the AGENT before it acts on plugins.

It reads the active plugins (plugins.txt, the same file the guard and xelib tools resolve) and only each plugin's TES4
header, and reports what would stop the game loading them or make a patch built on them wrong:
  missing     an active plugin that is not on disk (Data, or an enabled Mod Organizer 2 mod folder or overwrite)
  unreadable  a file whose TES4 header cannot be read
  master-missing   a master that is not on disk at all
  master-inactive  a master on disk but not active
  master-order     a master that loads AFTER the plugin that needs it (in the engine's order: master-flagged
                   plugins load before the rest, whatever plugins.txt says)
  over-limit       more active plugins than the engine has slots for: 254 full (ESM/ESP, not light) plugins,
                   4096 light (ESL-flagged or .esl) plugins; on Skyrim VR without ESL support every plugin is
                   full and there are 255 slots
  light-unsupported  a light plugin on Skyrim VR without the Skyrim VR ESL Support plugin
                   (SKSE/Plugins/skyrimvresl.dll): VR has no native ESL support (KNOWLEDGEBASE.md, ESL rules)
  header-unsupported / header-runtime-unknown  summary for active TES4 1.71 plugins on an older
                   runtime without its expected support DLL, or when runtime compatibility is unknown
It is a check for the agent, not a player warning: Wrye Bash and the mod manager already show these to the player.
It changes nothing and never fixes anything.

Usage:  python tools/plugin-check.py [--plugins-txt PATH] [--data DIR] [--json]
Exit:   0 nothing found · 1 findings (listed) · 2 could not check (named), never "clean"
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from housecarl_integration import Refusal                       # noqa: E402
from housecarl_integration.order import BASE, parse_plugins, plugin_header   # noqa: E402
import skyrim_paths                                              # noqa: E402
from skyguard import paths as sg_paths                           # noqa: E402

FULL_SLOTS = 254          # load-order indexes 00-FD; FE holds the light plugins
LIGHT_SLOTS = 4096        # FE:000-FE:FFF
VR_ESL_SUPPORT = 'SKSE/Plugins/skyrimvresl.dll'   # Skyrim VR ESL Support; the House Carl reader checks the same file
SE_ESL_BACKPORT = 'SKSE/Plugins/BackportedESLSupport.dll'


def is_vr(game: Path, data: Path):
    return (game / 'SkyrimVR.exe').is_file() or (data / 'SkyrimVR.esm').is_file()


def implicit_masters(game: Path, data: Path):
    """Plugins the engine loads without a plugins.txt line, in its order: the base masters, SkyrimVR.esm on VR, and on
    SE/AE the Creation Club list in Skyrim.ccc."""
    names = list(BASE)
    if (data / 'SkyrimVR.esm').is_file():
        names.append('SkyrimVR.esm')
    ccc = game / 'Skyrim.ccc'
    if ccc.is_file():
        for line in ccc.read_text(encoding='utf-8', errors='replace').splitlines():
            name = line.strip()
            if name and (data / name).is_file() and name.casefold() not in {n.casefold() for n in names}:
                names.append(name)
    return names


def mo2_folders(environ):
    """Enabled MO2 mod folders (highest priority first) and overwrite, from the toolkit's paths file. Empty off MO2."""
    cfg = sg_paths.read_install(str(skyrim_paths.TOOLKIT_ROOT), environ)
    mods, overwrite = cfg.first('SKYRIM_MO2_MODS'), cfg.first('SKYRIM_MO2_OVERWRITE')
    profile = cfg.first('SKYRIM_LOADORDER_DIR')
    if not mods:
        return [], None
    folders = []
    modlist = Path(profile) / 'modlist.txt' if profile else None
    if modlist is not None and modlist.is_file():
        for line in modlist.read_text(encoding='utf-8-sig', errors='replace').splitlines():
            if line.startswith('+'):
                folders.append(Path(mods) / line[1:].strip())
    else:
        return None, 'MO2 is configured but its profile modlist.txt was not found: enabled mods unknown'
    if overwrite:
        folders.insert(0, Path(overwrite))
    return folders, None


def locate(name, data: Path, folders):
    """The file the game would load for plugin `name`: the highest-priority MO2 folder holding it, else Data."""
    for folder in folders:
        hit = folder / name
        if hit.is_file():
            return hit
    hit = data / name
    return hit if hit.is_file() else None


def header_compatibility(headers, data, game, folders):
    plugins = [name for name, header in headers.items() if header["version"] == 1.71]
    if not plugins:
        return None
    vr = (game / "SkyrimVR.exe").is_file()
    se = (game / "SkyrimSE.exe").is_file()
    support = None
    if vr != se:
        if vr:
            support = VR_ESL_SUPPORT
        else:
            version = skyrim_paths.exe_version(game / "SkyrimSE.exe")
            if version is not None and version >= (1, 6, 1130):
                return None
            if version is not None and version < (1, 6, 1126):
                support = SE_ESL_BACKPORT
    if support and locate(support, data, folders) is not None:
        return None
    kind = "header-unsupported" if support else "header-runtime-unknown"
    detail = (f"expected support DLL is missing: {support}" if support
              else "could not establish runtime support for TES4 header 1.71")
    return {"kind": kind, "plugin": "(load order)", "plugins": plugins,
            "detail": f"{len(plugins)} active plugin(s) with TES4 header 1.71; {detail}: {', '.join(plugins)}"}


def check(plugins_txt: Path, data: Path, game: Path, folders):
    rows = parse_plugins(plugins_txt.read_bytes())
    listed_active = [n for n, active in rows if active]
    order = []
    for name in implicit_masters(game, data) + listed_active:
        if name.casefold() not in {n.casefold() for n in order}:
            order.append(name)
    findings, headers, on_disk = [], {}, []
    for name in order:
        path = locate(name, data, folders)
        if path is not None:
            on_disk.append(name)
        if path is None:
            if name in BASE[2:] and name not in listed_active:
                continue                                         # a DLC master the user does not own: not loaded
            findings.append({'kind': 'missing', 'plugin': name})
            continue
        try:
            headers[name] = plugin_header(path, include_version=True)
        except (OSError, Refusal) as exc:
            findings.append({'kind': 'unreadable', 'plugin': name, 'detail': str(exc)})
    # The engine loads every master-flagged plugin (the ESM flag, or an .esm/.esl name) before the others, whatever
    # plugins.txt says, so a master's position is judged in that order. A plugin with no readable header is placed
    # by its extension.
    def is_master(name):
        h = headers.get(name)
        return h['master'] if h is not None else name.lower().endswith(('.esm', '.esl'))
    order = [n for n in order if is_master(n)] + [n for n in order if not is_master(n)]
    position = {n.casefold(): i for i, n in enumerate(order)}
    for i, name in enumerate(order):
        header = headers.get(name)
        if header is None:
            continue
        for master in header['masters']:
            j = position.get(master.casefold())
            if j is None:
                kind = 'master-inactive' if locate(master, data, folders) is not None else 'master-missing'
                findings.append({'kind': kind, 'plugin': name, 'master': master})
            elif j > i:
                findings.append({'kind': 'master-order', 'plugin': name, 'master': master})
    # Slots, over the plugins the game would load (a missing one is its own finding). A plugin with no readable
    # header is counted by its extension.
    def is_light(name):
        h = headers.get(name)
        return h['light'] if h is not None else name.lower().endswith('.esl')
    light = [n for n in on_disk if is_light(n)]
    vr_without_esl = is_vr(game, data) and locate(VR_ESL_SUPPORT, data, folders) is None
    # Without ESL support Skyrim VR ignores the light flag: every plugin takes a full slot, and with no FE slot
    # reserved for light plugins, full plugins may use 00-FE (4.5.0 review S1).
    full = len(on_disk) if vr_without_esl else len(on_disk) - len(light)
    full_slots = FULL_SLOTS + 1 if vr_without_esl else FULL_SLOTS
    if full > full_slots:
        findings.append({'kind': 'over-limit', 'plugin': '(load order)',
                         'detail': '%d full (ESM/ESP) plugins active; the engine has %d slots' % (full, full_slots)})
    if len(light) > LIGHT_SLOTS:
        findings.append({'kind': 'over-limit', 'plugin': '(load order)',
                         'detail': '%d light plugins active; the engine has %d slots' % (len(light), LIGHT_SLOTS)})
    if light and vr_without_esl:
        for name in light:
            findings.append({'kind': 'light-unsupported', 'plugin': name,
                             'detail': 'Skyrim VR has no native ESL support and %s is not installed' % VR_ESL_SUPPORT})
    compatibility = header_compatibility(headers, data, game, folders)
    if compatibility:
        findings.append(compatibility)
    return {'plugins_txt': str(plugins_txt), 'data': str(data), 'active': len(order), 'findings': findings}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--plugins-txt')
    ap.add_argument('--data')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    try:
        game, _ = skyrim_paths.game_root()
        data = Path(args.data) if args.data else game / 'Data'
        plugins_txt = Path(args.plugins_txt) if args.plugins_txt else Path(
            sg_paths.plugins_txt(os.environ, [str(skyrim_paths.TOOLKIT_ROOT / sg_paths.PATHS_FILE)]))
        if not plugins_txt.is_file():
            raise ValueError('plugins.txt not found: ' + str(plugins_txt))
        if not data.is_dir():
            raise ValueError('Data folder not found: ' + str(data))
        folders, problem = mo2_folders(os.environ)
        if problem:
            raise ValueError(problem)
        report = check(plugins_txt, data, game, folders)
    except (OSError, ValueError, Refusal) as exc:
        print('COULD NOT CHECK: ' + str(exc) + ' -- this is not a clean result.', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        print('%d active plugins (%s); %d finding(s)' % (report['active'], report['plugins_txt'], len(report['findings'])))
        for f in report['findings']:
            print('  %-15s %s%s%s' % (f['kind'], f['plugin'], ' <- needs ' + f['master'] if 'master' in f else '',
                                      ': ' + f['detail'] if 'detail' in f else ''))
    return 1 if report['findings'] else 0


if __name__ == '__main__':
    sys.exit(main())
