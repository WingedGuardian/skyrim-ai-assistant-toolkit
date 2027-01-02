#!/usr/bin/env python3
"""Mirror settled vault history and restore a version into a new scratch folder.

The mirror is for the day the vault's own disk fails, so one damaged record never stops the others: it is left out and
reported, and a version the mirror already holds stays in every later snapshot. Nothing in a mirror is ever removed or
replaced."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from tempfile import TemporaryDirectory

from modding_harness import durable
from modding_harness.locking import exclusive
from modding_harness.preservation import SaveStore
from save_vault import _event_time, busy, config_root, default_root, DEFAULT_RESERVE_GB


SUFFIXES = {"saves": (".ess", ".skse"), "config": (".ini",)}
SNAPSHOT_NAME = re.compile(r"[0-9]{12}\.json\Z")
DAMAGE = (OSError, ValueError, KeyError, TypeError)     # what reading a damaged record can raise
RESTORE_NOTE = """This folder is a copy of a Skyrim save vault, made by the Skyrim AI Assistant Toolkit.
You can get your saves back from this folder alone. The PC it was made on is not needed, but the system must be the same:
a copy made on Windows can only be read on Windows, and one made on Linux only on Linux (a Steam Deck is Linux).

1. Install Python 3.10 or newer (python.org).
2. Download the newest release zip from
   https://github.com/WingedGuardian/skyrim-ai-assistant-toolkit/releases
   and unpack it into a new folder. Skyrim does not have to be installed.
3. Open a command prompt in that folder and list the versions of a save. The newest is last:

   python tools/save_vault_mirror.py status --mirror "PATH OF THIS FOLDER" --name "Quicksave0"

4. Restore one of them, by the ID in the second column, into a folder that does not exist yet:

   python tools/save_vault_mirror.py restore --mirror "PATH OF THIS FOLDER" --id ID --to "NEW FOLDER" --apply

   For a settings file such as SkyrimPrefs, add --kind config.

The files are then in the folder "restored" inside the new folder. Copy them into your Saves folder while the game is
closed. Keep each .ess together with its .skse file.
"""


class MirrorDeferred(OSError):
    """The mirror can safely retry when the source is available or quiet."""


def plain(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"expected a plain {'directory' if directory else 'file'}: {path}")
    return info


def separate(first, second):
    try:
        first, second = first.resolve(), second.resolve()
    except OSError:                    # a dying disk: compare the two as they are written
        first, second = Path(os.path.abspath(first)), Path(os.path.abspath(second))
    if first.is_relative_to(second) or second.is_relative_to(first):
        raise ValueError(f"overlapping vault, mirror or restore roots: {first} and {second}")


def make_directory(path):
    if not path.parent.is_dir():
        raise ValueError(f"destination parent must already exist: {path.parent}")
    path.mkdir(exist_ok=True)
    plain(path, directory=True)


def validate_destination(path, roots, device=lambda path: path.stat().st_dev):
    plain(path.parent, directory=True)
    anchor = path if os.path.lexists(path) else path.parent
    plain(anchor, directory=True)
    for root in roots.values():
        plain(root, directory=True)
        separate(root, path)
        if device(anchor) == device(root):
            raise ValueError(f"choose another volume for the mirror; this destination shares {root}")


def snapshot_paths(mirror):
    directory = mirror / "snapshots"
    if not os.path.lexists(directory):
        return []
    plain(directory, directory=True)
    return sorted(path for path in directory.iterdir() if SNAPSHOT_NAME.fullmatch(path.name))


def read_snapshot(mirror, number=None):
    plain(mirror, directory=True)
    paths = snapshot_paths(mirror)
    if number is not None:
        paths = [path for path in paths if path.stem == number]
    if not paths:
        raise FileNotFoundError("no complete mirror snapshot matches")
    path = paths[-1]
    plain(path)
    data = json.loads(path.read_bytes())
    if (not isinstance(data, dict) or data.get("schemaVersion") != 1 or data.get("snapshot") != path.stem
            or not isinstance(data.get("versions"), list)):
        raise ValueError("invalid mirror snapshot")
    if not all(valid_entry(entry) for entry in data["versions"]):
        raise ValueError("invalid version in mirror snapshot")
    return data


def valid_entry(entry):
    required = ("kind", "id", "time", "stem", "folder", "transaction", "transactionSha256")
    return (isinstance(entry, dict) and all(isinstance(entry.get(key), str) for key in required)
            and entry["kind"] in SUFFIXES and Path(entry["folder"]).is_absolute())


def writer_check(is_busy):
    if is_busy():
        raise MirrorDeferred("the game or SteamVR is running, or its status could not be determined")


class Catalog:
    """What the vaults hold now: versions {(kind, id): entry}, the stored objects {(folder, name): (source, digest, size)},
    the objects each version needs, and every record that could not be used as (kind, id or None, reason)."""

    def __init__(self):
        self.versions, self.objects, self.needs, self.skipped, self.missing = {}, {}, {}, [], {}

    def skip(self, kind, version, reason):
        self.skipped.append((kind, version if isinstance(version, str) else None, "{}: {}".format(kind, reason)))

    def add(self, kind, store, event):
        records, tx_file, tx_hash = transaction_records(store, event["transaction"], kind)
        key = (kind, event["id"])
        if key in self.versions:
            raise ValueError("another version has the same id")
        objects = {("transactions", tx_file.name): (tx_file, tx_hash, tx_file.stat().st_size)}
        for suffix, rec in records.items():
            member = event.get(suffix[1:])
            if rec["missing"] != (member is None):
                raise ValueError("event and transaction disagree about a missing member")
            if member is not None:
                if (member["sha256"], member["size"]) != (rec["sha256"], rec["size"]):
                    raise ValueError("event and transaction disagree about member bytes")
                digest = rec["sha256"]
                objects["blobs", digest] = (store.root / "blobs" / digest, digest, rec["size"])
        for name, row in objects.items():
            if self.objects.get(name, row)[1:] != row[1:]:
                raise ValueError(f"conflicting vault records for {name[1]}")
        kept_at = event["time"]
        if event["event"] == "import" and isinstance(event.get("legacy_time"), str) and event["legacy_time"]:
            kept_at = event["legacy_time"]                 # when the save was backed up, not when it was imported
        entry = {"kind": kind, "id": event["id"], "time": kept_at, "stem": event["stem"], "folder": event["folder"],
                 "transaction": event["transaction"], "transactionSha256": tx_hash}
        if not valid_entry(entry):
            raise ValueError("incomplete version event")
        self.objects.update(objects)
        self.needs[key] = set(objects)
        self.versions[key] = entry

    def may_hide(self, kind, version):
        """Can a record that was skipped, or a vault that is gone, be the one of this version?"""
        return kind in self.missing or any(k == kind and v in (None, version) for k, v, _ in self.skipped)


def read_catalog(roots):
    """Read complete event prefixes and the immutable transactions they name."""
    catalog = Catalog()
    catalog.missing = {kind: root for kind, root in roots.items() if not os.path.lexists(root)}
    for kind, root in roots.items():
        if kind in catalog.missing:
            continue
        events = root / "events"
        store = SaveStore(root, destination=root / "store")
        plain(events, directory=True)
        journals = sorted(events.glob("*.jsonl"))
        for path in journals:
            try:
                size = plain(path).st_size
                with path.open("rb") as stream:
                    data = stream.read(size)
            except DAMAGE as exc:
                catalog.skip(kind, None, f"journal {path.name} cannot be read: {exc}")
                continue
            if path == journals[-1] and (len(data) != size or (data and not data.endswith(b"\n"))):
                raise MirrorDeferred(f"an event journal changed or has an incomplete tail: {path.name}. The save vault's "
                                     "watcher completes it when it starts or keeps the next save")
            for number, line in enumerate(data.splitlines(), 1):
                if not line.strip():
                    continue
                event = {}
                try:
                    event = json.loads(line)
                    if event.get("event") in {"version", "import"}:
                        catalog.add(kind, store, event)
                except (*DAMAGE, AttributeError) as exc:        # AttributeError: a line that is no JSON object
                    version = event.get("id") if isinstance(event, dict) else None
                    catalog.skip(kind, version, "{} line {}: {}: {}".format(path.name, number, type(exc).__name__, exc))
    return catalog


def transaction_records(store, transaction, kind):
    if not isinstance(transaction, str) or re.fullmatch(r"[0-9a-f]{32}", transaction) is None:
        raise ValueError("invalid vault transaction ID")
    plain(store.root, directory=True)
    plain(store.root / "transactions", directory=True)
    plain(store.root / "blobs", directory=True)
    path = store.root / "transactions" / (transaction + ".json")
    plain(path)
    before = durable.identity(path)
    document = store.inspect(transaction)
    digest = durable.digest(path)
    if durable.identity(path) != before:
        raise ValueError("vault transaction changed while reading it")
    if len(document["groups"]) != 1:
        raise ValueError("expected one logical version per vault transaction")
    members = document["groups"][0]["members"]
    records = {Path(rec["path"]).suffix.casefold(): rec for rec in members}
    if len(members) != len(SUFFIXES[kind]) or set(records) != set(SUFFIXES[kind]):
        raise ValueError("transaction does not describe the expected save pair or INI")
    if all(rec["missing"] for rec in members):
        raise ValueError("transaction has no recoverable members")
    return records, path, digest


def verify_file(path, digest, size):
    if plain(path).st_size != size or durable.digest(path) != digest:
        raise ValueError(f"existing mirror data failed SHA-256 verification: {path}")


def keep_mirrored(mirror, previous, catalog):
    """Put back into the catalog every version of the last snapshot whose own record can no longer be read, after the
    mirror's copy of it was verified. Returns how many."""
    store, kept = SaveStore(mirror, destination=mirror / "store"), 0
    for entry in previous["versions"]:
        key = (entry["kind"], entry["id"])
        if catalog.versions.get(key) == entry:
            continue
        if key in catalog.versions or not catalog.may_hide(*key):
            raise ValueError("source history is missing or differs from a published snapshot ({} {}): use a new mirror "
                             "folder; this one stays restorable".format(entry["stem"], entry["id"]))
        records, _, digest = transaction_records(store, entry["transaction"], entry["kind"])
        if digest != entry["transactionSha256"]:
            raise ValueError("mirrored transaction differs from its snapshot")
        for rec in records.values():
            if not rec["missing"]:
                verify_file(store.root / "blobs" / rec["sha256"], rec["sha256"], rec["size"])
        catalog.versions[key], catalog.needs[key] = entry, set()
        kept += 1
    return kept


def intact(path, digest, size):
    try:
        return plain(path).st_size == size and durable.digest(path) == digest
    except (OSError, ValueError):
        return False


def publish_snapshot(mirror, catalog, reserve, is_busy):
    """Returns (snapshot number, objects copied, versions in it that only the mirror still has)."""
    paths = snapshot_paths(mirror)
    previous = read_snapshot(mirror) if paths else None
    only_here = keep_mirrored(mirror, previous, catalog) if previous else 0
    store = mirror / "store"
    make_directory(store)
    for folder in ("blobs", "transactions"):
        make_directory(store / folder)
    pending = []
    for name, (src, digest, size) in catalog.objects.items():
        dest = store.joinpath(*name)
        if os.path.lexists(dest):
            verify_file(dest, digest, size)
        else:
            pending.append((name, src, dest, digest, size))
    planned = len(json.dumps(list(catalog.versions.values()))) + 1024
    if shutil.disk_usage(mirror).free < reserve + sum(row[4] for row in pending) + planned:
        raise ValueError("insufficient destination space for verified data and reserve")
    lost = {}
    with TemporaryDirectory(prefix=".mirror-staging-", dir=mirror) as stage:
        candidate = Path(stage) / "object"
        for name, src, dest, digest, size in pending:
            try:
                plain(src)
                info = durable.copy_verified(src, candidate)
                if (info["sha256"], info["size"]) != (digest, size):
                    raise ValueError(f"source object differs from its vault record: {src.name}")
            except (OSError, ValueError) as exc:
                if intact(src, digest, size):
                    raise                                  # the source is fine, so it is the mirror's disk
                lost[name] = str(exc)
                candidate.unlink(missing_ok=True)
                continue
            durable.publish_new(candidate, dest)
    for key in [key for key, names in catalog.needs.items() if names & lost.keys()]:
        entry = catalog.versions.pop(key)
        if previous and entry in previous["versions"]:
            raise ValueError("a mirrored version lost its data here and in the vault ({} {}): use a new mirror folder"
                             .format(entry["stem"], entry["id"]))
        reason = next(lost[name] for name in catalog.needs[key] if name in lost)
        catalog.skip(*key, "{} {}: {}".format(entry["stem"], entry["id"], reason))
    versions = [catalog.versions[key] for key in sorted(catalog.versions)]
    if not versions:
        raise ValueError("no version could be read: " + catalog.skipped[0][2])
    if is_busy():
        raise ValueError("game or SteamVR activity appeared before snapshot publication; retry when idle")
    if previous and versions == previous["versions"]:
        return previous["snapshot"], len(pending) - len(lost), only_here
    number = f"{int(paths[-1].stem) + 1 if paths else 1:012d}"
    make_directory(mirror / "snapshots")
    durable.atomic_json(mirror / "snapshots" / (number + ".json"),
                        {"schemaVersion": 1, "snapshot": number, "versions": versions})
    return number, len(pending) - len(lost), only_here


def leave_restore_note(mirror):
    note = mirror / "RESTORE.txt"
    if not os.path.lexists(note):                          # never over a file of the user's
        with TemporaryDirectory(prefix=".mirror-staging-", dir=mirror) as stage:
            part = Path(stage) / note.name
            part.write_text(RESTORE_NOTE, encoding="utf-8")
            durable.publish_new(part, note)


def mirror_vaults(roots, mirror, apply=False, reserve=DEFAULT_RESERVE_GB * 1024 ** 3,
                  is_busy=busy, device=lambda path: path.stat().st_dev):
    writer_check(is_busy)
    found = {kind: root for kind, root in roots.items() if os.path.lexists(root)}
    if not found:
        raise ValueError("there is no save vault at " + " or ".join(map(str, roots.values())))
    validate_destination(mirror, found, device)
    catalog = read_catalog(roots)
    if not catalog.versions and not catalog.skipped:
        raise MirrorDeferred("no retained save or INI versions were found")

    def report(**result):
        if catalog.missing:
            result["missing_vaults"] = [str(root) for root in catalog.missing.values()]
        if catalog.skipped:
            result["skipped_records"] = [reason for _, _, reason in catalog.skipped]
        return result

    if not apply:
        return report(state="preview", versions=len(catalog.versions), objects=len(catalog.objects))
    make_directory(mirror)
    lock = mirror / ".mirror.lock"
    if os.path.lexists(lock):
        plain(lock)
    with exclusive(lock, wait=0):
        writer_check(is_busy)
        validate_destination(mirror, found, device)
        snapshot, copied, only_here = publish_snapshot(mirror, catalog, reserve, is_busy)
        leave_restore_note(mirror)
    return report(state="partial" if catalog.skipped or only_here else "verified", snapshot=snapshot,
                  versions=len(catalog.versions), objectsCopied=copied)


def print_versions(mirror, name, snapshot=None):
    """One line per mirrored version of a save or INI, newest last: time, id, kind, name."""
    stem = name
    for ext in (ext for kind in SUFFIXES.values() for ext in kind):
        if stem.casefold().endswith(ext):
            stem = stem[:-len(ext)]
    found = [v for v in read_snapshot(mirror, snapshot)["versions"] if v["stem"].casefold() == stem.casefold()]
    if not found:
        raise ValueError(f"the mirror has no version of {name}")
    for entry in sorted(found, key=_event_time):
        print(entry["time"], entry["id"], entry["kind"], entry["stem"])


def restore_version(mirror, kind, version, destination, apply=False, snapshot=None):
    catalog = read_snapshot(mirror, snapshot)
    matches = [v for v in catalog["versions"] if v["kind"] == kind and v["id"] == version]
    if len(matches) != 1:
        raise ValueError("version ID did not name one mirrored save or INI")
    entry = matches[0]
    separate(mirror, destination)
    for folder in {v["folder"] for v in catalog["versions"]}:
        separate(Path(folder), destination)
    plain(destination.parent, directory=True)
    if os.path.lexists(destination):
        raise FileExistsError("restore destination must be a new scratch folder")
    stem = entry["stem"]
    if (not stem or stem.endswith((".", " ")) or re.search(r'[\x00-\x1f<>:"/\\|?*]', stem)
            or re.match(r"(?i)^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", stem)):
        raise ValueError("unsafe restore file name in the snapshot")
    store = SaveStore(mirror, destination=mirror / "store")
    records, _, digest = transaction_records(store, entry["transaction"], kind)
    if digest != entry["transactionSha256"]:
        raise ValueError("mirrored transaction differs from its snapshot")
    members = {stem + ext: rec for ext, rec in records.items() if not rec["missing"]}
    for rec in members.values():
        verify_file(store.root / "blobs" / rec["sha256"], rec["sha256"], rec["size"])
    result = {"state": "preview", "snapshot": catalog["snapshot"], "files": sorted(members)}
    if not apply:
        return result
    destination.mkdir(exist_ok=False)
    with TemporaryDirectory(prefix=".restore-", dir=destination) as temp:
        staged = Path(temp) / "complete"
        staged.mkdir()
        for name, rec in members.items():
            info = durable.copy_verified(store.root / "blobs" / rec["sha256"], staged / name)
            if (info["sha256"], info["size"]) != (rec["sha256"], rec["size"]):
                raise ValueError("restore data differs from the transaction")
        staged.rename(destination / "restored")
        durable.sync_dir(destination)
    return dict(result, state="restored", directory=str(destination / "restored"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    copy = sub.add_parser("copy")
    copy.add_argument("--to", type=Path, required=True)
    copy.add_argument("--vault", type=Path, default=None, help="save vault root; the sibling -config vault is also copied")
    copy.add_argument("--apply", action="store_true")
    for action in ("status", "restore"):
        reader = sub.add_parser(action)
        reader.add_argument("--mirror", type=Path, required=True)
        reader.add_argument("--snapshot")
    sub.choices["status"].add_argument("--name", help="list the versions of this save or INI, one per line")
    restore = sub.choices["restore"]
    restore.add_argument("--kind", choices=SUFFIXES, default="saves")
    restore.add_argument("--id", required=True)
    restore.add_argument("--to", type=Path, required=True)
    restore.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")   # a save name the console's code page cannot show
    try:
        if args.action == "copy":
            saves = args.vault if args.vault is not None else default_root()
            config = saves.with_name(saves.name + "-config") if args.vault is not None else config_root()
            result = mirror_vaults({"saves": saves, "config": config}, args.to, args.apply)
        elif args.action == "status" and args.name:
            print_versions(args.mirror, args.name, args.snapshot)
            return 0
        elif args.action == "status":
            result = read_snapshot(args.mirror, args.snapshot)
        else:
            result = restore_version(args.mirror, args.kind, args.id, args.to, args.apply, args.snapshot)
    except MirrorDeferred as exc:
        result = {"state": "skipped", "reason": str(exc)}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"state": "incomplete", "reason": str(exc)}))
        return 1
    print(json.dumps(result))
    return 1 if result.get("state") == "partial" else 0


if __name__ == "__main__":
    raise SystemExit(main())
