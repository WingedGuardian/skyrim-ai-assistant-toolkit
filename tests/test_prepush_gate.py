"""The maintainers' local pre-push gate selects the tests a push can turn red.

scripts/prepush-gate.py never ships (test_release_build / test_release_payload pin that); these tests pin what it
RUNS, because a gate that skips the test CI will fail on is the month of CI rounds it exists to end.
"""
import importlib.util
import os
import subprocess
import sys

import pytest

from conftest import REPO


def _gate():
    spec = importlib.util.spec_from_file_location("prepush_gate", REPO / "scripts" / "prepush-gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_exact_pass_reuse_preserves_always_checks(tmp_path, monkeypatch):
    gate = _gate()
    monkeypatch.setattr(gate, "REPO", tmp_path)
    spec = tmp_path / ".github" / "ci-leg.json"
    spec.parent.mkdir()
    spec.write_text('{"collected_floor":1,"parts":{"mutations":{"collected_floor":1}}}', encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    always = "tests/test_no_real_install_path.py"
    selected = "tests/test_selected.py"
    for name in (always, selected):
        (tmp_path / name).touch()
    monkeypatch.setattr(gate, "SENTINELS", [always, selected])
    monkeypatch.setattr(gate, "_git", lambda *args: selected if args[0] == "ls-files" else args[-1])
    monkeypatch.setattr(gate, "base_readable", lambda base: True)
    monkeypatch.setattr(gate, "changed_files", lambda base: [])
    state = {"head": "commit-1", "status": "", "toolchain": ["python-1"], "result": "ok"}
    monkeypatch.setattr(gate, "checkout_state", lambda: (state["head"], state["status"]))
    monkeypatch.setattr(gate, "preflight", lambda py: state["toolchain"])
    checks, runs = [], []

    def step(self, name, *args, **kwargs):
        checks.append(name)
        (tmp_path / ".pytest_cache").mkdir(exist_ok=True)
        if state["result"] == "always-failure":
            self.failed.append(name)

    def parallel(self, steps, workers):
        runs.append([row[0] for row in steps])
        if state["result"] == "interrupted":
            raise KeyboardInterrupt
        if state["result"] == "test-failure":
            self.failed.append(selected)
        if state["result"] == "dirty-after":
            state["status"] = "?? new.py"

    monkeypatch.setattr(gate.Gate, "step", step)
    monkeypatch.setattr(gate.Gate, "parallel", parallel)
    monkeypatch.setenv("RB_PRESSURE_FILE", str(tmp_path / "first-run.json"))
    monkeypatch.setenv("RB_PARENT_CPU_CAP", "24")
    assert gate.main(["--base", "base-1"]) == 0
    cold_checks = checks.copy()
    monkeypatch.setenv("RB_PRESSURE_FILE", str(tmp_path / "repeat-run.json"))
    assert gate.main(["--base", "base-1"]) == 0
    assert runs == [[always, selected], [always]]
    assert len(cold_checks) == 4 and checks == cold_checks * 2
    monkeypatch.setenv("RB_PARENT_CPU_CAP", "18")
    assert gate.main(["--base", "base-1"]) == 0
    assert runs[-1] == [always, selected]

    for change in ({"head": "commit-2"}, {"toolchain": ["python-2"]}, {"status": "?? stray.py"}):
        state.update(change)
        assert gate.main(["--base", "base-1"]) == 0
        assert runs[-1] == [always, selected]
    state["status"] = ""
    for args in (["--base", "base-1"], ["--base", "base-2"], ["--base", "base-2", "--no-reuse"]):
        assert gate.main(args) == 0
        assert runs[-1] == [always, selected]

    for result in ("always-failure", "test-failure", "interrupted", "dirty-after"):
        state["result"] = result
        if result == "interrupted":
            with pytest.raises(KeyboardInterrupt):
                gate.main(["--base", "base-2", "--no-reuse"])
        else:
            assert gate.main(["--base", "base-2", "--no-reuse"]) == 1
        state.update(result="ok", status="")
        assert gate.main(["--base", "base-2"]) == 0
        assert runs[-1] == [always, selected]


def test_a_changed_file_selects_every_test_that_names_it(tmp_path):
    """CI run 41254615914: full-qualification.yml changed; test_pr_ci_policy asserts on it by name and shares no stem
    with it, so the stem-only gate never ran it and all 8 legs went red on a deterministic assertion."""
    g = _gate()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_pr_ci_policy.py").write_text('def test_x():\n    _workflow("full-qualification.yml")\n', encoding="utf-8")
    (tests / "test_unrelated.py").write_text("def test_y():\n    pass\n", encoding="utf-8")
    (tests / "test_mutations.py").write_text('MUTANTS = ["full-qualification.yml"]\n', encoding="utf-8")
    g.REPO = tmp_path
    picked = g.referencing_tests([".github/workflows/full-qualification.yml"], test_dir=tests)
    assert picked == ["tests/test_pr_ci_policy.py"], picked        # named: yes; unrelated: no; the mutation gate: never


def test_a_changed_workflow_selects_a_test_that_only_names_the_folder(tmp_path):
    """X4 CI run 41399417477: a test globbed .github/workflows and named no file, so name matching skipped it."""
    g = _gate()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_globber.py").write_text('ROOT = ".github/workflows"\n', encoding="utf-8")
    (tests / "test_unrelated.py").write_text("def test_y():\n    pass\n", encoding="utf-8")
    g.REPO = tmp_path
    assert g.referencing_tests([".github/workflows/ci.yml"], test_dir=tests) == ["tests/test_globber.py"]
    assert g.referencing_tests(["tools/x.py"], test_dir=tests) == []          # only a workflow change adds the folder


def test_an_unreadable_base_is_not_read_as_nothing_changed():
    g = _gate()
    assert g.base_readable("HEAD")
    assert not g.base_readable("no-such-revision-at-all")
    assert not g.base_readable("")


def test_a_changed_test_file_selects_only_itself_by_reference(tmp_path):
    """A changed test's own name is not a reference to chase: every test that mentions test_x.py would otherwise run."""
    g = _gate()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text('# see tests/test_b.py\n', encoding="utf-8")
    (tests / "test_b.py").write_text("def test_b():\n    pass\n", encoding="utf-8")
    g.REPO = tmp_path
    assert g.referencing_tests(["tests/test_b.py"], test_dir=tests) == []


def test_mutation_and_slow_tests_stay_on_ci_even_when_selected_by_the_diff(tmp_path):
    gate = _gate()
    gate.REPO = tmp_path
    ordinary = "tests/test_example.py"
    for name in [ordinary, *gate.CI_ONLY]:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text('# references ".github/workflows"\n', encoding="utf-8")
    changed = [".github/workflows/ci.yml", *gate.CI_ONLY, ordinary]
    assert gate.tests_for(changed) == [ordinary]
    assert not gate.CI_ONLY.intersection(gate.SENTINELS)


class _Pool:
    """A fake clock and fake processes: real ones take over a second to start here, so real-time order was a flake. A step's command
    is [name, ticks]; it finishes after that many ticks of the clock, and None never does."""

    def __init__(self, g, tmp_path, monkeypatch):
        from types import SimpleNamespace
        self.now, self.running, self.peak, self.ended = 0, 0, 0, []
        pool = self

        class Proc:
            def __init__(self, cmd, **_kwargs):
                self.name, ticks = cmd
                self.until = None if ticks is None else pool.now + ticks
                pool.running += 1
                pool.peak = max(pool.peak, pool.running)
                self.done = False

            def _finish(self):
                if not self.done:
                    self.done = True
                    pool.running -= 1
                    pool.ended.append(self.name)

            def poll(self):
                if self.until is not None and pool.now >= self.until:
                    self._finish()
                    return 0
                return None

            def kill(self):
                self._finish()

            def wait(self):
                return -9

        monkeypatch.setattr(g, "REPO", tmp_path)
        monkeypatch.setattr(g.subprocess, "Popen", Proc)
        monkeypatch.setattr(g, "time", SimpleNamespace(time=lambda: pool.now, sleep=lambda _s: setattr(pool, "now", pool.now + 1)))
        self.gate = g.Gate()


def _pool(tmp_path, monkeypatch):
    return _Pool(_gate(), tmp_path, monkeypatch)


def test_the_pool_runs_every_step_and_never_more_than_its_workers(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    pool.gate.parallel([("s{}".format(i), ["s{}".format(i), 2], 60) for i in range(5)], workers=2)
    assert sorted(pool.ended) == ["s0", "s1", "s2", "s3", "s4"] and pool.peak == 2 and not pool.gate.failed


def test_no_worker_limit_runs_everything_at_once(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    pool.gate.parallel([("s{}".format(i), ["s{}".format(i), 2], 60) for i in range(3)])
    assert pool.peak == 3


def test_a_slow_step_does_not_hold_up_the_others(tmp_path, monkeypatch):
    """What fixed chunks got wrong: the short steps finish on the free worker while one long step runs."""
    pool = _pool(tmp_path, monkeypatch)
    pool.gate.parallel([("slow", ["slow", 50], 60)] + [("q{}".format(i), ["q{}".format(i), 1], 60) for i in range(3)], workers=2)
    assert pool.ended == ["q0", "q1", "q2", "slow"] and pool.now < 55


def test_a_step_times_out_from_when_it_starts_not_from_when_the_pool_did(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    pool.gate.parallel([("first", ["first", 10], 60), ("second", ["second", 2], 5)], workers=1)
    assert not pool.gate.failed and pool.ended == ["first", "second"]


def test_a_hung_step_fails_by_name_and_the_pool_goes_on(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    pool.gate.parallel([("hung", ["hung", None], 3), ("after", ["after", 1], 60)], workers=1)
    assert pool.gate.failed == ["hung"] and pool.ended == ["hung", "after"]


def test_the_install_path_scan_runs_on_every_push():
    """It scans every test file, and a new test file names no path that maps to it: 14 CI jobs went red on one fixture path."""
    assert "tests/test_no_real_install_path.py" in _gate().SENTINELS


def test_the_real_batch_that_turned_ci_red_is_now_selected():
    """Against the real tests/ tree: the three files CI 41254615914 failed in are picked for the files that changed."""
    g = _gate()
    picked = set(g.tests_for([".github/workflows/full-qualification.yml", ".github/workflows/ci.yml",
                              "scripts/build_release_zip.py"]))
    assert {"tests/test_dependency_locks.py", "tests/test_pr_ci_policy.py", "tests/test_verify_release.py"} <= picked, picked
    assert "tests/test_mutations.py" not in picked


def _collected(**env):
    node = "tests/test_mutations.py::test_guard_actually_bites"
    full = {k: v for k, v in os.environ.items() if not k.startswith("SKYGUARD_MUTATION")}
    r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", node], cwd=REPO,
                       env={**full, **env}, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return [l for l in r.stdout.splitlines() if l.startswith(node)]


def test_the_twin_filter_keeps_only_the_named_files():
    from_table = _collected(SKYGUARD_MUTATION_FILES="tools/automod-cli.sh")
    everything = _collected()
    assert 0 < len(from_table) < len(everything) / 10
    limited = _collected(SKYGUARD_MUTATION_FILES="tools/automod-cli.sh", SKYGUARD_MUTATION_LIMIT="5")
    assert 0 < len(limited) <= 5 and set(limited) < set(from_table)
    shards = [_collected(SKYGUARD_MUTATION_FILES="tools/automod-cli.sh", SKYGUARD_MUTATION_SHARD=s) for s in ("1/2", "2/2")]
    assert sorted(shards[0] + shards[1]) == sorted(from_table) and shards[0] and shards[1]
