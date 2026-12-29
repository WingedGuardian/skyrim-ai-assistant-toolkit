"""Keep a headless test run from changing SkyrimNet's databases.

A test game loads a copy of a real save, and SkyrimNet opens the database for that save's ID, so the test can add or
delete the player's memories (a test that answers SkyrimNet's "Delete History" prompt erases the history after that
save's point). The run's lifecycle therefore backs the database folder up before anything changes, and puts it back
after the game exits.

- Files are copied, never opened by SQLite: no reader takes a lock on a database the game might use.
- Every call takes `idle`, a function that raises while the game runs. It is called before the first
  file is touched and again just before the files are replaced, so nothing here runs beside a game.
- Nothing SkyrimNet is installed: every call is a no-op.
- Nothing is deleted. What the run left is copied or moved into a `kept` folder before the backup goes back.
- The mods built on SkyrimNet keep playthrough state in files shared by every save too: IntelEngine, RumourEngine and
  STFU. Those files, and the settings a running game rewrites (SkyrimNet.yaml, IntelEngine's settings.yaml and
  factions.yaml), are backed up and restored the same way (ADDON_DIRS). Their names carry the folder
  ("RumourEngine/data/x.db"); SkyrimNet's own databases keep plain names, as in records written before 4.7, which cover
  those alone and still restore.
- A late restore (after a crash) could follow the player's own play. Unless the caller knows the test setup was in
  place the whole time (`session_intact`: normal play was impossible), `restore` refuses with Held when a file
  changed after the test game was last seen (`last_seen`), and the caller asks the user.
"""
import fnmatch
import hashlib
import os
from pathlib import Path
import shutil
import time

DB_DIR = Path("Data/SKSE/Plugins/SkyrimNet/data")
PLUGINS_DIR = Path("Data/SKSE/Plugins")
# (folder under PLUGINS_DIR, file names; several separated by "|"). Where a folder also holds files a mod installs, only
# the ones the game writes are named: a mod updated after a crashed test must not be put back to its older version.
# Loading an older save makes IntelEngine write that save's values into its settings, so they are named too.
ADDON_DIRS = [("IntelEngine/data", "*"), ("IntelEngine", "*_state.json"), ("RumourEngine/data", "*"), ("STFU/data", "*"),
              ("SkyrimNet/config/plugins/IntelEngine", "settings.yaml|factions.yaml"),
              ("SkyrimNet/config", "SkyrimNet.yaml")]
# SkyrimNet may finish a write just after the last sighting of the game; later than this counts as someone else's.
SEEN_MARGIN_S = 120
PART = ".restore-part"


class Held(RuntimeError):
    """The database changed after the test game was last seen: restoring could undo the player's own play."""

    def __init__(self, message, late):
        super().__init__(message)
        self.late = late


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _files(folder, pattern="*"):
    """{name: path}, none for a missing folder. A staged copy an interrupted restore left counts under the name it is for."""
    if not folder.is_dir():
        return {}
    return {p.name: p for p in folder.iterdir() if p.is_file() and any(
        fnmatch.fnmatch(p.name[:-len(PART)] if p.name.endswith(PART) else p.name, name) for name in pattern.split("|"))}


def _plain(path):
    return os.path.normcase(os.path.realpath(path))


def _settings(key):
    """A text file that anyone can edit, also while no game can run."""
    return key.endswith(".yaml")


def _move(src, dst):
    """Move a file aside, across drives too: the kept folder may be on another drive than the game (os.replace then
    fails with WinError 17, and every later restore failed the same way)."""
    shutil.move(str(src), str(dst))


def _replace(src, dst, tries=6):
    """os.replace inside a database folder, retried briefly while another program (antivirus, the indexer) holds the
    target; a game holding it keeps refusing, which leaves the restore for the next `off` to finish."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.25)


def _groups(record):
    """[(label, folder, {name: digest}, pattern)]: SkyrimNet's database folder first (label None), then each add-on."""
    out = [(None, Path(record["folder"]), record["files"], "*")]
    for g in record.get("more", []):
        out.append((g["label"], Path(g["folder"]), g["files"], g.get("pattern", "*")))
    return out


def _key(label, name):
    return name if label is None else label + "/" + name


def _where(record, key):
    """(folder, name, backup digest or None, kept sub-folder) for a name from changed()."""
    for label, folder, files, _ in _groups(record):
        if label is None:
            if "/" not in key:
                return folder, key, files.get(key), ""
        elif key.startswith(label + "/") and "/" not in key[len(label) + 1:]:
            name = key[len(label) + 1:]
            return folder, name, files.get(name), label
    raise KeyError(key)


def _backup_folder(folder, store, pattern="*", originals=None):
    files, found = {}, {path: path for path in _files(folder, pattern).values()}
    for path, copy in (originals or {}).items():
        if _plain(path.parent) == _plain(folder) and any(fnmatch.fnmatch(path.name, one) for one in pattern.split("|")):
            found = {live: source for live, source in found.items() if _plain(live) != _plain(path)}
            if copy is not None:
                found[path] = copy
    for live, path in sorted(found.items()):
        name, path = live.name, Path(path)
        digest = _sha(path)
        kept = store / digest
        if not kept.is_file() or _sha(kept) != digest:
            part = store / (digest + ".part")
            shutil.copyfile(path, part)
            if _sha(part) != digest:
                part.unlink()
                raise RuntimeError("Playthrough data backup did not verify: " + str(path))
            os.replace(part, kept)
        if _sha(path) != digest:
            raise RuntimeError("Playthrough data changed while it was backed up: " + str(path))
        files[name] = digest
    return files


def take(root, store, idle, originals=None):
    """Back up every file directly in SkyrimNet's data folder and in each add-on folder into `store`
    (content-addressed, so unchanged files cost no space on later runs). Returns the record to keep with the session,
    or None when SkyrimNet is not installed. Raises if a game runs or any copy does not verify: the caller must not
    start the run. A folder that is not there yet is recorded as empty: what the test's first launch puts into it is the
    test's. ORIGINALS: {path: its copy, or None when it did not exist} of the files the run's queue turn has backed up. They
    hold the test's version by now, so the turn's copy is taken instead."""
    folder = Path(root) / DB_DIR
    if not folder.parent.is_dir():
        return None
    originals = {Path(path): copy for path, copy in (originals or {}).items()}
    idle()
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    files = _backup_folder(folder, store, originals=originals)
    more = []
    for rel, pattern in ADDON_DIRS:
        sub = Path(root) / PLUGINS_DIR / rel
        more.append({"label": rel, "folder": str(sub), "pattern": pattern,
                     "files": _backup_folder(sub, store, pattern, originals)})
    idle()  # a game that started while this copied may have changed what was read: refuse the run
    return {"folder": str(folder), "store": str(store), "files": files, "more": more, "taken_at": time.time()}


def state(record):
    """{name: sha256} of every file in the folders now: what a held decision is about."""
    out = {}
    for label, folder, _, pattern in _groups(record):
        out.update({_key(label, n): _sha(f) for n, f in sorted(_files(folder, pattern).items())})
    return out


def changed(record):
    """(names whose content differs from the backup or that are gone, names the run added)."""
    differ, extra = [], []
    for label, folder, files, pattern in _groups(record):
        now = _files(folder, pattern)
        differ += [_key(label, n) for n, d in files.items() if n not in now or _sha(now[n]) != d]
        extra += [_key(label, n) for n in set(now) - set(files)]
    return sorted(differ), sorted(extra)


def restore(record, kept_dir, idle, last_seen=None, force=False, session_intact=False, on_first_change=None):
    """Put the backup back. Without `force`, a changed file newer than `last_seen` (epoch seconds) plus SEEN_MARGIN_S
    raises Held and changes nothing; `session_intact` vouches for what only a game writes. Returns what was done.

    Order: keep copies of what the run left, stage and verify every backup copy beside its target, then move the
    run's extra files aside and replace. An interruption leaves the folders for the next restore to finish (a
    leftover staged copy is just another extra file); nothing is lost on the way. `on_first_change` is called
    just before the first file is moved or replaced: a failure before it changed nothing."""
    if not record:
        return {"skyrimnet": "not installed"}
    idle()
    store = Path(record["store"])
    differ, extra = changed(record)
    if not differ and not extra:
        return {"restored": False, "unchanged": True}
    for _, _, files, _ in _groups(record):
        for name, digest in files.items():
            backup = store / digest
            if not backup.is_file() or _sha(backup) != digest:
                raise RuntimeError("SkyrimNet database backup missing or corrupt: " + str(backup))
    if not force and last_seen is not None:
        late = []
        for k in differ + extra:
            folder, name, _, _ = _where(record, k)
            if name.endswith(PART):
                continue  # a staged copy an interrupted restore left is this tool's own file, never late play
            if session_intact and not _settings(k):
                continue
            if (folder / name).is_file() and (folder / name).stat().st_mtime > last_seen + SEEN_MARGIN_S:
                late.append(k)
        if late:
            raise Held("SkyrimNet's database, or a file of a mod built on it, changed after the test game was last seen ({}): "
                       "{}. Restoring could undo your own play, so it was left as it is.".format(
                           time.strftime("%Y-%m-%d %H:%M", time.localtime(last_seen)), ", ".join(late)), late)
    kept_dir = Path(kept_dir)
    kept_dir.mkdir(parents=True, exist_ok=True)
    for k in differ:
        folder, name, _, sub = _where(record, k)
        if (folder / name).is_file():
            (kept_dir / sub).mkdir(parents=True, exist_ok=True)
            shutil.copy2(folder / name, kept_dir / sub / name)
            if _sha(kept_dir / sub / name) != _sha(folder / name):
                raise RuntimeError("Could not keep the run's copy of " + k + "; nothing restored")
    staged = []
    for k in differ:
        folder, name, digest, _ = _where(record, k)
        part = folder / (name + PART)
        shutil.copyfile(store / digest, part)
        if _sha(part) != digest:
            raise RuntimeError("Staged copy of " + k + " did not verify; nothing replaced")
        staged.append((part, folder / name))
    idle()  # last check before any file is replaced
    if on_first_change:
        on_first_change()
    for k in extra:  # a file the run created (a database, a journal): moved aside, never deleted
        folder, name, _, sub = _where(record, k)
        if not name.endswith(PART):
            (kept_dir / sub).mkdir(parents=True, exist_ok=True)
            _move(folder / name, kept_dir / sub / name)
    for part, target in staged:
        _replace(part, target)
    for k in extra:  # a staged copy left by an earlier interrupted restore
        folder, name, _, sub = _where(record, k)
        if name.endswith(PART) and (folder / name).is_file():
            (kept_dir / sub).mkdir(parents=True, exist_ok=True)
            _move(folder / name, kept_dir / sub / name)
    differ_after, extra_after = changed(record)
    if differ_after or extra_after:
        raise RuntimeError("SkyrimNet database restore did not verify: " + ", ".join(differ_after + extra_after))
    return {"restored": True, "changed": differ, "moved_aside": [n for n in extra], "kept": str(kept_dir)}


def keep(record, kept_dir, idle):
    """The user chose to keep the databases as they are now: copy what differs from the backup, change nothing."""
    if not record:
        return {"skyrimnet": "not installed"}
    idle()
    differ, extra = changed(record)
    kept_dir = Path(kept_dir)
    kept_dir.mkdir(parents=True, exist_ok=True)
    for k in differ + extra:
        folder, name, _, sub = _where(record, k)
        if name.endswith(PART):
            continue
        if (folder / name).is_file():
            (kept_dir / sub).mkdir(parents=True, exist_ok=True)
            shutil.copy2(folder / name, kept_dir / sub / name)
            if _sha(kept_dir / sub / name) != _sha(folder / name):
                raise RuntimeError("Could not keep a verified copy of " + k + "; nothing changed")
    for k in extra:  # a staged copy an interrupted restore left is this tool's, not the mod's: out of its folder
        folder, name, _, sub = _where(record, k)
        if name.endswith(PART) and (folder / name).is_file():
            (kept_dir / sub).mkdir(parents=True, exist_ok=True)
            _move(folder / name, kept_dir / sub / name)
    return {"restored": False, "kept_current": True, "changed": differ, "added": extra, "copy": str(kept_dir)}
