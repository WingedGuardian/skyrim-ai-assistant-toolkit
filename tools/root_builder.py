#!/usr/bin/env python3
"""Does Mod Organizer 2's Root Builder plugin leave this toolkit in the game folder?

Root Builder (by Kezyma) lets mods put files in the game's own folder. When the game closes it moves every file there that
it does not know into `overwrite/Root` in the MO2 folder, except names on its exclusion list and names that start with a dot.
So the toolkit works until the first time the game is closed, and then only its dot folders are left. Reported by a user and
confirmed on 2026-12-28.

    python tools/root_builder.py [--root <game folder>] [--ini <ModOrganizer.ini>]

Prints what to add to the exclusions, and what was moved already. It reads MO2's settings and changes nothing: MO2 writes its
settings file again when it closes. Exit 0: nothing to do; 1: something to do; 2: --ini names no file.
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import sys
from pathlib import Path

# What the toolkit puts at the top of the game folder: shipped files, then files setup and the agents make. Dot names are not
# listed, because Root Builder leaves them alone. A test compares this with the repository.
SHIPPED = ("tools", "agent", "docs", "scripts", "examples", "AGENTS.md", "CLAUDE.md", "KNOWLEDGEBASE.md", "README.md",
           "CHANGELOG.md", "ADAPTING.md", "SETUP_PROMPT.txt", "LICENSE", "BUILD-INFO", "GUARD-FILES.sha256", "setup.sh",
           "devshell.sh", "devshell-docker.sh", "package.json", "package-lock.json", "requirements.txt", "requirements.lock",
           "ruff.toml")
MADE_HERE = ("CLAUDE.local.md", "KNOWLEDGEBASE.local.md", "skyrim-paths.env", "node_modules")
DEFAULT_EXCLUSIONS = "Saves,Morrowind.ini,Data,Data Files"         # Root Builder 5.1.1


def settings(ini) -> dict:
    """{(section, key): value} of an MO2 settings file, in small letters, without Qt's quotes and @ByteArray()."""
    found, section = {}, ""
    for line in Path(ini).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lower()
        elif "=" in line:
            key, _, value = line.partition("=")
            value = re.sub(r"^@ByteArray\((.*)\)$", r"\1", value.strip().strip('"'))
            found[section, key.strip().lower()] = _unescaped(value)
    return found


def _unescaped(value) -> str:
    """Qt writes a backslash twice, and each byte outside ASCII as \\xNN."""
    raw = re.sub(rb"\\(?:(\\)|x([0-9a-fA-F]{1,2}))", lambda m: m[1] or bytes([int(m[2], 16)]), value.encode("utf-8"))
    return raw.decode("utf-8", errors="replace")


def _same(one, other) -> bool:
    return os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(other))


def find_ini(root):
    """The settings file of the MO2 instance that manages the game in ROOT, or None. The same places as setup.sh."""
    root = Path(root).resolve()
    local = os.environ.get("LOCALAPPDATA", "")
    places = [Path(os.environ["MO2_INSTANCE_INI"])] if os.environ.get("MO2_INSTANCE_INI") else []
    places += sorted(Path(local, "ModOrganizer").glob("*/ModOrganizer.ini")) if local else []
    places += [root.parent / "ModOrganizer.ini", *sorted(root.parent.glob("*/ModOrganizer.ini"))]
    for ini in places:
        try:
            game = settings(ini).get(("general", "gamepath"), "")
        except OSError:
            continue
        if game and _same(game, root):
            return ini
    return None


def _covered(name, exclusions) -> bool:
    for rule in exclusions:
        if rule.startswith("r:"):
            try:
                if re.match(rule[2:], name):
                    return True
            except re.error:
                continue
        elif fnmatch.fnmatchcase(name, rule.rstrip("/\\")):
            return True
    return False


def look(root, ini=None):
    """{"missing": names to add to the exclusions, "moved": names found in overwrite/Root, "overwrite": that folder}, or None
    where MO2 or Root Builder is not in use."""
    ini = Path(ini) if ini else find_ini(root)
    if ini is None or not ini.is_file():
        return None
    known = settings(ini)
    ours = any(section == "plugins" and key.startswith("rootbuilder\\") for section, key in known)
    if not ours and not (ini.parent / "plugins/rootbuilder").is_dir():
        return None
    if known.get(("plugins", "rootbuilder\\enabled"), "true").lower() == "false":
        return None
    exclusions = [rule.strip() for rule in known.get(("plugins", "rootbuilder\\exclusions"), DEFAULT_EXCLUSIONS).split(",")]
    base = known.get(("settings", "base_directory"), "").replace("%BASE_DIR%", "") or str(ini.parent)
    overwrite = known.get(("settings", "overwrite_directory"), "").replace("%BASE_DIR%", base) or "overwrite"
    moved_to = Path(base) / overwrite / "Root"
    return {"missing": [name for name in SHIPPED + MADE_HERE if not _covered(name, exclusions)],
            "moved": [name for name in SHIPPED + MADE_HERE if (moved_to / name).exists()], "overwrite": str(moved_to)}


def advice(found) -> list:
    """The lines to show, none when there is nothing to do."""
    lines = []
    if found and found["missing"]:
        lines += ["Mod Organizer 2's Root Builder will move this toolkit out of the game folder when the game closes.",
                  "In MO2 open Settings > Plugins > Root Builder > exclusions and add this after the last entry, exactly as it is:",
                  "    " + ",".join(found["missing"])]
    if found and found["moved"]:
        lines += ["Root Builder has already moved these there: " + ", ".join(found["moved"]),
                  "With the game closed{}, move them back into the game folder from: {}".format(
                      " and the exclusions added" if found["missing"] else "", found["overwrite"])]
    return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Does MO2's Root Builder leave this toolkit in the game folder?")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--ini", help="ModOrganizer.ini of the instance; found by itself where possible")
    args = parser.parse_args(argv)
    if args.ini and not Path(args.ini).is_file():
        print("{} is not a file: name MO2's settings file, <MO2 folder>/ModOrganizer.ini".format(args.ini))
        return 2
    ini = args.ini or find_ini(args.root)
    found = look(args.root, ini) if ini else None
    lines = advice(found)
    if not ini:
        print("No Mod Organizer 2 settings were found for this game folder, so Root Builder could not be checked. If you use "
              "MO2, name its settings file: --ini <MO2 folder>/ModOrganizer.ini")
    else:
        print("\n".join(lines) or "Root Builder: {}".format("not in use" if found is None else "leaves the toolkit alone"))
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
