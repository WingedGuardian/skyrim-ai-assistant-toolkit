"""The order in which Skyrim VR last loaded its DLC masters, read from the SKSE co-save beside a save.

Skyrim VR's order of Dawnguard, HearthFires and Dragonborn differs between installs and no load-order file shows it.
SKSE writes the engine's own plugin list into every co-save. Saves are only ever opened for reading here.
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import struct
from typing import NamedTuple, Optional

VR_RUNTIME = 0x010400F1        # 1.4.15, sub-build 1 (VR); Skyrim VR has had no later version
MOST_TRIED = 50                # co-saves opened per call before giving up
SAVED_NAMES = "mbcs" if os.name == "nt" else "cp1252"      # the engine writes file names in the Windows code page
SAVE_OR_SET_ORDER = ("Load the game with the current plugins and save once, or set SKYRIM_RUNTIME_ORDER to an "
                     "engine-observed plugin order (docs/housecarl.md)")
SET_ORDER = "Set SKYRIM_RUNTIME_ORDER to an engine-observed plugin order (docs/housecarl.md)"


class SavedPlugins(NamedTuple):
    runtime: int
    chunk: str                 # "PLGN", "MODS", or "" when the co-save holds neither
    plugins: Optional[list]    # [(load index, light index or None, file name)] in the saved sequence


def _unpack(stream, layout):
    size = struct.calcsize(layout)
    raw = stream.read(size)
    if len(raw) != size:
        raise ValueError("the co-save is cut short")
    return struct.unpack(layout, raw)


def _names(data, chunk):
    """PLGN (Skyrim VR ESL Support) stores each plugin's index; in MODS (plain SKSEVR) the position is the index."""
    try:
        count, pos = (struct.unpack_from("<H", data)[0], 2) if chunk == "PLGN" else (data[0], 1)
        rows = []
        for position in range(count):
            index, light = position, None
            if chunk == "PLGN":
                index, pos = data[pos], pos + 1
                if index == 0xFE:
                    light, pos = struct.unpack_from("<H", data, pos)[0], pos + 2
            length, pos = struct.unpack_from("<H", data, pos)[0], pos + 2
            rows.append((index, light, data[pos:pos + length].decode(SAVED_NAMES)))
            pos += length
    except (IndexError, struct.error) as error:
        raise ValueError("the plugin list is cut short") from error
    if pos != len(data):
        raise ValueError("the plugin list does not fill its chunk")
    if len({(index, light) for index, light, _n in rows}) != count or len({n.casefold() for _i, _l, n in rows}) != count:
        raise ValueError("the plugin list names a plugin or a load slot twice")
    return rows


def saved_plugins(path):
    """SavedPlugins of one co-save; ValueError when its structure is damaged or unknown."""
    with open(path, "rb") as stream:
        magic, version, _skse, runtime, blocks = _unpack(stream, "<4sIIII")
        if magic != b"SKSE" or version != 1:
            raise ValueError("not an SKSE co-save of a known format")
        for _ in range(blocks):
            owner, chunks, length = _unpack(stream, "<III")
            end = stream.tell() + length
            if owner != 0:                      # another SKSE plugin's data; 0 is SKSE itself
                stream.seek(end)
                continue
            plain = None
            for _ in range(chunks):
                tag, _version, size = _unpack(stream, "<III")
                if stream.tell() + size > end:
                    raise ValueError("a chunk runs past its block")
                chunk = tag.to_bytes(4, "big")
                if chunk == b"PLGN":
                    return SavedPlugins(runtime, "PLGN", _names(stream.read(size), "PLGN"))
                if chunk == b"MODS":
                    plain = _names(stream.read(size), "MODS")
                else:
                    stream.seek(size, os.SEEK_CUR)
            return SavedPlugins(runtime, "MODS" if plain else "", plain)
    return SavedPlugins(runtime, "", None)


def save_folders(root, environ, config_dir=None, mo2_profile=None):
    """Where Skyrim VR's saves are: an MO2 profile with its own saves keeps all of them, otherwise every known folder."""
    if mo2_profile:
        settings = Path(mo2_profile) / "settings.ini"
        raw = settings.read_bytes() if settings.is_file() else b""
        if any(line.strip().replace(" ", "").casefold() == "localsaves=true"
               for line in raw.decode("utf-8-sig", errors="replace").splitlines()):
            return [Path(mo2_profile) / "saves"]
    from skyguard import paths, save_sentinel
    install = paths.read_install(str(root), environ)
    roots = paths.roots(str(root), str(root), install)
    if config_dir:
        roots = roots._replace(physical_config_dirs=(str(config_dir), *roots.physical_config_dirs))
    flat = set(paths.GAME_FOLDERS) - {"Skyrim VR"}
    found = [Path(f) for f in save_sentinel.save_folders(roots, environ) if Path(f).parent.name not in flat]
    declared = [Path(f) for value in paths._values(install, paths.SAVE_DIRS_KEY) for f in value.split(os.pathsep)]
    return found + [f for f in declared if f.is_absolute()]


def _newest_first(folders):
    """(every co-save in the folders, newest first; the first folder that could not be read completely, or "")"""
    found, unread = {}, ""
    for folder in folders:
        try:
            listing = os.scandir(folder)
        except (FileNotFoundError, NotADirectoryError):
            continue                            # no such folder, so no save in it
        except OSError as error:
            unread = unread or f"{folder} ({type(error).__name__})"
            continue
        try:
            with listing as entries:
                for entry in entries:
                    try:
                        if entry.name.casefold().endswith(".skse") and entry.is_file():
                            found[os.path.normcase(os.path.abspath(entry.path))] = (entry.stat().st_mtime_ns, entry.path)
                    except OSError as error:    # also one that is gone by now: what replaced it may not be in this listing
                        unread = unread or f"{folder} ({entry.name}: {type(error).__name__})"
        except OSError as error:
            unread = unread or f"{folder} ({type(error).__name__})"
    return sorted(found.values(), reverse=True), unread


def find_order(fixed, dlc, active, not_before, **where):
    """(masters, observation, problem) for the implicit masters `fixed`, of which `dlc` may load in any order.

    masters: `fixed` in engine order, or unchanged when no co-save shows that order.
    observation: which co-save showed it, or None.
    problem: "" when the order may also be written from; otherwise why not, and what the user can do. Only the newest
    Skyrim VR save, made with exactly the `active` plugins, supports a write: what makes the engine change the order is
    not known. A newer co-save that is damaged or lists the masters differently is skipped for reading only.
    A co-save dated before `not_before` (ns; the newest official master file) is no evidence for today's files."""
    try:
        cosaves, unread = _newest_first(save_folders(**where))
    except (OSError, ValueError) as error:
        return fixed, None, ("the save folders could not be read from the toolkit's settings (" + str(error) + "). "
                             + SAVE_OR_SET_ORDER)
    wanted = [n.casefold() for n in fixed]
    movable = {n.casefold() for n in dlc}
    why = ""                                    # what is wrong with the newest co-save that had to be skipped
    for stamp, path in cosaves[:MOST_TRIED]:
        name = os.path.basename(path)
        if stamp < not_before:
            why = why or "no Skyrim VR co-save newer than the official master files in Data was found"
            break
        try:
            saved = saved_plugins(path)
        except (OSError, ValueError) as error:
            why = why or name + " cannot be read (" + str(error) + ")"
            continue
        if saved.runtime != VR_RUNTIME:
            continue
        slots = {index: n.casefold() for index, light, n in saved.plugins or [] if light is None}
        first = [slots.get(i) for i in range(len(wanted))]
        if set(first) != set(wanted) or any(a != b for a, b in zip(first, wanted) if {a, b} - movable):
            why = why or name + " does not list the official masters in the first load slots"
            continue
        current = {n.casefold(): n for n in fixed}
        masters = [current[n] for n in first]
        observation = {"from": "co-save", "save": name,
                       "saved": datetime.fromtimestamp(stamp / 1e9).astimezone().isoformat(timespec="seconds"),
                       "order": [n for n in masters if n.casefold() in movable]}
        if saved.chunk != "PLGN":
            return masters, observation, (name + " was saved without Skyrim VR ESL Support, and the plugin list in "
                                          "such a save is used for reading only. " + SET_ORDER)
        if why:
            return masters, observation, why + " and is newer than " + name + ". " + SAVE_OR_SET_ORDER
        if {n.casefold() for _i, _light, n in saved.plugins} != {n.casefold() for n in active}:
            return masters, observation, (name + " was saved with other plugins than the ones active now. "
                                          + SAVE_OR_SET_ORDER)
        if unread:
            return masters, observation, ("the save folder " + unread + " could not be read completely, and the newest save "
                                          "may be in it. First try again. If it stays like this, make the folder readable, or "
                                          "take it out of SKYRIM_SAVE_DIRS when it is not used")
        # Which of two is the newest cannot be told when both have one time, so they have to agree.
        beside = [other for same, other in cosaves if same == stamp and other != path]
        if len(beside) >= MOST_TRIED:
            return masters, observation, f"{len(beside) + 1} co-saves have the very same time. " + SAVE_OR_SET_ORDER
        for other in beside:
            try:
                listed = saved_plugins(other)
            except (OSError, ValueError) as error:
                return masters, observation, (os.path.basename(other) + " has the same time as " + name
                                              + " and cannot be read (" + str(error) + "). " + SAVE_OR_SET_ORDER)
            if listed.runtime == VR_RUNTIME and listed.plugins != saved.plugins:
                return masters, observation, (os.path.basename(other) + " has the same time as " + name
                                              + " and another plugin list. " + SAVE_OR_SET_ORDER)
        return masters, observation, ""
    if not why and len(cosaves) > MOST_TRIED:
        why = f"none of the newest {MOST_TRIED} co-saves was made by Skyrim VR"
    return fixed, None, ((why or "no Skyrim VR co-save (.skse) was found in the save folders") + ". "
                         + SAVE_OR_SET_ORDER)
