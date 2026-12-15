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
  - verify and scan keep every report, cache and temp file inside --out; nothing is written beside the checker;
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
usage (also every refusal above), 3 a rule could not run (with --strict).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor" / "codehair"
LOCK = HERE / "codehair.lock.json"
LOCK_BASE = "tools/vendor/codehair/"
CHAMPOLLION = HERE / "Champollion" / "Champollion.exe"
COMMANDS = ("verify", "scan", "manifest", "rules", "explain")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW
# -I drops the script folder, the current folder, PYTHON* variables and user site-packages from the child's path,
# so the vendored package is the only `codehair` it can import.
BOOT = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.argv = ['codehair'] + sys.argv[2:]; "
        "runpy.run_module('codehair', run_name='__main__', alter_sys=True)")


class Refused(Exception):
    """A reason not to start CodeHair; exit 2."""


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
        if hashlib.sha256((VENDOR / rel[len(LOCK_BASE):]).read_bytes()).hexdigest() != files[rel]:
            problems.append("changed: " + rel[len(LOCK_BASE):])
    return problems


def under_data(path: Path):
    """The folder named Data that `path` is, or lies under (case-insensitive), else None."""
    rp = path.resolve()
    return next((p for p in (rp, *rp.parents) if p.name.lower() == "data"), None)


def _take(args: list, flag: str):
    """Remove `flag VALUE` from args and return VALUE (None when absent)."""
    if flag not in args:
        return None
    at = args.index(flag)
    if at + 1 >= len(args):
        raise Refused("{} needs a value".format(flag))
    value = args[at + 1]
    del args[at:at + 2]
    return value


def build(argv: list):
    """The child command line and environment for argv; raises Refused."""
    if not argv or argv[0] not in COMMANDS:
        raise Refused("usage:" + __doc__.split("Usage:")[1].split("Exit code")[0].rstrip())
    cmd, rest = argv[0], list(argv[1:])
    problems = vendor_problems()
    if problems:
        raise Refused("the vendored CodeHair at {} is not the reviewed copy in {}:\n  {}".format(
            VENDOR, LOCK.name, "\n  ".join(problems)))
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
    env["PYTHONIOENCODING"] = "utf-8"      # a report naming a non-ASCII file must not crash on a cp1252 pipe
    if cmd in ("verify", "scan", "manifest"):
        if not rest or rest[0].startswith("-"):
            raise Refused("{} needs a package (a zip or a folder)".format(cmd))
        package = Path(rest.pop(0))
        if under_data(package) is not None:
            raise Refused("{} is in a folder named Data ({}). Run it on the built zip or a staged copy.".format(
                package, under_data(package)))
        if not package.exists():
            raise Refused("{} does not exist".format(package))
        rest.insert(0, str(package.resolve()))
    if cmd in ("verify", "scan"):
        out = _take(rest, "--out")
        if out is None:
            raise Refused("--out DIR is required: the reports, caches and temp files all go there")
        out = Path(out).resolve()
        if under_data(out) is not None:
            raise Refused("--out {} is in a folder named Data ({})".format(out, under_data(out)))
        (out / "tmp").mkdir(parents=True, exist_ok=True)
        env.update(TEMP=str(out / "tmp"), TMP=str(out / "tmp"), TMPDIR=str(out / "tmp"),
                   MOD_ISSUE_FINDER_CACHE=str(out / "mif-cache"))
        defaults = {"--fail-on": "none", "--json": str(out / "report.json"), "--markdown": str(out / "report.md")}
        if cmd == "verify":
            if "--target" not in rest and "--config" not in rest:
                raise Refused("say which runtime the mod is built for: --target se|ae|vr|le "
                              "(or a --config codehair.json that names it)")
            if CHAMPOLLION.is_file():
                defaults["--champollion"] = str(CHAMPOLLION)
        for flag, value in defaults.items():
            if flag not in rest:
                rest += [flag, value]
        if "--strict" not in rest:
            rest.append("--strict")
    return [sys.executable, "-I", "-B", "-c", BOOT, str(VENDOR), cmd, *rest], env


def main(argv=None) -> int:
    try:
        cmd, env = build(list(sys.argv[1:] if argv is None else argv))
    except Refused as exc:
        print("mod-verify: " + str(exc), file=sys.stderr)
        return 2
    sys.stdout.flush()
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    out = getattr(sys.stdout, "buffer", None)
    for line in iter(proc.stdout.readline, b""):
        if out is not None:
            out.write(line)
            out.flush()
        else:
            sys.stdout.write(line.decode("utf-8", "replace"))
    return proc.wait()


if __name__ == "__main__":
    sys.exit(main())
