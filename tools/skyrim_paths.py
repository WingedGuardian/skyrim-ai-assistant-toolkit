"""Where this install keeps its logs, saves and crash dumps.

Shared by the triage tools so the discovery rule lives in exactly one place.
Two things it deliberately does NOT do: bake in a path from whoever wrote the
tool, and pick between candidates silently.

The silent pick is the real hazard. A machine can carry several per-game
folders under Documents/My Games at once -- a VR install and an SE install, or
one left behind by an uninstall -- and they are structurally identical. Reading
the wrong one does not fail. It produces a complete, plausible triage of a log
nobody asked about, and a clean bill of health is exactly what it looks like.
Warn when there is still a choice after checking the runtime, and say how to override it.

Run as a program it says which Skyrim this is: edition, exact version, store and mod manager.

    python tools/skyrim_paths.py [--json]        exit 0, or 2 when the game folder does not show the edition
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # tools/, for the guard's paths module
# The folder names (SE/AE including its GOG and Epic folders, VR, LE). ONE list, owned by the guard: a second copy
# here would drift from the one the guard uses. game_folders() orders it by the runtime of the game folder.
from skyguard.paths import GAME_FOLDERS, game_folders, runtime_of  # noqa: E402,F401


PRODUCT_VERSION_KEY = "ProductVersion".encode("utf-16-le") + b"\0\0"
VERSION_TEXT = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def exe_version(path: Path):
    """Return the executable's ProductVersion triple, or None when unreadable.

    SkyrimVR reports its runtime in ProductVersion even when the fixed version
    resource reports 1.0.0.0.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None
    at = data.find(PRODUCT_VERSION_KEY)
    if at < 0:
        return None
    pos = at + len(PRODUCT_VERSION_KEY)
    while (pos + 1 < len(data) and data[pos:pos + 2] == b"\0\0"
           and (pos - at) < len(PRODUCT_VERSION_KEY) + 4):
        pos += 2
    end = pos
    while end + 1 < len(data) and data[end:end + 2] != b"\0\0" and end - pos < 64:
        end += 2
    match = VERSION_TEXT.match(data[pos:end].decode("utf-16-le", "replace"))
    return tuple(int(part) for part in match.groups()) if match else None


def _all_recorded(key: str) -> list:
    """What setup wrote down for KEY in skyrim-paths.env."""
    try:
        from skyguard import paths
        return list(paths.read_install(str(Path(__file__).resolve().parent.parent), {}).values(key))
    except (ImportError, OSError, ValueError):
        return []


def _recorded(key: str) -> str:
    return next(iter(_all_recorded(key)), "")


WITHOUT_MO2_MODS = "--without-mo2-mods"          # the launchers' option: the test is meant to run without them


def inside_mo2() -> bool:
    """Was this process started through Mod Organizer 2? Then its virtual Data folder reaches what this process starts."""
    if sys.platform != "win32":
        return False
    import ctypes
    find = ctypes.WinDLL("kernel32").GetModuleHandleW
    find.restype = ctypes.c_void_p
    return any(find(name) for name in ("usvfs_x64.dll", "usvfs_x86.dll"))


def _mo2_mods() -> list:
    """The mods folders of the Mod Organizer 2 instances this install uses, as named by the environment or by setup."""
    named = os.environ.get("SKYRIM_MO2_MODS")
    return [folder for value in ([named] if named else _all_recorded("SKYRIM_MO2_MODS")) for folder in value.split(os.pathsep) if folder]


def mo2_mods_missing() -> str:
    """Why a game started from its own folder would be the wrong test here, or "". Mod Organizer 2 shows its mods only to
    programs it starts itself, so the game would run without them, and the result would look like any other."""
    mods = [folder for folder in _mo2_mods() if Path(folder).is_dir()]
    if not mods or inside_mo2():
        return ""
    return ("this install uses Mod Organizer 2 ({}), and this launcher starts the game from its own folder: none of those mods "
            "would be loaded. A test with them has to start the game through Mod Organizer 2. A separate mod, Skyrim Autotest, does "
            "that (https://www.nexusmods.com/skyrimspecialedition/mods/194830); this toolkit has not tested it. If the test does not "
            "need those mods, or this was started from inside Mod Organizer 2, add {}".format(", ".join(mods), WITHOUT_MO2_MODS))


def mo2_gone() -> str:
    """A note when Mod Organizer 2 was recorded but is not where it was: whether mods would be missing cannot be told then."""
    named = _mo2_mods()
    if not named or any(Path(folder).is_dir() for folder in named):
        return ""
    return ("note: setup recorded Mod Organizer 2 mods in {}, which is not there now. If you still use them, this test runs without "
            "them; otherwise run setup again to clear the record".format(", ".join(named)))


def mo2_folders(environ):
    """Enabled MO2 mod folders (highest priority first) and overwrite, from the toolkit's paths file. Empty off MO2."""
    from skyguard import paths as sg_paths
    cfg = sg_paths.read_install(str(TOOLKIT_ROOT), environ)
    mods, overwrite = cfg.first("SKYRIM_MO2_MODS"), cfg.first("SKYRIM_MO2_OVERWRITE")
    profile = cfg.first("SKYRIM_LOADORDER_DIR")
    if not mods:
        return [], None
    folders = []
    modlist = Path(profile) / "modlist.txt" if profile else None
    if modlist is not None and modlist.is_file():
        for line in modlist.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            if line.startswith("+"):
                folders.append(Path(mods) / line[1:].strip())
    else:
        return None, "MO2 is configured but its profile modlist.txt was not found: enabled mods unknown"
    if overwrite:
        folders.insert(0, Path(overwrite))
    return folders, None


def runtime_file(rel, environ=None) -> Path | None:
    """The newest copy of Data/<rel> that the game can have written, or None. A game started through Mod Organizer 2
    writes a new file into overwrite, or over the copy in an enabled mod, and never into the real Data, where an older
    one can be left. Raises ValueError like game_root()."""
    from skyguard import paths as sg_paths
    env = os.environ if environ is None else environ
    root, _ = game_root(env)
    folders = [root / "Data"] + (mo2_folders(env)[0] or [])
    overwrite = sg_paths.read_install(str(TOOLKIT_ROOT), env).first("SKYRIM_MO2_OVERWRITE")
    if overwrite:                                    # mo2_folders() lists nothing when the enabled mods are unknown
        folders.append(Path(overwrite))
    newest, newest_time = None, None
    for path in (folder / rel for folder in folders):
        try:
            written = path.stat().st_mtime_ns if path.is_file() else None
        except OSError:
            continue
        if written is not None and (newest_time is None or written > newest_time):
            newest, newest_time = path, written
    return newest


def _windows_folder(csidl: int) -> str:
    if sys.platform != "win32":
        return ""
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    return buf.value if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 else ""


def my_games() -> Path:
    """The root Bethesda writes under: Documents/My Games, where Documents can be redirected (OneDrive, a moved or
    localized folder), so a leftover <profile>/Documents does not win. Recorded by setup, else as Windows reports it."""
    recorded = os.environ.get("SKYRIM_DOCUMENTS_DIR") or _recorded("SKYRIM_DOCUMENTS_DIR")
    # A game folder that still exists: a moved Documents leaves a stale record, and a hand-set `.../Documents` has no game
    # folder at its end, so its parent is not My Games.
    if recorded and Path(recorded).is_dir() and Path(recorded).name.lower().startswith("skyrim"):
        return Path(recorded).parent
    profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    real_profile = _windows_folder(0x28)            # CSIDL_PROFILE: a test's fake profile keeps its own Documents
    if real_profile and os.path.normcase(real_profile) == os.path.normcase(profile):
        documents = _windows_folder(0x05)           # CSIDL_PERSONAL
        if documents:
            return Path(documents) / "My Games"
    return Path(profile) / "Documents" / "My Games"


def _game_runtime(environ=None) -> str:
    try:
        root, _ = game_root(environ)
    except ValueError:
        return ""
    return runtime_of(str(root))


def runtime_folders(environ=None) -> tuple[str, ...]:
    """GAME_FOLDERS ordered by the runtime of this install's game folder."""
    return game_folders(_game_runtime(environ))


def find_game_dir(subpath: str, base: Path | None = None,
                  games: tuple[str, ...] | None = None):
    """Return (chosen, others) for <base>/<game>/<subpath>, trying `games` in order (default: runtime_folders()).

    `others` is every rival that also exists, for callers that report an ambiguous choice.
    """
    if games is None:
        games = runtime_folders()
    root = Path(base) if base is not None else my_games()
    existing = [root / g / subpath for g in games if (root / g / subpath).is_dir()]
    if not existing:
        # Name a real location even when nothing exists, so the error that
        # follows points somewhere the user can actually go and look.
        return root / games[0] / subpath, []
    return existing[0], existing[1:]


def resolve_dir(env_var: str, subpath: str, base: Path | None = None):
    """find_game_dir, with an environment override and a warning when ambiguous."""
    override = os.environ.get(env_var)
    if override:
        return Path(override), []

    root = Path(base) if base is not None else my_games()
    runtime = _game_runtime()
    games = game_folders(runtime)
    chosen, others = find_game_dir(subpath, base=root, games=games)
    runtime_decided = runtime == "vr" and chosen == root / games[0] / subpath
    if others and not runtime_decided:
        lines = ["[skyrim_paths] more than one candidate exists; using:",
                 f"  {chosen}"]
        lines += [f"  ignoring: {o}" for o in others]
        lines += ["  They can belong to different installs, and the wrong one",
                  f"  reads perfectly. If this picked wrong, set {env_var}."]
        if not runtime:
            lines += ["  Set SKYRIM_GAME_ROOT to choose by runtime."]
        print("\n".join(lines), file=sys.stderr)
    return chosen, others


# ---------------------------------------------------------------------------
# The game folder, and 7-Zip
# ---------------------------------------------------------------------------
TOOLKIT_ROOT = Path(__file__).resolve().parent.parent


def game_root(environ=None, toolkit: Path | None = None):
    """(game folder, where the answer came from) -- the same precedence the guard's tool lookups use.

    1. $SKYRIM_GAME_ROOT;
    2. SKYRIM_GAME_ROOT in the toolkit's skyrim-paths.env (written by setup.sh; the legacy
       .claude/skyrim-paths.env when the root file is absent), read as DATA by the guard's own reader
       (tools/skyguard/paths.py), never sourced;
    3. the folder the toolkit is installed in -- the toolkit is extracted into the game folder.

    A paths file that cannot be read, or that names SKYRIM_GAME_ROOT in a form the reader refuses, raises
    ValueError rather than falling through to (3): a silent fallback would quietly answer about a different
    folder than the one the user configured.
    """
    from skyguard import paths as sg_paths     # tools/ is on sys.path whenever this module is importable

    env = os.environ if environ is None else environ
    root = Path(toolkit) if toolkit is not None else TOOLKIT_ROOT
    try:
        cfg = sg_paths.read_install(str(root), env)
    except (OSError, ValueError) as e:
        raise ValueError(f"cannot read {sg_paths.PATHS_FILE} in {root}: {e}") from e
    if env.get("SKYRIM_GAME_ROOT"):
        return Path(env["SKYRIM_GAME_ROOT"]), "SKYRIM_GAME_ROOT"
    if any(key == "SKYRIM_GAME_ROOT" for _, key in cfg.malformed):
        raise ValueError(f"{sg_paths.PATHS_FILE} in {root} sets SKYRIM_GAME_ROOT in a form that cannot be read "
                         "(see tools/skyguard/paths.py); fix it or set $SKYRIM_GAME_ROOT")
    value = cfg.first("SKYRIM_GAME_ROOT")
    if value:
        return Path(value), cfg.source or sg_paths.PATHS_FILE
    return root, "the toolkit folder"


def store_of(root) -> str:
    """The store this game folder came from, by the files that setup.sh looks for, in the same order; "" when unknown."""
    root = Path(root)
    if (root / "steam_api64.dll").is_file():        # first: a mod can bring a stray file of another store
        return "Steam"
    if (root / "Galaxy64.dll").is_file() or any(root.glob("goggame-*.info")):
        return "GOG"
    if (root / "EOSSDK-Win64-Shipping.dll").is_file():
        return "Epic"
    return "Microsoft Store" if (root / "appxmanifest.xml").is_file() else ""


def describe(environ=None) -> dict:
    """Edition, exact version, store and mod manager of this install. The first three are read from the game folder each
    time, because the store can update the game at any time. Mod Organizer 2 leaves no trace there: it is the one setup
    recorded, as long as its mods folder still exists. What cannot be told is "", and with a broken paths file that is
    all of it."""
    from skyguard import paths as sg_paths
    env = os.environ if environ is None else environ
    found = dict.fromkeys(("edition", "version", "store", "manager"), "")
    try:
        root, _ = game_root(env)
        mo2 = sg_paths.read_install(str(TOOLKIT_ROOT), env).first("SKYRIM_MO2_MODS")
    except (OSError, ValueError):
        return found
    runtime = runtime_of(str(root))
    if runtime:
        version = exe_version(root / ("SkyrimVR.exe" if runtime == "vr" else "SkyrimSE.exe"))
        found["version"] = ".".join(map(str, version)) if version else ""
        # SE and AE share one program name: only the version tells them apart.
        found["edition"] = ("VR" if runtime == "vr" else "SE or AE" if not version
                            else "AE" if version >= (1, 6) else "SE")
    found["store"] = store_of(root)
    found["manager"] = ("Mod Organizer 2" if mo2 and Path(mo2).is_dir()
                        else "Vortex" if (root / "Data" / "vortex.deployment.json").is_file() else "none detected")
    return found


def in_words(found: dict) -> str:
    """describe() as one line, or "" when the edition is unknown."""
    if not found["edition"]:
        return ""
    manager = "no mod manager detected" if found["manager"] == "none detected" else found["manager"]
    return " ".join(filter(None, ("Skyrim", found["edition"], found["version"],
                                  found["store"] and "({})".format(found["store"])))) + ", " + manager


# Console builds, in preference order: 7z (Windows 7-Zip, p7zip's full build), 7zz (7-Zip's own Linux/macOS
# build), 7za (the standalone console build).
SEVENZIP_NAMES = ("7z", "7zz", "7za")


def find_7zip(environ=None):
    """(path or None, how it was found -- or, when None, what to do about it).

    $SEVENZIP wins and is never second-guessed: if it names no file the answer is None, not a fallback to
    some other 7-Zip, because the user asked for that one. Then PATH, then the Program Files defaults.
    """
    import shutil

    env = os.environ if environ is None else environ
    override = env.get("SEVENZIP")
    if override:
        if Path(override).is_file():
            return str(override), "SEVENZIP"
        return None, f"SEVENZIP is set to {override}, which is not a file"
    search = env.get("PATH")
    for name in SEVENZIP_NAMES:
        hit = shutil.which(name, path=search)
        if hit:
            return hit, f"PATH ({name})"
    bases = [env.get(v) for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")]
    bases = [b for b in bases if b] or ["C:/Program Files"]
    for base in dict.fromkeys(bases):
        exe = Path(base) / "7-Zip" / "7z.exe"
        if exe.is_file():
            return str(exe), "Program Files"
    return None, ("7-Zip not found: install 7-Zip 26.00 (docs/installing-tools.md, Pinned downloads), "
                  "put 7z / 7zz / 7za on PATH, or set SEVENZIP to its full path")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Which Skyrim this is: edition, exact version, store and mod manager.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    found = describe()
    if args.json:
        print(json.dumps(found))
    elif found["edition"]:
        print(in_words(found))
    if not found["edition"]:
        print("the edition could not be read from the game folder", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
