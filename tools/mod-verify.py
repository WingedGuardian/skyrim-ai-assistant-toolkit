"""Check a mod package before it ships, with the vendored CodeHair (CageTV/codehair, MIT; tools/vendor/codehair).

CodeHair reads a built mod package (a zip, or a staged folder) and reports what would hurt a player: missing
masters, scripts that do not match their sources, a plugin that breaks its header rules, a credential left in the
package, and more (55 rules; `mod-verify.py rules` lists them, `mod-verify.py explain CH-XXX-NNN` explains one).
It never changes the package.

What this wrapper adds over `python -m codehair`:
  - it runs only the vendored copy tools/codehair.lock.json describes: an edited, missing or added file is refused,
    so a report always comes from the reviewed checker;
  - a package or --out in or under a folder named Data is refused: a plugin there makes the Papyrus finder read the
    whole folder and extract every archive's scripts. Run it on the built zip or a staged copy;
  - verify and scan put default reports, caches and temp files in --out; nothing is written beside the checker;
  - verify needs the runtime the mod is built for, --target se|ae|vr|le (or a codehair.json that names it):
    CodeHair on its own checks against SE without saying so;
  - the child Python runs isolated (-I, no PYTHONPATH/PYTHONHOME) and, on Windows, with no console window;
  - verify defaults: --fail-on none (every finding is reported, nothing gates by itself), --strict, report.json and
    report.md in --out, and tools/Champollion/Champollion.exe when the toolkit has one.

Usage:
  python tools/mod-verify.py verify <zip|folder> --out DIR --target se|ae|vr|le [CodeHair verify options]
  python tools/mod-verify.py scan <zip|folder> --out DIR [CodeHair scan options]
  python tools/mod-verify.py manifest <zip|folder> -o FILE --version X.Y.Z
  python tools/mod-verify.py rules | explain RULE-ID

Exit code is CodeHair's: 0 nothing at --fail-on, 1 findings at --fail-on, 2 could not read the package or bad
usage (also every refusal above), 3 a rule could not run (with --strict); and the wrapper's own 4: CodeHair stopped
without writing its report (a crash: its output says why), so there is no result.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor" / "codehair"
LOCK = HERE / "codehair.lock.json"
LOCK_BASE = "tools/vendor/codehair/"
CHAMPOLLION = HERE / "Champollion" / "Champollion.exe"
COMMANDS = ("verify", "scan", "manifest", "rules", "explain")
TARGETS = ("se", "ae", "vr", "le")
# A folder holding one of these is a game install, not a mod package (checked in it and in its Data folder).
GAME_FILES = ("skyrimse.exe", "skyrimvr.exe", "skyrim.exe", "tesv.exe", "skyrim.esm")
# -I drops the script folder, the current folder, PYTHON* variables and user site-packages from the child's path,
# so the vendored package is the only `codehair` it can import.
# Python also exits 1 on an unhandled exception. Only a completed main() can return findings.
FINDINGS = 10
BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); from codehair.cli import main; "
        f"rc = main(sys.argv[2:]); sys.exit({FINDINGS} if rc == 1 else rc)")


class Refused(Exception):
    """A reason not to start CodeHair; exit 2."""


def child_creation_flags(platform):
    return 0x08000000 if platform == "nt" else 0  # CREATE_NO_WINDOW


NO_WINDOW = child_creation_flags(os.name)


def vendor_problems() -> list:
    """Every way the vendored checker differs from the lock (empty = it is the reviewed copy)."""
    try:
        lock = json.loads(LOCK.read_text(encoding="utf-8"))
        files = lock["files"]
        assert isinstance(files, dict) and files
    except (OSError, ValueError, KeyError, TypeError, AssertionError) as exc:
        return ["cannot read {} ({})".format(LOCK.name, exc)]
    problems = []
    actual = {LOCK_BASE + p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*")
              if p.is_file() and "__pycache__" not in p.relative_to(VENDOR).parts}
    for rel in sorted(set(files) - actual):
        problems.append("missing: " + rel[len(LOCK_BASE):])
    for rel in sorted(actual - set(files)):
        problems.append("not in the lock: " + rel[len(LOCK_BASE):])
    for rel in sorted(set(files) & actual):
        try:
            data = (VENDOR / rel[len(LOCK_BASE):]).read_bytes()
        except OSError as exc:
            problems.append("unreadable: {} ({})".format(rel[len(LOCK_BASE):], exc))
            continue
        if hashlib.sha256(data).hexdigest() != files[rel]:
            problems.append("changed: " + rel[len(LOCK_BASE):])
    return problems


def under_data(path: Path):
    """The folder named Data that `path` is, or lies under (case-insensitive), else None. A network share named Data
    counts too (\\\\pc\\Data\\...: the share is part of the drive, so it has no folder name of its own)."""
    return data_ancestor(path.resolve())


def data_ancestor(rp):
    """Classify a resolved path using its own path grammar, including Windows share roots."""
    found = next((p for p in (rp, *rp.parents) if p.name.lower() == "data"), None)
    if found is None and rp.drive.startswith(("\\\\", "//")):
        share = rp.drive.replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1]
        if share.lower() == "data":
            found = type(rp)(rp.anchor)
    return found


def game_install(path: Path):
    """A game file found in `path` or in its Data folder, else None: the game root is no mod package."""
    if not path.is_dir():
        return None
    for folder in (path, path / "Data", path / "data"):
        try:
            names = {c.name.lower(): c for c in folder.iterdir()} if folder.is_dir() else {}
        except OSError:
            continue
        hit = next((names[n] for n in GAME_FILES if n in names), None)
        if hit is not None:
            return hit
    return None


def _refuse_data(path, what):
    if path is not None and under_data(Path(path)) is not None:
        raise Refused("{} {} is in a folder named Data ({}). Run it on the built zip or a staged copy, and write "
                      "reports elsewhere.".format(what, path, under_data(Path(path))))


def _codehair_args(cmd, rest):
    """CodeHair's own parse of the arguments (its argparse, so `--fail-on=major` and `--fail major` read the same as
    they will in the child). A usage error is CodeHair's own message and exit 2."""
    # The parent imports the parser too. Ignore existing bytecode and restore caller state even on --help.
    def detach_modules():
        return {k: sys.modules.pop(k) for k in list(sys.modules) if k == "codehair" or k.startswith("codehair.")}

    previous = sys.dont_write_bytecode, sys.pycache_prefix
    loaded = detach_modules()
    sys.dont_write_bytecode = True
    sys.pycache_prefix = str(_unused_cache())
    sys.path.insert(0, str(VENDOR))
    try:
        from codehair import cli
        return cli.build_parser().parse_args([cmd, *rest])
    except SystemExit as exc:
        if exc.code == 0:
            raise
        raise Refused("CodeHair cannot read these arguments (its message is above)") from exc
    finally:
        detach_modules()
        sys.modules.update(loaded)
        sys.path.pop(0)
        sys.dont_write_bytecode, sys.pycache_prefix = previous


def _unused_cache():
    return HERE / ("mod-verify-" + uuid.uuid4().hex)


def _check_output(path, what, package):
    """Check the destination before creating any directories or letting CodeHair open it for writing."""
    target = Path(path).resolve()
    _refuse_data(target, what)
    if package is not None and target.is_relative_to(package):
        raise Refused("{} {} would write into the package {}".format(what, path, package))
    if target.is_file() and target.stat().st_nlink > 1:
        raise Refused("{} {} has multiple hard links".format(what, path))
    if target.is_relative_to(VENDOR.resolve()):
        raise Refused("{} {} would write into the vendored checker".format(what, path))
    return target


def _config(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def build(argv: list):
    """The child command line and environment for argv; raises Refused."""
    if not argv or argv[0] not in COMMANDS:
        raise Refused("usage:" + __doc__.split("Usage:")[1].split("Exit code")[0].rstrip())
    cmd, rest = argv[0], list(argv[1:])
    problems = vendor_problems()
    if problems:
        raise Refused("the vendored CodeHair at {} is not the reviewed copy in {}:\n  {}".format(
            VENDOR, LOCK.name, "\n  ".join(problems)))
    out = None
    for i, a in enumerate(rest):
        if cmd not in ("verify", "scan") or a == "--":
            break
        if a == "--out" and i + 1 < len(rest):
            out = rest[i + 1]
            del rest[i:i + 2]
            break
        if a.startswith("--out="):
            out = a.split("=", 1)[1]
            del rest[i]
            break
    ns = _codehair_args(cmd, rest)
    # Match the inventory reader's lexical normalization before resolving links.
    package = Path(os.path.abspath(ns.package)) if hasattr(ns, "package") else None
    if package is not None:
        _refuse_data(package, "the package")
        if not package.exists():
            raise Refused("{} does not exist".format(package))
        hit = game_install(package)
        if hit is not None:
            raise Refused("{} is a game install ({} is there), not a mod package. Run it on the built zip or a staged "
                          "copy.".format(package, hit.name))
        package = package.resolve()
    if cmd == "manifest" and ns.output not in (None, "-"):
        _check_output(ns.output, "the manifest", package)
    if cmd == "rules" and ns.output:
        _check_output(ns.output, "the rules", None)
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
    pyc = _unused_cache()
    if cmd in ("verify", "scan"):
        if out is None:
            raise Refused("--out DIR is required: the reports, caches and temp files all go there")
        out = _check_output(out, "--out", package)
        for subdir in (out / "tmp", out / "tmp" / "codehair-mif-cache"):
            if _check_output(subdir, "the temporary directory", None) != subdir:
                raise Refused("{} redirects temporary files".format(subdir))
            if package.is_relative_to(subdir):
                raise Refused("the package {} is in the temporary directory {}".format(package, subdir))
        reports = set()
        for value, flag, name in ((ns.json, "--json", "report.json"), (ns.markdown, "--markdown", "report.md")):
            if value == "-":
                continue
            if value == "":
                raise Refused("{} needs a destination".format(flag))
            target = _check_output(value or out / name, flag, package)
            if target in reports:
                raise Refused("both reports would overwrite {}".format(target))
            reports.add(target)
        cfg = _config(ns.config) if ns.config else {}
        defaults = []
        if cmd == "verify":
            if ns.target is None:
                if not ns.config:
                    raise Refused("say which runtime the mod is built for: --target se|ae|vr|le "
                                  "(or a --config codehair.json that names it)")
                if cfg.get("target") not in TARGETS:
                    raise Refused("{} does not name a target ({}): add \"target\" to it or pass --target".format(
                        ns.config, "|".join(TARGETS)))
            if ns.champollion is None and not cfg.get("champollion") and CHAMPOLLION.is_file():
                defaults += ["--champollion", str(CHAMPOLLION)]
        if ns.fail_on is None and not cfg.get("fail_on"):
            defaults += ["--fail-on", "none"]
        if ns.json is None:
            defaults += ["--json", str(out / "report.json")]
        if ns.markdown is None:
            defaults += ["--markdown", str(out / "report.md")]
        if not ns.strict:
            defaults.append("--strict")
        rest += defaults
        (out / "tmp").mkdir(parents=True, exist_ok=True)
        env.update(TEMP=str(out / "tmp"), TMP=str(out / "tmp"), TMPDIR=str(out / "tmp"))
    # -X utf8: -I ignores PYTHONIOENCODING, and a report naming a file outside the ANSI code page must not crash on a
    # pipe. -X pycache_prefix: with -B nothing is written there, and no .pyc beside the verified sources is ever read.
    return [sys.executable, "-I", "-B", "-X", "utf8", "-X", "pycache_prefix=" + str(pyc), "-c", BOOT, str(VENDOR),
            cmd, *rest], env


def _stop_tree(proc):
    """Stop CodeHair and its children (the Papyrus finder, Champollion): they would otherwise run on, hidden."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, check=False)
    else:
        proc.kill()


def main(argv=None) -> int:
    try:
        cmd, env = build(list(sys.argv[1:] if argv is None else argv))
    except (Refused, OSError, RuntimeError) as exc:
        print("mod-verify: " + str(exc), file=sys.stderr)
        return 2
    sys.stdout.flush()
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    out = getattr(sys.stdout, "buffer", None)
    try:
        for line in iter(proc.stdout.readline, b""):
            if out is not None:
                out.write(line)
                out.flush()
            else:
                sys.stdout.write(line.decode("utf-8", "replace"))
        rc = proc.wait()
    finally:
        _stop_tree(proc)
    if rc == FINDINGS:
        return 1
    if rc == 1:
        print("mod-verify: CodeHair stopped without confirming completion. It may have stopped without writing its report. "
              "Ignore any previous report. Its output is above.", file=sys.stderr)
        return 4
    return rc


if __name__ == "__main__":
    sys.exit(main())
