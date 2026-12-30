#!/usr/bin/env python3
"""Price a guard-rule change over this machine's REAL tool-call history: old engine vs new engine.

    price.py --base <rev> --root <game-root> [--root-win <windows-spelling>]
             [--new <dir>] --history <history-dir> --out-dir <outside repo> [--only-rule ID]

The base tree is exported from `<rev>:tools` (or --base-dir for an already-exported tree); the new
tree is --new (a skyguard package directory; default: this checkout's tools/skyguard). Keep its matching
`modding_harness` sibling and lock beside a detached package: each engine stages its own dependencies.
Each engine runs in its own subprocess (engine_eval.py, PYTHONPATH = that tree), so two versions never share an
interpreter. Items are deduplicated on (tool_name, command|file_path|mcp-input, cwd).
The CLI uses the configured install root when --root is omitted. Both engines must recognize an
install-relative control before any history is read. Control rows are excluded from the counts.

A rule "newly fires" for an item when its id is in new.fired and not in old.fired. Counted per rule and per
direction: newly-deny / newly-ask / newly-advise / no-longer-deny / no-longer-ask / no-longer-advise.
Decision movement (the old x new matrix) is counted separately, so an item whose decision did not change
but whose reason moved to a different rule is visible too ("reason_moved").

Raw items hold secrets and private paths, so they go ONLY to --out-dir, which must be outside the repo
(refused otherwise). Only the printed / summary.json COUNTS belong in the repo.
Keep other writers out of the output directory during a run. Previous owned samples are retained in
an archive; unowned or modified samples are preserved, and a new sample cannot overwrite them.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import stat
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DIRECTIONS = ("newly-deny", "newly-ask", "newly-advise", "no-longer-deny", "no-longer-ask", "no-longer-advise",
              "newly-error")
ERROR_RULE = "<engine-error>"
OWNERSHIP = ".price-owned.json"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _sample_stamp(path: Path) -> dict:
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or path.is_symlink():
        raise SystemExit(f"sample ownership requires a regular file: {path}")
    data = path.read_bytes()
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise SystemExit(f"sample changed while reading ownership: {path}")
    return {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def _read_ownership(out_dir: Path) -> tuple[bytes | None, dict]:
    path = out_dir / OWNERSHIP
    if path.is_symlink():
        raise SystemExit(f"sample ownership must not be a link: {path}")
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    try:
        record = json.loads(data)
        if (not isinstance(record, dict) or type(record.get("version")) is not int or record["version"] != 1 or
                record.get("tool") != "guard-corpus-price" or not isinstance(record.get("files"), dict)):
            raise ValueError("invalid header")
        for name, stamp in record["files"].items():
            if (not re.fullmatch(r"[A-Za-z0-9_-]+__(?:" + "|".join(DIRECTIONS) + r")\.jsonl", name) or
                    not isinstance(stamp, dict) or not isinstance(stamp.get("sha256"), str) or
                    not re.fullmatch(r"[0-9a-f]{64}", stamp["sha256"]) or
                    type(stamp.get("size")) is not int or stamp["size"] < 0):
                raise ValueError("invalid file entry")
    except (ValueError, TypeError) as exc:
        raise SystemExit(f"invalid sample ownership in {path}: {exc}") from None
    return data, record["files"]


def _retire_samples(out_dir: Path, owned: dict) -> None:
    archive = None
    for name, expected in owned.items():
        source = out_dir / name
        if not source.exists() and not source.is_symlink():
            continue
        if _sample_stamp(source) != expected:
            print(f"preserving modified sample: {source}", file=sys.stderr)
            continue
        if archive is None:
            archive = out_dir / (".price-previous-" + uuid.uuid4().hex)
            archive.mkdir()
        # Rename retains even a concurrent writer's bytes; never unlink old samples as cleanup.
        source.rename(archive / name)
        if _sample_stamp(archive / name) != expected:
            raise SystemExit(f"sample changed during retirement; retained at {archive / name}")


def _write_ownership(out_dir: Path, previous: bytes | None, files: dict) -> None:
    current, _ = _read_ownership(out_dir)
    if current != previous:
        raise SystemExit("sample ownership changed during pricing; preserve this directory and use a fresh one")
    record = {"version": 1, "tool": "guard-corpus-price",
              "files": {name: _sample_stamp(out_dir / name) for name in files}}
    temporary = out_dir / (".price-owned-" + uuid.uuid4().hex + ".tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, indent=2) + "\n")
    temporary.replace(out_dir / OWNERSHIP)


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def check_out_dir(out_dir: Path) -> Path:
    out_dir = out_dir.resolve()
    repo = os.path.normcase(str(REPO))
    here = os.path.normcase(str(out_dir))
    if here == repo or here.startswith(repo + os.sep):
        raise SystemExit(f"--out-dir must be outside the repo (raw commands can hold secrets): {out_dir}")
    return out_dir


def export_base(rev: str, dest: Path) -> Path:
    """Export the guard and its own committed optional runtime, never the current checkout's core."""
    listed = subprocess.run(["git", "-C", str(REPO), "ls-tree", "--name-only", f"{rev}:tools", "--",
                             "skyguard", "modding_harness", "modding-harness.lock.json"], capture_output=True,
                            creationflags=HIDDEN)
    names = listed.stdout.decode("utf-8").splitlines()
    if listed.returncode or "skyguard" not in names:
        raise SystemExit(f"cannot find skyguard in {rev}:tools")
    r = subprocess.run(["git", "-c", "core.autocrlf=false", "-C", str(REPO), "archive", "--format=tar", f"{rev}:tools", *names],
                       capture_output=True, creationflags=HIDDEN)
    if r.returncode != 0:
        raise SystemExit(f"git archive {rev}:tools failed: {r.stderr.decode(errors='replace')[:300]}")
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        tf.extractall(dest)
    return dest


def stage_tree(src: Path, dest: Path) -> Path:
    """Copy a package and its matching sibling runtime (the package name does not matter)."""
    shutil.copytree(src, dest / "skyguard", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("modding_harness", "modding-harness.lock.json"):
        dependency = src.parent / name
        if dependency.is_dir():
            shutil.copytree(dependency, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
        elif dependency.is_file():
            shutil.copy2(dependency, dest / name)
    return dest


def run_engine(tree: Path, items_path: Path, out_path: Path, root: str, root_win: str) -> list[dict]:
    env = dict(os.environ, PYTHONPATH=str(tree), PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, str(HERE / "engine_eval.py"), "--items", str(items_path),
                        "--out", str(out_path), "--root", root, "--root-win", root_win],
                       env=env, capture_output=True, text=True, creationflags=HIDDEN)
    if r.returncode != 0:
        raise SystemExit(f"engine_eval failed for {tree}: {r.stderr[-600:]}")
    return [json.loads(x) for x in out_path.read_text(encoding="utf-8").splitlines() if x.strip()]


def moves(old: dict, new: dict) -> list[tuple[str, str]]:
    """(rule id, direction) for every rule whose firing differs between the two engines on one item."""
    old_fired, new_fired = _dedup(old["fired"]), _dedup(new["fired"])
    old_dec, new_dec = dict(old_fired), dict(new_fired)
    out = []
    for rid, dec in new_fired:
        if rid not in old_dec or old_dec[rid] != dec:      # new, or the SAME rule at a different decision
            out.append((rid, "newly-" + dec))
    for rid, dec in old_fired:
        if rid not in new_dec or new_dec[rid] != dec:
            out.append((rid, "no-longer-" + dec))
    return out


def _dedup(fired) -> list[tuple[str, str]]:
    seen, out = set(), []
    for rid, dec in fired:
        if rid not in seen:
            seen.add(rid)
            out.append((rid, dec))
    return out


def replay_roots(root, root_win):
    if root is None:
        sys.path.insert(0, str(REPO / "tools"))
        import skyrim_paths

        found, source = skyrim_paths.game_root(toolkit=REPO)
        if source == "the toolkit folder" and not any((found / exe).is_file() for exe in ("SkyrimVR.exe", "SkyrimSE.exe")):
            raise ValueError("no configured Skyrim install; pass --root with the install captured by the history")
        root = found.as_posix()
    native = root_win or (root.replace("/", "\\") if re.match(r"^[a-zA-Z]:[/\\]|^[\\/]{2}", root) else root)
    for value in (root, native):
        if not value.startswith("/") and not re.match(r"^[a-zA-Z]:[/\\]|^\\\\[^\\]+\\[^\\]+", value):
            raise ValueError("--root and --root-win must be absolute install paths")
    return root, native


def check_root_control(base_tree, new_tree, root, root_win):
    root_win = root_win.rstrip("/\\")
    items = [{"tool_name": "Edit", "tool_input": {"file_path": f"{prefix}/.claude/settings.json"}}
             for prefix in (root_win, root_win + "-pricing-control-sibling")]
    with tempfile.TemporaryDirectory(prefix="guard-pricing-control-") as tmp:
        scratch = Path(tmp)
        controls = scratch / "controls.jsonl"
        controls.write_text("".join(json.dumps(row) + "\n" for row in items), encoding="utf-8")
        for label, tree in (("old", base_tree), ("new", new_tree)):
            results = run_engine(tree, controls, scratch / f"{label}.jsonl", root, root_win)
            fired = [{rule for rule, _ in row["fired"]} for row in results if row["decision"] != "error"]
            if len(fired) != 2 or "W-SELF-GUARD" not in fired[0] or "W-SELF-GUARD" in fired[1]:
                raise SystemExit(f"{label} engine failed the install-root control; history pricing was not run")


def price(base_tree: Path, new_tree: Path, history: Path, out_dir: Path, only_rule: str | None = None,
          root: str | None = None, root_win: str | None = None) -> dict:
    out_dir = check_out_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    previous_ownership, owned = _read_ownership(out_dir)
    ee = _load("engine_eval")
    root, root_win = root or ee.DEFAULT_ROOT, root_win or ee.DEFAULT_ROOT_WIN
    replay = _load("replay")
    items, raw_counts = replay.extract(history, wide=True)
    items_path = out_dir / "items.jsonl"
    items_path.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
                          encoding="utf-8", newline="\n")
    old = run_engine(base_tree, items_path, out_dir / "old.results.jsonl", root, root_win)
    new = run_engine(new_tree, items_path, out_dir / "new.results.jsonl", root, root_win)
    if not (len(old) == len(new) == len(items)):
        raise SystemExit(f"result count mismatch: items={len(items)} old={len(old)} new={len(new)}")

    per_rule = collections.defaultdict(collections.Counter)
    matrix, per_tool = collections.Counter(), collections.Counter()
    unique_by_tool = collections.Counter(i["tool_name"] if not i["tool_name"].startswith("mcp__") else "mcp__*"
                                         for i in items)
    reason_moved = parse_fail_old = parse_fail_new = err_old = err_new = 0
    parse_fail_tool = collections.Counter()            # new engine, per tool (the R4 gate: < 0.5% of items)
    _retire_samples(out_dir, owned)
    files: dict[str, io.TextIOBase] = {}
    try:
        for item, o, n in zip(items, old, new):
            matrix[f"{o['decision']}>{n['decision']}"] += 1
            parse_fail_old += not o["parse_ok"]
            parse_fail_new += not n["parse_ok"]
            if not n["parse_ok"]:
                parse_fail_tool[item["tool_name"]] += 1
            err_old += o["decision"] == "error"
            err_new += n["decision"] == "error"
            if o["decision"] == n["decision"] and {i for i, _ in o["fired"]} != {i for i, _ in n["fired"]}:
                reason_moved += 1
            found = moves(o, n)
            if n["decision"] == "error" and o["decision"] != "error":
                found.append((ERROR_RULE, "newly-error"))     # a crash in the new engine must never read as clean
            for rid, direction in found:
                if only_rule and rid != only_rule:
                    continue
                per_rule[rid][direction] += 1
                key = f"{re.sub(r'[^A-Za-z0-9-]', '_', rid)}__{direction}.jsonl"
                if key not in files:
                    files[key] = (out_dir / key).open("x", encoding="utf-8", newline="\n")
                files[key].write(json.dumps({"item": item, "old": o, "new": n}, ensure_ascii=False) + "\n")
    finally:
        for fh in files.values():
            fh.close()
        _write_ownership(out_dir, previous_ownership, files)
    totals = {d: sum(c[d] for c in per_rule.values()) for d in DIRECTIONS}
    summary = {
        "N": len(items), "N_per_tool": dict(unique_by_tool), "raw_tool_calls": raw_counts,
        "matrix": dict(sorted(matrix.items())), "reason_moved": reason_moved,
        "parse_failures": {"old": parse_fail_old, "new": parse_fail_new},
        "parse_failures_new_per_tool": dict(parse_fail_tool),
        "errors": {"old": err_old, "new": err_new},
        "totals": totals,
        "rules": {rid: {d: c[d] for d in DIRECTIONS if c[d]} for rid, c in sorted(per_rule.items())},
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--base", help="git revision whose tools/skyguard is the OLD engine")
    g.add_argument("--base-dir", type=Path, help="an already-exported OLD skyguard package directory")
    ap.add_argument("--new", type=Path, default=REPO / "tools" / "skyguard", help="the NEW skyguard package directory")
    ap.add_argument("--history", type=Path, default=Path.home() / ".claude" / "projects")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--only-rule", default=None)
    ap.add_argument("--root", help="absolute Skyrim install path in the recorded history")
    ap.add_argument("--root-win", help="Windows spelling of that same install when different")
    a = ap.parse_args(argv)
    check_out_dir(a.out_dir)
    try:
        root, root_win = replay_roots(a.root, a.root_win)
    except ValueError as exc:
        ap.error(str(exc))
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        base_tree = export_base(a.base, td / "base") if a.base else stage_tree(a.base_dir, td / "base")
        new_tree = stage_tree(a.new, td / "new")
        check_root_control(base_tree, new_tree, root, root_win)
        s = price(base_tree, new_tree, a.history, a.out_dir, a.only_rule, root, root_win)
    print("Install-root controls passed for both engines.")
    print(f"N={s['N']}  per tool: {s['N_per_tool']}  raw tool calls: {s['raw_tool_calls']}")
    print(f"errors old={s['errors']['old']} new={s['errors']['new']}")
    print(f"parse failures old={s['parse_failures']['old']} new={s['parse_failures']['new']}  reason_moved={s['reason_moved']}")
    for tool, bad in sorted(s["parse_failures_new_per_tool"].items()):
        den = s["N_per_tool"].get(tool, 0)
        print(f"  parse failures (new) {tool}: {bad} of {den} = {100.0 * bad / max(1, den):.3f}%")
    print("decision matrix (old>new):")
    for k, v in s["matrix"].items():
        print(f"  {k:<16}{v}")
    print("totals:", s["totals"])
    for rid, d in s["rules"].items():
        print(f"  {rid:<26}{d}")
    print(f"per-(rule,direction) files and summary.json -> {a.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
