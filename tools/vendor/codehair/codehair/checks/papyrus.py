"""Script-level checks that need real files and the Champollion decompiler.

Two families live here:

* CH-PAP-001..010: the plugin/script binding review. The work is done by the vendored
  `codehair/vendor/mod_issue_finder.py` (the standalone mod-issue-finder tool), run as a subprocess so its globals,
  its `sys.exit` and its printing never touch this process. Each finder check becomes one CodeHair rule, graded
  DEFINITE -> major, LIKELY -> minor, REVIEW -> info, with the finder's own evidence word kept.
* CH-SCR-004: a shipped `.pex` is decompiled and compared with the `.psc` that claims to be its source.

A zip is never extracted whole (design rule 3): only plugins, scripts and archives are written to a scratch folder,
every entry is checked with the same unsafe-path test CH-PKG-001 uses, and the folder is removed at exit.
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window for child processes on Windows
import sys
import tempfile
import time
import zipfile

from ..model import Finding, Note
from . import rule
from .content import _script_index, _source_for
from .packaging import ABSOLUTE_RE

VENDOR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vendor", "mod_issue_finder.py")

# finder check id -> CodeHair rule id. The order is the report order.
PAP_RULES = (
    ("CH-PAP-001", "A1"), ("CH-PAP-002", "A2"), ("CH-PAP-003", "A3"), ("CH-PAP-004", "A5"),
    ("CH-PAP-005", "B7"), ("CH-PAP-006", "B8"), ("CH-PAP-007", "B10"), ("CH-PAP-008", "C13"),
    ("CH-PAP-009", "D2"), ("CH-PAP-010", "D3"),
)
FIRST_RULE = PAP_RULES[0][0]
TIER_SEVERITY = {"DEFINITE": "major", "LIKELY": "minor", "REVIEW": "info"}
EXTRACT = (".pex", ".psc", ".esp", ".esm", ".esl", ".bsa")
SCRIPTY = (".pex", ".psc", ".bsa")
MAX_EXTRACT_BYTES = 2 * 1024 ** 3
FINDER_TIMEOUT = 1800
DECOMPILE_TIMEOUT = 30


# ---------------------------------------------------------------- scratch folders

def _scratch(prefix):
    path = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, path, True)
    return path


def _safe(path):
    return not (ABSOLUTE_RE.match(path) or "\\" in path or ".." in path.split("/"))


def workdir(ctx):
    """(folder holding the package's plugins and scripts, error). A folder package is read in place."""

    def build():
        label = ctx.package.label
        if os.path.isdir(label):
            return label, None
        picked = [e for e in ctx.entries() if e.path.lower().endswith(EXTRACT) and _safe(e.path)]
        if sum(e.size for e in picked) > MAX_EXTRACT_BYTES:
            return None, "the plugins, scripts and archives in this package exceed {} GiB; extract it yourself and " \
                         "pass the folder".format(MAX_EXTRACT_BYTES // 1024 ** 3)
        tmp = _scratch("codehair-pkg-")
        base = os.path.abspath(tmp) + os.sep
        with zipfile.ZipFile(label) as zf:
            infos = {i.filename: i for i in zf.infolist()}
            for e in picked:
                info = infos.get(e.path)
                if info is None:
                    continue
                dest = os.path.abspath(os.path.join(tmp, *e.path.split("/")))
                if not dest.startswith(base):          # belt and braces after _safe
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                try:                                    # keep the packaged time: the mtimes are evidence too
                    stamp = time.mktime(tuple(info.date_time) + (0, 0, -1))
                    os.utime(dest, (stamp, stamp))
                except (OverflowError, ValueError, OSError):
                    pass
        return tmp, None

    return ctx.cache("workdir", build)


def champollion(cfg):
    for candidate in (cfg.get("champollion"), os.environ.get("CHAMPOLLION")):
        if candidate and os.path.isfile(candidate):
            return candidate
    for name in ("Champollion.exe", "Champollion"):
        found = shutil.which(name)
        if found:
            return found
    return None


# ---------------------------------------------------------------- the finder family

def _has_scripts(ctx):
    return any(e.path.lower().endswith(SCRIPTY) for e in ctx.entries())


def _finder(ctx):
    """({'data': findings.json, 'root': folder}, error). Runs once per verification."""

    def build():
        root, err = workdir(ctx)
        if err:
            return None, err
        out = _scratch("codehair-mif-")
        env = dict(os.environ)
        champ = champollion(ctx.cfg)
        if champ:
            env["CHAMPOLLION"] = champ
        env["MOD_ISSUE_FINDER_CACHE"] = os.path.join(tempfile.gettempdir(), "codehair-mif-cache")
        cmd = [sys.executable, "-I", "-B", VENDOR, "--mod", root, "--out", out, "--quiet", "--no-stale-check"]
        # A FOMOD keeps its plugins in subfolders (esl/, regular/), where the finder's own folder scan does not look.
        for e in ctx.entries():
            if e.path.lower().endswith((".esp", ".esm", ".esl")) and _safe(e.path):
                cmd += ["--plugin", os.path.join(root, *e.path.split("/"))]
        log = ctx.opt("papyrus_log") or ctx.cfg.get("papyrus_log")
        if log:
            cmd += ["--log", log]
        if ctx.cfg.get("load_order_dir"):
            cmd += ["--profile-dir", ctx.cfg["load_order_dir"]]
        if ctx.cfg.get("papyrus_suppress"):
            cmd += ["--suppress", ctx.cfg["papyrus_suppress"]]
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=FINDER_TIMEOUT,
                                 creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return None, "the Papyrus review timed out after {} s".format(FINDER_TIMEOUT)
        except OSError as exc:
            return None, "the Papyrus review could not start: {}".format(exc)
        path = os.path.join(out, "findings.json")
        if not os.path.isfile(path):
            lines = [l for l in (run.stdout + run.stderr).splitlines() if l.strip()]
            why = next((l for l in lines if "COULD NOT CHECK" in l or "NOTHING CHECKED" in l),
                       lines[-1] if lines else "no output")
            return None, "the Papyrus review wrote no result: {}".format(why.strip()[:240])
        with open(path, "r", encoding="utf-8") as f:
            return {"data": json.load(f), "root": root}, None

    return ctx.cache("papyrus-finder", build)


def _relative(source, root, script):
    if source:
        try:
            rel = os.path.relpath(source, root)
        except ValueError:
            rel = ""
        if rel and not rel.startswith(".."):
            return rel.replace(os.sep, "/")
    return script


def _emit(ctx, rule_id, check):
    if ctx.cfg.get("papyrus") is False or not _has_scripts(ctx):
        return []
    log = ctx.opt("papyrus_log") or ctx.cfg.get("papyrus_log")
    if check in ("D2", "D3") and not log:
        if check == "D2":
            return [Note(rule_id, "CH-PAP-009 and CH-PAP-010 read what the ENGINE logged and need a Papyrus log "
                                  "(--papyrus-log FILE); without one they did not run")]
        return []
    result, err = _finder(ctx)
    out = []
    if result is None:
        return [Note(rule_id, err)] if rule_id == FIRST_RULE else []
    data = result["data"]
    if rule_id == FIRST_RULE:
        # "no load order was consulted" is the normal state of a release gate; --load-order-dir is the opt-in.
        gaps = [g for g in data.get("gaps", []) if g and "load order" not in g.lower()]
        if gaps:
            more = " (+{} more)".format(len(gaps) - 3) if len(gaps) > 3 else ""
            out.append(Note(rule_id, "the Papyrus review could not read everything: {}{}".format(
                " | ".join(g[:200] for g in gaps[:3]), more)))
    # One finding per (script, message with its numbers removed): 17 calls of one GetFormFromFile target in one
    # script are one problem, and the lines are listed in it.
    groups = {}
    for f in data.get("findings", []):
        if f.get("check") == check:
            key = (f.get("script", ""), f.get("tier"), re.sub(r"\d+", "#", f.get("what", "")))
            groups.setdefault(key, []).append(f)
    for (script, tier, _), items in groups.items():
        first = items[0]
        lines = sorted({int(i["line"]) for i in items if i.get("line")})
        file = _relative(first.get("source"), result["root"], script)
        more = "" if len(items) == 1 else " (x{}; lines {}{})".format(
            len(items), ", ".join(str(n) for n in lines[:8]), ", ..." if len(lines) > 8 else "")
        detail = "{} {}".format(first.get("detail", ""),
                                "Fix idea (not applied): {}.".format(first["fix"]) if first.get("fix") else "")
        logged = sum(int(i.get("log_entries") or 0) for i in items[:1])
        if logged:
            detail += " The Papyrus log shows this script {} time(s).".format(logged)
        out.append(Finding(rule_id, TIER_SEVERITY.get(tier, "info"),
                           "{}{}: {}{}".format(script, ":{}".format(lines[0]) if lines else "", first.get("what", ""), more),
                           detail.strip(), file,
                           first.get("evidence") if first.get("evidence") in ("MEASURED", "READ", "INFERRED", "ASSUMED")
                           else "INFERRED", line=lines[0] if lines else 0))
    return out


def _register():
    for rule_id, check in PAP_RULES:
        def make(rule_id=rule_id, check=check):
            def check_fn(ctx):
                return _emit(ctx, rule_id, check)

            check_fn.__name__ = "papyrus_" + check.lower()
            return check_fn

        rule(rule_id)(make())


_register()


# ---------------------------------------------------------------- CH-SCR-004: .pex against its .psc

# Champollion prints an event handler as `Function OnX`, so an Event and a Function are one kind here ("callable").
# OnBeginState / OnEndState are inserted by the compiler for any script that has states: not authored, never compared.
_DECL = (
    ("property", re.compile(r"^\s*(?:[A-Za-z_][\w:]*(?:\[\])?\s+)property\s+([A-Za-z_]\w*)", re.I | re.M)),
    ("callable", re.compile(r"^\s*(?:[A-Za-z_][\w:]*(?:\[\])?\s+)?function\s+([A-Za-z_]\w*)", re.I | re.M)),
    ("callable", re.compile(r"^\s*event\s+([A-Za-z_]\w*)", re.I | re.M)),
)
COMPILER_MADE = {"onbeginstate", "onendstate"}


def declarations(text):
    """{(kind, name.casefold())} a Papyrus source (or a decompiled one) declares."""
    text = re.sub(r";/.*?/;", "", text, flags=re.S)
    text = re.sub(r";[^\n]*", "", text)
    found = {(kind, m.group(1).casefold()) for kind, rx in _DECL for m in rx.finditer(text)}
    return {d for d in found if d[1] not in COMPILER_MADE}


# Champollion's assembly listing (-a) names every property and function (events included) even when it cannot rebuild a
# function's control flow for the .psc ("Orphaned nodes", "Failed to rebuild control flow"). The compiler adds GetState
# and GotoState to every script; the decompiled .psc leaves them out, so they are not compared either.
_ASM_DECL = (
    ("property", re.compile(r"^\s*\.property\s+([A-Za-z_]\w*)", re.M)),
    ("callable", re.compile(r"^\s*\.function\s+([A-Za-z_]\w*)", re.M)),
)
ASM_COMPILER_MADE = COMPILER_MADE | {"getstate", "gotostate"}


def asm_declarations(text):
    """{(kind, name.casefold())} a Champollion assembly listing declares, compiler-made functions left out."""
    found = {(kind, m.group(1).casefold()) for kind, rx in _ASM_DECL for m in rx.finditer(text)}
    return {d for d in found if d[1] not in ASM_COMPILER_MADE}


def _assemble(exe, pex_path, out_dir):
    """The assembly listing of a .pex, or None. -p goes to the same scratch folder: a script Champollion CAN rebuild
    would otherwise be written as .psc into the current folder."""
    out = os.path.join(out_dir, os.path.splitext(os.path.basename(pex_path))[0] + ".pas")
    try:
        subprocess.run([exe, "-a", out_dir, "-p", out_dir, pex_path], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=DECOMPILE_TIMEOUT, check=False,
                       creationflags=NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    for _ in range(30):                                   # as _decompile: the file may not be complete at return
        if os.path.isfile(out) and os.path.getsize(out):
            with open(out, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            if re.search(r"^\s*\.object\b", text, re.M):
                return text
        time.sleep(0.1)
    return None


def _decompile(exe, pex_path, out_dir):
    out = os.path.join(out_dir, os.path.splitext(os.path.basename(pex_path))[0] + ".psc")
    try:
        subprocess.run([exe, "-p", out_dir, pex_path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=DECOMPILE_TIMEOUT, check=False, creationflags=NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    for _ in range(30):                                   # Champollion can return before the file is complete
        if os.path.isfile(out) and os.path.getsize(out):
            with open(out, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            if re.search(r"^\s*scriptname\b", text, re.I | re.M):
                return text
        time.sleep(0.1)
    return None


@rule("CH-SCR-004")
def pex_versus_source(ctx):
    pex, psc = _script_index(ctx)
    if not pex:
        return []
    pairs = [(rel, e, _source_for(rel, psc)) for rel, e in sorted(pex.items())]
    pairs = [p for p in pairs if p[2] is not None]
    if not pairs:
        return [Note("CH-SCR-004", "no .psc in the package, so there is nothing to compare")]
    exe = champollion(ctx.cfg)
    if exe is None:
        return [Note("CH-SCR-004", "comparing a .pex with its .psc needs Champollion: set $CHAMPOLLION, put "
                                   "\"champollion\" in codehair.json, or put it on PATH")]
    root, err = workdir(ctx)
    if err:
        return [Note("CH-SCR-004", err)]
    scratch = _scratch("codehair-dec-")
    out, failed = [], []
    for rel, pex_entry, psc_entry in pairs:
        pex_path = os.path.join(root, *pex_entry.path.split("/"))
        if not os.path.isfile(pex_path):
            continue
        decompiled = _decompile(exe, pex_path, scratch)
        if decompiled is not None:
            compiled_decl = declarations(decompiled)
        else:
            listing = _assemble(exe, pex_path, scratch)
            if listing is None:
                failed.append(os.path.basename(pex_entry.path))
                continue
            compiled_decl = asm_declarations(listing)
        source = ctx.package.read(psc_entry.path).decode("utf-8", errors="replace")
        source_decl = declarations(source)
        only_pex = sorted(compiled_decl - source_decl)
        only_psc = sorted(source_decl - compiled_decl)
        if not only_pex and not only_psc:
            continue
        bits = []
        if only_pex:
            bits.append("in the compiled script but not its source: " + ", ".join(
                "{} {}".format(k, n) for k, n in only_pex[:5]))
        if only_psc:
            bits.append("in the source but not the compiled script: " + ", ".join(
                "{} {}".format(k, n) for k, n in only_psc[:5]))
        out.append(Finding(
            "CH-SCR-004", "major",
            "Compiled script does not match its source: {}".format(os.path.basename(pex_entry.path)),
            "Declared properties, functions and events differ ({}). The game runs the .pex, so the source "
            "players read is not what runs.".format("; ".join(bits)), pex_entry.path, "MEASURED"))
    if failed:
        out.append(Note("CH-SCR-004", "could not read {} compiled script(s), so they were not compared: {}".format(
            len(failed), ", ".join(failed[:4]))))
    return out
