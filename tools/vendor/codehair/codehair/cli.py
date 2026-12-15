"""Command line. Four verbs, one job each.

    python -m codehair verify  <package> [--baseline manifest.json] [--expect-version X]
    python -m codehair manifest <package> -o SHIPPED-MANIFEST.json [--version X]
    python -m codehair rules [--markdown|--json] [-o FILE]
    python -m codehair explain <RULE-ID>

Exit codes: 0 pass (nothing at or above --fail-on), 1 findings at or above it, 2 bad usage, a
config the tool cannot use, or a package it cannot read, 3 nothing failed but at least one rule
could not run and --strict was given.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, config, inventory, report, scope
from .checks import Context, run_all
from .checks import baseline as baseline_mod


def _fail(message, code=2):
    sys.stderr.write("codehair: {}\n".format(message))
    return code


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _emit(path, text):
    """`-` is stdout everywhere an output path is accepted; otherwise we create a file named `-`."""
    if path == "-":
        sys.stdout.write(text)
    else:
        _write(path, text)


def _verify(args):
    try:
        # A scan that never compares bytes with a baseline does not need a digest of every file.
        package = inventory.open_package(
            args.package, hashes=not (getattr(args, "only", None) and not args.baseline))
    except inventory.PackageError as exc:
        return _fail(str(exc))
    try:
        cfg = config.load(args.config, {"target": args.target, "fail_on": args.fail_on,
                                        "profile": args.profile,
                                        "installed_masters_root": args.mods_root,
                                        "champollion": args.champollion,
                                        "papyrus_log": args.papyrus_log,
                                        "load_order_dir": args.load_order_dir,
                                        "papyrus_suppress": getattr(args, "suppress", None),
                                        "papyrus": False if args.no_papyrus else None})
    except config.ConfigError as exc:
        return _fail("config: {}".format(exc))

    baseline = None
    if args.baseline:
        try:
            with open(args.baseline, "r", encoding="utf-8") as f:
                baseline = baseline_mod.load_manifest(json.load(f))
        except OSError as exc:
            return _fail("baseline: {}".format(exc))
        except ValueError as exc:
            return _fail("baseline {}: {}".format(args.baseline, exc))

    ctx = Context(package, cfg, baseline, {"expect_version": args.expect_version,
                                           "papyrus_log": cfg.get("papyrus_log"),
                                           "only": getattr(args, "only", None)})
    findings, notes, rules_run = run_all(ctx)

    # Tier 1: with a baseline, only what changed gates the release -- file level, and record level
    # for plugins. Without one the whole package is in scope, and the report says so rather than
    # implying a narrower check. `cached_diff` shares one parse with CH-BL-001.
    diff = None
    if baseline:
        diff = baseline_mod.cached_diff(ctx)
        findings = scope.classify(findings, diff, package.names_lower)

    if args.lines:
        from . import spriggit
        exe, reason = spriggit.available()
        if not exe:
            return _fail("--lines: {}".format(reason))
        findings, warnings = spriggit.annotate(ctx, findings)
        for warning in warnings:
            sys.stderr.write("codehair: --lines: {}\n".format(warning))

    run = report_run(package, findings, notes, rules_run, baseline, args, diff)
    txt = report.render_text(run, cfg["fail_on"], args.strict)
    if not args.quiet:
        sys.stdout.write(txt)
    if args.markdown:
        _emit(args.markdown, report.render_markdown(run, cfg["fail_on"], args.strict))
    if args.json:
        _emit(args.json, json.dumps(report.as_json(run, cfg["fail_on"], args.strict), indent=2) + "\n")
    return report.exit_code(run, cfg["fail_on"], args.strict)


def report_run(package, findings, notes, rules_run, baseline, args, diff=None):
    from .model import Run

    run = Run(findings=findings, notes=notes, rules_run=rules_run, package=package.summary())
    if baseline:
        run.baseline = {"label": args.baseline, "version": baseline.get("version")}
        run.diff = diff
    return run


def _manifest(args):
    try:
        package = inventory.open_package(args.package)
    except inventory.PackageError as exc:
        return _fail(str(exc))
    data = baseline_mod.build_manifest(package, args.version, records=not args.no_records)
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if args.output in (None, "-"):
        sys.stdout.write(text)
    else:
        _write(args.output, text)
        # Say what the manifest costs: the record fingerprints dominate it on a large plugin.
        count = sum(len(p.get("records") or []) for p in data["plugins"].values())
        sys.stdout.write("wrote {} ({} files, {} plugin(s), {} record(s), {:.0f} KiB{})\n".format(
            args.output, len(data["files"]), len(data["plugins"]), count,
            len(text.encode("utf-8")) / 1024.0, " - no record fingerprints" if args.no_records else ""))
    return 0


def _rules(args):
    from .rules import RULES, render_markdown

    if args.markdown:
        text = render_markdown()
    elif args.json:
        text = json.dumps({rid: r.__dict__ for rid, r in sorted(RULES.items())}, indent=2) + "\n"
    else:
        rows = ["{:<12} {:<8} {:<9} {}".format("RULE", "SEVERITY", "EVIDENCE", "FINDING")]
        for r in sorted(RULES.values(), key=lambda r: r.id):
            rows.append("{:<12} {:<8} {:<9} {}".format(r.id, r.severity, r.evidence, r.title))
        rows.append("")
        rows.append("{} rules. Full text: python -m codehair explain <RULE-ID>".format(len(RULES)))
        text = "\n".join(rows) + "\n"
    if args.output:
        _write(args.output, text)
        sys.stdout.write("wrote {}\n".format(args.output))
    else:
        sys.stdout.write(text)
    return 0


def _explain(args):
    from .rules import RULES

    rule = RULES.get(args.rule_id.upper())
    if rule is None:
        return _fail("no rule {!r}; `python -m codehair rules` lists them".format(args.rule_id))
    print("{}  {}".format(rule.id, rule.title))
    print("severity : {}".format(rule.severity))
    print("evidence : {}".format(rule.evidence))
    print("tier     : {}".format(rule.tier))
    print("reads    : {}".format(rule.where))
    print("goes red : {}".format(rule.fails_when))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="codehair", description="Verification gate for Skyrim mod packages.")
    p.add_argument("--version", action="version", version="codehair {}".format(__version__))
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("verify", help="check a package folder or zip")
    v.add_argument("package")
    v.add_argument("--baseline", help="SHIPPED-MANIFEST.json of the last published version")
    v.add_argument("--expect-version", help="the version this release claims to be")
    v.add_argument("--config", help="codehair.json for this mod")
    v.add_argument("--mods-root", help="scan this mods folder for masters the package does not ship "
                                        "(an installed modlist, not a release)")
    v.add_argument("--papyrus-log", help="a Papyrus.N.log: joins it to the Papyrus checks and turns on "
                                         "CH-PAP-009/010 (what the engine itself logged)")
    v.add_argument("--champollion", help="Champollion.exe (else $CHAMPOLLION, else PATH)")
    v.add_argument("--load-order-dir", help="an MO2 profile folder (plugins.txt): CH-PAP-004 then knows "
                                            "which plugins are active")
    v.add_argument("--no-papyrus", action="store_true", help="skip the CH-PAP Papyrus review (it is the slow part)")
    v.add_argument("--only", type=_rule_prefixes, metavar="PREFIXES",
                   help="run only these rules: comma-separated ids or id prefixes, e.g. CH-PLG,CH-PKG-013")
    v.add_argument("--suppress", metavar="FILE",
                   help="a suppression file for the Papyrus review: findings listed there are accepted and "
                        "left out (write one with `codehair papyrus --write-suppress FILE --reason ...`)")
    v.add_argument("--profile", choices=("release", "installed"),
                   help="release (default): a package being published. installed: a folder in a modlist")
    v.add_argument("--target", choices=config.TARGETS, help="se / ae / vr / le")
    v.add_argument("--fail-on", choices=("blocker", "major", "minor", "none"),
                   help="what fails the run (default: major)")
    v.add_argument("--strict", action="store_true", help="exit 3 when a rule could not run")
    v.add_argument("--lines", action="store_true",
                   help="point a record finding at its line in a Spriggit YAML (needs spriggit; "
                        "slow, and serializes every plugin with findings)")
    v.add_argument("--json", help="write the machine report here")
    v.add_argument("--markdown", help="write a PR-ready Markdown report here")
    v.add_argument("-q", "--quiet", action="store_true", help="only the JSON/Markdown, no terminal report")
    v.set_defaults(func=_verify)

    s = sub.add_parser("scan", help="secrets and personal-data scan only (CH-SEC-*): a mod folder, a zip, or an "
                                    "app's source tree, before it is committed or shipped")
    s.add_argument("package")
    s.add_argument("--config", help="codehair.json (allow_secrets, ignore)")
    s.add_argument("--fail-on", choices=("blocker", "major", "minor", "none"), help="default: major")
    s.add_argument("--strict", action="store_true", help="exit 3 when a file could not be scanned")
    s.add_argument("--json", help="write the machine report here")
    s.add_argument("--markdown", help="write a Markdown report here")
    s.add_argument("-q", "--quiet", action="store_true")
    s.set_defaults(func=_verify, only=["CH-SEC"], baseline=None, expect_version=None, mods_root=None,
                   papyrus_log=None, champollion=None, load_order_dir=None, no_papyrus=True, profile="installed",
                   target=None, lines=False)

    sub.add_parser("papyrus", add_help=False,
                   help="the Papyrus review on its own: a mod, a plugin, or every mod in an MO2 profile "
                        "(--profile), with a Papyrus log, suppression and a baseline diff; "
                        "`codehair papyrus --help` lists the options")

    m = sub.add_parser("manifest", help="write the baseline manifest for this package")
    m.add_argument("package")
    m.add_argument("-o", "--output", default="-")
    m.add_argument("--version", help="the version this package is")
    m.add_argument("--no-records", action="store_true",
                   help="omit per-record fingerprints: a smaller manifest, but no record-level "
                        "scope and CH-BL-002 reports a note instead of running")
    m.set_defaults(func=_manifest)

    r = sub.add_parser("rules", help="list the rule catalogue")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--markdown", action="store_true", help="docs/RULES.md form")
    g.add_argument("--json", action="store_true")
    r.add_argument("-o", "--output")
    r.set_defaults(func=_rules)

    e = sub.add_parser("explain", help="describe one rule")
    e.add_argument("rule_id")
    e.set_defaults(func=_explain)
    return p


def _rule_prefixes(text):
    return [part.strip() for part in text.split(",") if part.strip()]


def _has_console():
    """True when this process has a console: a child then shares it (no window opens, Ctrl+C reaches it), even with
    output redirected to a file. Outside Windows there are no console windows, so always True."""
    if os.name != "nt":
        return True
    import ctypes
    return bool(ctypes.windll.kernel32.GetConsoleWindow())


def _papyrus(argv):
    """`codehair papyrus ...`: the vendored Papyrus review, run on its own.

    verify runs it on one package; this is the same engine for a whole MO2 profile (--profile, --limit),
    a mod by name (--mods-dir/--mod), a plugin (--plugin), a real log (--log), accepted findings
    (--suppress/--write-suppress/--reason) and a diff against an earlier run (--baseline/--only-new).
    Every option is the engine's own; this adds Champollion discovery and a default report folder.
    """
    import subprocess
    NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window for child processes on Windows
    import tempfile
    import time

    from .checks import papyrus as pap

    args = list(argv)
    env = dict(os.environ)
    champ = None
    if "--champollion" in args:
        at = args.index("--champollion")
        if at + 1 >= len(args):
            return _fail("--champollion needs a path")
        champ = args[at + 1]
        del args[at:at + 2]
    champ = champ or pap.champollion(config.load(None))
    if champ:
        env["CHAMPOLLION"] = champ
    env.setdefault("MOD_ISSUE_FINDER_CACHE", os.path.join(tempfile.gettempdir(), "codehair-mif-cache"))
    asking = {"--self-test", "-h", "--help"} & set(args)
    if not asking and not any(a == "--out" or a.startswith("--out=") for a in args):
        args += ["--out", os.path.join("codehair-papyrus-reports", time.strftime("%Y%m%d-%H%M%S"))]
    # The child prints its report to this terminal: it shares our console, which never opens a window. Only with no
    # console at all (pythonw, a scheduled task) would Windows open one, so then it runs with none.
    # With no window the child gets a console of its own, so it is handed our output handles explicitly (a pipe or
    # file we write to keeps receiving its report).
    def handle(stream):
        try:
            return stream.fileno()
        except (AttributeError, OSError, ValueError):
            return None
    has_console = _has_console()
    out, err = (None, None) if has_console else (handle(sys.stdout), handle(sys.stderr))
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()
    return subprocess.run([sys.executable, "-B", pap.VENDOR] + args, env=env, stdout=out, stderr=err,
                          creationflags=0 if has_console else NO_WINDOW).returncode


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "papyrus":
        return _papyrus(argv[1:])
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
