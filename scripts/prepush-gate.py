#!/usr/bin/env python3
"""The local pre-push gate: what a push must pass at the desk before it costs a CI round.

    python scripts/prepush-gate.py [--base REV] [--python EXE] [--no-reuse]

Full suites run on GitHub CI, never on the dev machine (user ruling 2026-10-18). This is the targeted set that
catches what actually turned CI red: of the ten red full-qualification runs between 2026-10-26 and 2026-10-30,
seven failed on something below -- a moved mutation anchor, a corpus row no longer reproduced, a stale pin
audit, a test module that was not in the pusher's local set -- and each cost a 4-5 hour round (user ruling
2026-10-31: no push without this gate; it is installed as the maintainers' git pre-push hook, never shipped).

Steps, each red on its own:
  1. collection: `pytest --collect-only tests/` collects at least the recorded floors (.github/ci-leg.json: the
     suite part plus the mutation part) with no errors -- a module that stopped importing, or a floor the push
     should have raised;
  2. drift: the generated agent files match agent/ (scripts/gen_agent_trees.py --check) and GUARD-FILES.sha256 is
     fresh (scripts/gen-guard-hashes.py --check);
  3. sentinels: the deterministic test files that fail CI whole when stale (SENTINELS below), plus the tests for
     the files this push changes (`git diff --name-only BASE...HEAD`: a changed test file runs itself; a changed
     tools/ or scripts/ module runs every tests/test_*<its stem>*.py and every test file that imports it; the
     guard adapters run the wrapper tests; and test files whose text names a changed file's basename are
     considered). Run one process per selected test file, at most eight at once. Mutation execution and slow or
     load-sensitive suites stay on CI.

BASE defaults to the branch's upstream, else the merge-base with origin/master. A dirty working tree is reported
and disables pass reuse. An exact local pass can reuse the selected tests. Collection, drift, lint and the
tests that read every test file or every document (ALWAYS_TESTS) run each time.
Exit 0 = passed, 1 = a step failed, 2 = could not run.
Runs under the resource budget when the hook launches it (rb.py); prints each step's seconds so growth is seen.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# These read every test file or every document. A new file can break one while naming nothing it covers, so no
# changed-file rule selects them. test_every_scanner_is_listed fails when another such test is left out, for the ways of
# listing files that it recognises (its helper names the others).
ALWAYS_TESTS = {
    "tests/test_automod_docs_pinned.py",
    "tests/test_env_scrub.py",
    "tests/test_no_bare_return_in_a_test.py",
    "tests/test_no_conflict_markers.py",
    "tests/test_no_real_install_path.py",
    "tests/test_prepush_gate.py",          # holds the check of this list, which reads every test file
    "tests/test_temp_hygiene.py",
    "tests/test_test_shims_executable.py",
}
SENTINELS = [
    "tests/test_mutation_anchors.py",      # every twin's anchor occurs exactly once (6 of the week's reds)
    "tests/test_mutation_inventory.py",    # anchors unique, Python mutants compile
    "tests/test_skyguard_codes.py",        # every rule and corpus row maps to one code
    "tests/test_thirdparty_audit.py",      # pins and their audit
    "tests/test_spriggit_fixture.py",      # the Spriggit pin agrees with the manifest
    "tests/test_codex_definitions.py",     # the frozen Codex hook definitions
    "tests/test_gen_agent_trees.py",       # agent/ -> generated files
    "tests/test_ci_leg.py",                # the CI tripwires
    "tests/test_workflows.py",             # the workflow files
    "tests/test_root_builder.py",          # the list of names at the top of the repository; a new one selects no test
    *sorted(ALWAYS_TESTS),                 # also on a reused pass: an untracked new file can turn these red
    # NOT here: tests/test_release_build.py and test_release_payload.py build a release payload per case and ran the
    # gate past its 20-minute step limit (2026-10-31); CI's release-build job runs them on every push, and the pin
    # audits that actually went stale (thirdparty, spriggit) are above. They still run when the push changes them.
]
CI_ONLY = {
    "tests/test_mutations.py",
    "tests/test_guard_corpus.py",
    "tests/test_rule_messages.py",
    "tests/test_skyguard_timing.py",
    "tests/test_python_fallback.py",
    "tests/test_hook_deadline.py",
    "tests/test_housekeep_rules.py",
    "tests/test_setup_agent.py",          # full setup runs in independent installed fixtures
    "tests/test_setup_paths.py",
    "tests/test_review_v4_opus_tools.py",  # full setup.sh runs too; it hangs on this dev machine since v4.4.4 or
                                          # earlier (a local shim loop, under investigation); CI runs it every push
}
# changed path prefix -> extra test files (a changed test file always runs itself)
PATH_TESTS = {
    # House Carl: no test file is named after gateway.py/runtime.py/files.py, and the reader is not Python at all
    "tools/housecarl_integration/": ["tests/test_housecarl.py", "tests/test_housecarl_helper_visibility.py"],
    "scripts/build_housecarl_reopen.py": ["tests/test_housecarl.py"],
    "agent/guards/": ["tests/test_skyguard_shell.py", "tests/test_skyguard_write.py"],
    "agent/": ["tests/test_gen_agent_trees.py"],
    ".github/": ["tests/test_workflows.py", "tests/test_ci_leg.py"],
    "scripts/build_release_zip.py": ["tests/test_release_build.py", "tests/test_release_payload.py"],
    "scripts/build-release-zip.sh": ["tests/test_release_build.py", "tests/test_release_payload.py"],
    "tools/check-release-payload.py": ["tests/test_release_payload.py"],
    "tests/guard_corpus/": ["tests/test_skyguard_codes.py"],
    "tests/conftest.py": ["tests/test_ci_leg.py"],
}
# changed module -> the file that puts it in its own place when imported: tests reach the module by that file's name
IMPORTED_AS = {
    "tools/modding_harness/preferences.py": "tools/skyguard/prefs.py",
    "tools/modding_harness/shared_claims.py": "tools/shared_claims.py",
}


def _git(*args):
    result = subprocess.run(["git", *args], cwd=REPO, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            creationflags=HIDDEN)
    return result.stdout.strip() if result.returncode == 0 else None


def base_rev(explicit):
    if explicit:
        return explicit
    up = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if up and _git("rev-parse", "--verify", "-q", up):
        return up
    for ref in ("origin/master", "origin/main", "master"):
        mb = _git("merge-base", "HEAD", ref)
        if mb:
            return mb
    return ""


def base_readable(base):
    """A typo in --base would otherwise read as "nothing changed" and run no changed-file tests."""
    return bool(base) and bool(_git("rev-parse", "--verify", "-q", base + "^{commit}"))


def changed_files(base):
    out = _git("diff", "--name-only", base + "...HEAD")
    if out is None:
        raise ValueError(f"cannot diff {base} against HEAD; check that they share history")
    return [l.replace("\\", "/") for l in out.splitlines() if l.strip()]


def probe(command):
    try:
        result = subprocess.run(command, cwd=REPO, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
                                creationflags=HIDDEN)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def preflight(py):
    git = shutil.which("git")
    if not git or not probe([git, "--version"]):
        raise ValueError("Git must be installed and on PATH")
    candidates = [os.environ.get("TOOLKIT_BASH"), shutil.which("bash"),
                  r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe",
                  "/bin/bash", "/usr/bin/bash"]
    bash = next((candidate for candidate in candidates if candidate and Path(candidate).is_file()
                 and probe([candidate, "--noprofile", "--norc", "-c", "printf toolkit-ok"]) == "toolkit-ok"), None)
    if not bash:
        raise ValueError("install Bash or set TOOLKIT_BASH to a working executable")
    # Match the Bash that pytest's fixtures will use, even when bare bash resolves to WSL.
    os.environ["TOOLKIT_BASH"] = str(Path(bash).resolve())
    python = probe([py, "-B", "-c", "import json, sys, pytest, ruff, yaml; "
                    "from importlib.metadata import distributions; "
                    "assert sys.version_info >= (3, 10); "
                    "print(json.dumps([sys.executable, sys.version, "
                    "sorted((d.name, d.version) for d in distributions())]))"])
    if not python:
        raise ValueError(f"use --python with Python 3.10+ and install the dev requirements from requirements.lock ({py})")
    node = shutil.which("node")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    # Node-based tests can skip without their optional tools. Such a run is still valid,
    # but it cannot leave a reusable pass for a toolchain with different capabilities.
    commands = [git, os.environ["TOOLKIT_BASH"], node, npm]
    if not all(commands):
        print("prepush-gate: Node.js or npm unavailable; pass reuse disabled")
        return None
    try:
        py_exe = json.loads(python)[0]
        executables = [Path(path).resolve() for path in [*commands, py_exe]]
        return [python, [(str(path), stat.st_size, stat.st_mtime_ns)
                         for path in executables for stat in [path.stat()]],
                probe([git, "--version"]), probe([bash, "--version"]), probe([node, "--version"]),
                probe([npm, "--version"])]
    except (OSError, ValueError):
        return None


def pass_key(base, files, toolchain, head, status):
    if status != "" or not head or not all(toolchain or ()):
        return None
    # The resource budget gives each run a fresh pressure file for worker dispatch.
    # The path is bookkeeping. Keep the resource cap and test environment in the key.
    bookkeeping = {"_", "SHLVL", "PROMPT", "RB_PRESSURE_FILE"}
    env = {name: value for name, value in os.environ.items() if name not in bookkeeping}
    binding = [1, hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), head, base, files, toolchain, env]
    return hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()


def checkout_state():
    return (_git("rev-parse", "--verify", "HEAD"),
            _git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"))


def remove_pass(path):
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        print(f"prepush-gate: cannot invalidate local pass record: {exc}")
        return False
    return True


def read_pass(path):
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def write_pass(path, key):
    try:
        path.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as fh:
            staged = Path(fh.name)
            try:
                fh.write(key + "\n")
                fh.close()
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
    except OSError as exc:
        print(f"prepush-gate: cannot save local pass record: {exc}")


def referencing_tests(changed, test_dir=None):
    """Every tests/test_*.py whose TEXT names a changed file's basename.

    Stem matching alone missed CI run 41254615914's three deterministic reds on all 8 legs: the batch changed
    full-qualification.yml, ci.yml and build_release_zip.py, and test_dependency_locks / test_pr_ci_policy /
    test_verify_release each assert on those files by name without sharing a stem with them. A test that spells the
    changed file is the test that will go red on it; selecting by reference is what CI would have shown.
    """
    test_dir = test_dir or REPO / "tests"
    names = {Path(p).name for p in changed if not (p.startswith("tests/test_") and p.endswith(".py"))}
    # A test can reach a workflow through its folder, naming no file: X4 CI run 41399417477 went red on all four legs
    # on a test that globs .github/workflows, and name matching had skipped it.
    if any(p.startswith(".github/workflows/") for p in changed):
        names.add(".github/workflows")
    if not names:
        return []
    out = []
    for f in sorted(test_dir.glob("test_*.py")):
        if f.name == "test_mutations.py":
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(n in text for n in names):
            out.append(f.relative_to(REPO).as_posix())
    return out


def module_names(path):
    """The names a test can import a changed tools/ or scripts/ module by: its stem directly in those folders, the
    dotted name inside a package there. Empty for anything else."""
    parts = Path(path).with_suffix("").parts
    if not path.endswith(".py") or len(parts) < 2 or parts[0] not in ("tools", "scripts"):
        return set()
    top, inside = parts[0], parts[1:]
    if not all((REPO / top / Path(*inside[:depth]) / "__init__.py").is_file() for depth in range(1, len(inside))):
        return set()
    if inside[-1] == "__init__":
        inside = inside[:-1]
    return {".".join(inside)}


def importing_tests(changed, test_dir=None):
    """Every tests/test_*.py that imports a changed module. Name matching misses `from skyguard import shellparse`.

    Direct imports only: following imports of imports would select nearly every test for a widely used module. A
    test file that does not parse is selected, so that the gate shows the fault.
    """
    test_dir = test_dir or REPO / "tests"
    reached_as = [IMPORTED_AS[p] for p in changed if p in IMPORTED_AS]
    wanted = set().union(*map(module_names, [*changed, *reached_as]))
    if not wanted:
        return []
    out = []
    for f in sorted(test_dir.glob("test_*.py")):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")     # a test file's invalid escapes are not the gate's business
                nodes = list(ast.walk(ast.parse(f.read_bytes())))
        except (OSError, SyntaxError, ValueError):
            out.append(f.relative_to(REPO).as_posix())
            continue
        imported = set()
        for node in nodes:
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                imported.add(node.module)
                imported.update(node.module + "." + alias.name for alias in node.names)
        if imported & wanted:
            out.append(f.relative_to(REPO).as_posix())
    return out


def tests_for(changed, ci_only=False):
    """The test files this push runs for CHANGED; with ci_only, instead the ones CI_ONLY holds back for CI."""
    want = []
    for p in changed:
        if p in CI_ONLY:
            continue
        if p.startswith("tests/test_") and p.endswith(".py"):
            want.append(p)
        for prefix, tests in PATH_TESTS.items():
            if p.startswith(prefix):
                want.extend(tests)
        if (p.startswith("tools/") or p.startswith("scripts/")) and p.endswith(".py"):
            stem = Path(p).stem.replace("-", "_")
            want.extend(sorted(Path(f).as_posix() for f in glob.glob(str(REPO / "tests" / ("test_*" + stem + "*.py")))))
    want.extend(referencing_tests(changed))
    want.extend(importing_tests(changed))
    seen, out = set(), []
    for t in want:
        rel = str(Path(t).as_posix()).replace(str(REPO.as_posix()) + "/", "")
        if rel not in seen and (rel in CI_ONLY) == ci_only and (REPO / rel).is_file():
            seen.add(rel)
            out.append(rel)
    return out


class Gate:
    def __init__(self):
        self.failed = []
        self.t0 = time.time()

    def step(self, name, cmd, *, check=None, timeout=900):
        """Run one step with a hard timeout. Output streams to a log file, so a hang (two gates hung on a pytest
        grandchild on 2026-10-31) is killed at the limit and reported with the last lines written -- under -v, the
        test that was running -- instead of holding the push and the resource budget open."""
        t = time.time()
        print("== {}".format(name), flush=True)
        timed_out = False
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as fh:
            try:
                rc = subprocess.run(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                    timeout=timeout, creationflags=HIDDEN).returncode
            except subprocess.TimeoutExpired:
                rc, timed_out = 124, True
            fh.seek(0)
            out = fh.read()
        r = subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")
        ok = rc == 0
        problems = []
        if check is not None:
            problems = check(r)
            ok = ok and not problems
        secs = time.time() - t
        if not ok:
            tail = out.strip().splitlines()[-40:]
            print("\n".join("   " + l for l in tail))
            for p in problems:
                print("   " + p)
            if timed_out:
                print(f"   TIMED OUT after {timeout} s; the last line above is the test that was running")
            self.failed.append(name)
        print("   {} in {:.0f}s".format("ok" if ok else "FAILED", secs), flush=True)
        return ok


    def parallel(self, steps, workers=None):
        """Run steps at once, at most `workers` at a time, each to its own log and under its own timeout from when it starts; report
        each as step() would. A free worker takes the next step, so nothing has to predict what a step costs."""
        t = time.time()
        steps = list(steps)
        limit = workers or len(steps) or 1
        procs = []
        waiting = 0
        with ExitStack() as logs:
            try:
                while waiting < len(steps) or any(p[4] is None for p in procs):
                    while waiting < len(steps) and sum(p[4] is None for p in procs) < limit:
                        name, cmd, timeout, *env = steps[waiting]
                        print("== {} (parallel)".format(name), flush=True)
                        fh = logs.enter_context(tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace"))
                        proc = subprocess.Popen(cmd, cwd=REPO, env=env[0] if env else None, stdin=subprocess.DEVNULL,
                                                stdout=fh, stderr=subprocess.STDOUT, creationflags=HIDDEN)
                        procs.append([name, proc, fh, time.time() + timeout, None])
                        waiting += 1
                    for p in procs:
                        if p[4] is not None:
                            continue
                        p[4] = p[1].poll()
                        if p[4] is None and time.time() > p[3]:
                            p[1].kill()
                            p[1].wait()
                            p[4] = 124
                    time.sleep(0.5)
            finally:
                for _, proc, _, _, status in procs:
                    if status is None and proc.poll() is None:
                        proc.kill()
                        proc.wait()
            for name, _, fh, _, rc in procs:
                fh.seek(0)
                lines = fh.read().strip().splitlines()
                if rc != 0:
                    print(f"-- {name}:")
                    print("\n".join("   " + line for line in lines[-25:]))
                    if rc == 124:
                        print("   TIMED OUT; the last line above is the test that was running")
                    self.failed.append(name)
                m = re.search(r"=+ (.*) in ([0-9.]+)s", lines[-1] if lines else "")
                print("   {}: {} in {}s".format(name, "ok" if rc == 0 else "FAILED", m.group(2) if m else "?"), flush=True)
        print("   parallel block done in {:.0f}s".format(time.time() - t), flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="", help="compare against this revision (default: upstream, else origin/master)")
    ap.add_argument("--python", default=sys.executable, help="interpreter that has pytest (default: this one)")
    ap.add_argument("--no-reuse", action="store_true", help="rerun selected tests even when an exact local pass exists")
    ap.add_argument("--root", type=Path, default=None,
                    help="the checkout to gate (default: this script's repo); the hook passes the tree being pushed")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")   # a cp1252 console must not crash the gate on a test's output
        except Exception:                           # (UnicodeEncodeError printing a failing step, X4, 2026-11-01)
            pass
    global REPO
    if a.root is not None:
        REPO = a.root.resolve()
        if not (REPO / "tests").is_dir() or not (REPO / ".github" / "ci-leg.json").is_file():
            print("prepush-gate: {} is not a toolkit checkout (no tests/ or .github/ci-leg.json)".format(REPO))
            return 2
    py = a.python
    receipt = REPO / ".pytest_cache" / "prepush-pass"
    previous = None if a.no_reuse else read_pass(receipt)
    can_reuse = remove_pass(receipt)
    try:
        toolchain = preflight(py)
        base = base_rev(a.base)
        if not base_readable(base):
            raise ValueError(f"cannot read a base revision ({base or 'none'}); pass --base <revision>")
        base = _git("rev-parse", "--verify", base + "^{commit}")
        head, dirty = checkout_state()
        if base is None or head is None or dirty is None:
            raise ValueError("cannot read the checkout state")
        changed = changed_files(base)
    except (OSError, ValueError) as exc:
        print(f"prepush-gate: {exc}")
        return 2
    spec = json.loads((REPO / ".github" / "ci-leg.json").read_text(encoding="utf-8"))
    floor = spec["collected_floor"] + spec["parts"]["mutations"]["collected_floor"]
    print("prepush-gate: {} @ {}  base {}  {} changed file(s){}".format(
        _git("rev-parse", "--abbrev-ref", "HEAD"), head[:12], base[:12],
        len(changed), "  [DIRTY TREE: the gate runs on the tree, the push sends the commits]" if dirty else ""))
    g = Gate()
    pyt = [py, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q"]

    def collect_check(r):
        # Node ids never count: test_ci_leg's own parameter ids carry "collected 12 items"-shaped text (the first
        # version of this check read one of those and reported 12 < floor on a 17,018-test collection).
        lines = [l for l in r.stdout.splitlines() if "::" not in l]
        m = next((m for l in reversed(lines) for m in [re.search(r"(\d+) tests? collected", l)] if m), None)
        if not m:
            return ["no 'N tests collected' line"]
        n = int(m.group(1))
        out = []
        if any(re.search(r"\d+ errors?\b", l) for l in lines if "collected" in l or l.startswith("=")):
            out.append("collection reported errors: a module did not import")
        if n < floor:
            out.append("collected {} < floor {} (ci-leg.json suite + mutations)".format(n, floor))
        else:
            print("   collected {} (floor {})".format(n, floor))
        return out
    g.step("collection against the recorded floors", pyt + ["--collect-only", "tests/"], check=collect_check)
    g.step("generated agent files match agent/", [py, "-B", "scripts/gen_agent_trees.py", "--check"])
    g.step("GUARD-FILES.sha256 is fresh", [py, "-B", "scripts/gen-guard-hashes.py", "--check"])
    # CI's blocking lint (ci.yml "ruff" step): an undefined name in a test that was never called reached CI on 6b313f1 because
    # this gate ran no lint. ruff is a declared dev dependency (requirements.txt), so a missing one is a refusal, not a skip.
    tracked_python = _git("ls-files", "*.py")
    if not tracked_python:
        print("prepush-gate: cannot list tracked Python files for lint")
        return 2
    py_files = tracked_python.splitlines()
    g.step("ruff blocking rules (E9,F63,F7,F82)", [py, "-m", "ruff", "check", "--select=E9,F63,F7,F82", *py_files])
    extra = [t for t in tests_for(changed) if t not in SENTINELS]
    missing = [s for s in SENTINELS if not (REPO / s).is_file()]
    if missing:
        print("   sentinel file(s) missing: {}".format(", ".join(missing)))
        g.failed.append("sentinels present")
    files = [s for s in SENTINELS if (REPO / s).is_file()] + extra
    if extra:
        print("   tests for changed files: " + ", ".join(extra))
    held = tests_for(changed, ci_only=True)
    if held:
        # Said every time: a pass here does not mean these ran (they are slow or load-sensitive; CI runs them).
        print("   deferred to CI (not run here): " + ", ".join(held))
    # A process per file keeps a slow test from occupying every worker. Verbose output identifies a timed-out test.
    verbose = [py, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-v", "-rfE", "--durations=10"]
    checked_files = files
    key = pass_key(base, checked_files, toolchain, head, dirty) if can_reuse else None
    if key and key == previous and not g.failed and checkout_state() == (head, ""):
        print("prepush-gate: reusing exact local pass for selected tests")
        files = [name for name in files if name in ALWAYS_TESTS]
    steps = [(name, verbose + [name], 1200) for name in files]
    g.parallel(steps, workers=8)
    total = time.time() - g.t0
    if g.failed:
        print("prepush-gate: FAILED ({}) in {:.0f}s -- fix before pushing; CI would have gone red on it".format(
            ", ".join(g.failed), total))
        return 1
    final_head, final_status = checkout_state()
    if final_head != head or final_status is None or (not dirty and final_status):
        print("prepush-gate: checkout changed during validation; rerun on a stable tree")
        return 1
    if key:
        try:
            current_toolchain = preflight(py)
        except ValueError as exc:
            print(f"prepush-gate: toolchain changed during validation: {exc}")
            return 1
        if key != pass_key(base, checked_files, current_toolchain, final_head, final_status):
            print("prepush-gate: pass inputs changed during validation; rerun with stable inputs")
            return 1
        write_pass(receipt, key)
    print("prepush-gate: passed in {:.0f}s{}".format(total, "  (over 15 min: trim or shard this gate)" if total > 900 else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
