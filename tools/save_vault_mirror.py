#!/usr/bin/env python3
"""Mirror settled vault history and restore a version into a new scratch folder."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory

from modding_harness import durable
from modding_harness.locking import exclusive
from modding_harness.preservation import SaveStore
from save_vault import busy, config_root, default_root, DEFAULT_RESERVE_GB


SUFFIXES = {"saves": (".ess", ".skse"), "config": (".ini",)}
SNAPSHOT_NAME = re.compile(r"[0-9]{12}\.json\Z")


class MirrorDeferred(OSError):
    """The mirror can safely retry when the source is available or quiet."""


def plain(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"expected a plain {'directory' if directory else 'file'}: {path}")
    return info


def separate(first, second):
    first, second = first.resolve(), second.resolve()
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
    required = ("kind", "id", "time", "stem", "folder", "transaction", "transactionSha256")
    if any(not isinstance(entry, dict) or any(not isinstance(entry.get(key), str) for key in required)
           or entry["kind"] not in SUFFIXES or not Path(entry["folder"]).is_absolute()
           for entry in data["versions"]):
        raise ValueError("invalid version in mirror snapshot")
    return data


def writer_check(is_busy):
    if is_busy():
        raise MirrorDeferred("the game or SteamVR is running, or its status could not be determined")


def read_catalog(roots):
    """Read complete event prefixes and the immutable transactions they name."""
    catalog, objects = {}, {}
    for kind, root in roots.items():
        events = root / "events"
        store = SaveStore(root, destination=root / "store")
        plain(events, directory=True)
        for path in sorted(events.glob("*.jsonl")):
            size = plain(path).st_size
            with path.open("rb") as stream:
                data = stream.read(size)
            if len(data) != size or (data and not data.endswith(b"\n")):
                raise MirrorDeferred(f"an event journal changed or has an incomplete tail: {path.name}")
            for line in data.splitlines():
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError(f"invalid vault journal event: {path.name}")
                if event.get("event") not in {"version", "import"}:
                    continue
                transaction = event["transaction"]
                records, tx_file, tx_hash = transaction_records(store, transaction, kind)
                key = (kind, event["id"])
                if key in catalog:
                    raise ValueError(f"duplicate version id in {kind}")
                for suffix, rec in records.items():
                    member = event.get(suffix[1:])
                    if rec["missing"] != (member is None):
                        raise ValueError("event and transaction disagree about a missing member")
                    if member is not None:
                        if (member["sha256"], member["size"]) != (rec["sha256"], rec["size"]):
                            raise ValueError("event and transaction disagree about member bytes")
                        digest = rec["sha256"]
                        add_object(objects, "blobs", digest, store.root / "blobs" / digest, digest, rec["size"])
                add_object(objects, "transactions", tx_file.name, tx_file, tx_hash, tx_file.stat().st_size)
                catalog[key] = {"kind": kind, "id": event["id"], "time": event["time"], "stem": event["stem"],
                                "folder": event["folder"], "transaction": transaction, "transactionSha256": tx_hash}
    return [catalog[key] for key in sorted(catalog)], objects


def add_object(objects, folder, name, source, digest, size):
    old = objects.setdefault((folder, name), (source, digest, size))
    if old[1:] != (digest, size):
        raise ValueError(f"conflicting vault records for {name}")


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


def publish_snapshot(mirror, versions, objects, reserve, is_busy):
    paths = snapshot_paths(mirror)
    previous = read_snapshot(mirror) if paths else None
    current = {(v["kind"], v["id"]): v for v in versions}
    if previous and any(current.get((v["kind"], v["id"])) != v for v in previous["versions"]):
        raise ValueError("source history is missing or differs from a published snapshot")
    sequence = int(paths[-1].stem) + 1 if paths else 1
    number = f"{sequence:012d}"
    snapshot = {"schemaVersion": 1, "snapshot": number, "versions": versions}
    store = mirror / "store"
    make_directory(store)
    for folder in ("blobs", "transactions"):
        make_directory(store / folder)
    pending = []
    for (folder, name), (src, digest, size) in objects.items():
        dest = store / folder / name
        if os.path.lexists(dest):
            verify_file(dest, digest, size)
        else:
            pending.append((src, dest, digest, size))
    if shutil.disk_usage(mirror).free < reserve + sum(row[3] for row in pending) + len(json.dumps(snapshot)) + 1:
        raise ValueError("insufficient destination space for verified data and reserve")
    with TemporaryDirectory(prefix=".mirror-staging-", dir=mirror) as stage:
        candidate = Path(stage) / "object"
        for src, dest, digest, size in pending:
            plain(src)
            info = durable.copy_verified(src, candidate)
            if (info["sha256"], info["size"]) != (digest, size):
                raise ValueError(f"source object differs from its vault record: {src.name}")
            durable.publish_new(candidate, dest)
    if is_busy():
        raise ValueError("game or SteamVR activity appeared before snapshot publication; retry when idle")
    if previous and versions == previous["versions"]:
        return previous["snapshot"], len(pending)
    make_directory(mirror / "snapshots")
    durable.atomic_json(mirror / "snapshots" / (number + ".json"), snapshot)
    return number, len(pending)


def mirror_vaults(roots, mirror, apply=False, reserve=DEFAULT_RESERVE_GB * 1024 ** 3,
                  is_busy=busy, device=lambda path: path.stat().st_dev):
    writer_check(is_busy)
    validate_destination(mirror, roots, device)
    versions, objects = read_catalog(roots)
    if not versions:
        raise MirrorDeferred("no retained save or INI versions were found")
    if not apply:
        return {"state": "preview", "versions": len(versions), "objects": len(objects)}
    make_directory(mirror)
    lock = mirror / ".mirror.lock"
    if os.path.lexists(lock):
        plain(lock)
    with exclusive(lock, wait=0):
        writer_check(is_busy)
        validate_destination(mirror, roots, device)
        snapshot, copied = publish_snapshot(mirror, versions, objects, reserve, is_busy)
    return {"state": "verified", "snapshot": snapshot, "versions": len(versions), "objectsCopied": copied}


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
    restore = sub.choices["restore"]
    restore.add_argument("--kind", choices=SUFFIXES, default="saves")
    restore.add_argument("--id", required=True)
    restore.add_argument("--to", type=Path, required=True)
    restore.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "copy":
            saves = args.vault if args.vault is not None else default_root()
            config = saves.with_name(saves.name + "-config") if args.vault is not None else config_root()
            result = mirror_vaults({"saves": saves, "config": config}, args.to, args.apply)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
