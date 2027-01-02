"""Daily planning, restart and apply controls on scratch files."""
from contextlib import contextmanager
import gzip
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_housekeep_rules import declare, h, hd, touch


@pytest.fixture
def daily(tmp_path, monkeypatch):
    cfg = dict(h.DEFAULTS, root=tmp_path, live_roots=["live"], min_bytes=1)
    cfg["approved_sha256"] = hd.code_sha256()
    clock = SimpleNamespace(now=1_000, tick=0)
    def sleep(seconds):
        clock.tick += seconds
    monkeypatch.setattr(hd, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.tick, sleep=sleep))
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    live = tmp_path / "live"
    live.mkdir()
    (live / "first.bin").write_bytes(b"one")
    (live / "second.bin").write_bytes(b"two")
    return cfg, clock


def plan_doc():
    return {"rows": {"plan: test": 1}, "actions": [{"bytes": 1}]}


def test_budget_deferral_keeps_prior_outputs_and_resumes_inventory(daily, monkeypatch):
    cfg, clock = daily
    for kind in ("PLAN", "REVIEW", "SIZES"):
        path = hd.f(cfg, kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("previous " + kind, encoding="utf-8")
    applied = []
    monkeypatch.setattr(h, "apply", lambda *a, **kw: applied.append(kw) or {"gib": 0, "failed": 0, "deferred": 0})
    index = []
    seen = []
    original = h._archive_module()._retirement_hash

    def hash_file(path, *args, **kwargs):
        seen.append(path.name)
        return original(path, *args, **kwargs)

    def slow_plan(c):
        index.append(h.live_index(c))
        h.blake(c["root"] / "live/first.bin")
        if len(index) == 1:
            clock.tick += c["daily_plan_minutes"] * 60
        h.blake(c["root"] / "live/second.bin")
        return plan_doc()

    monkeypatch.setattr(h._archive_module(), "_retirement_hash", hash_file)
    monkeypatch.setattr(h, "plan", slow_plan)
    assert "planning time limit reached" in hd.run(cfg)
    assert not applied and seen == ["first.bin"]
    assert h.daily_planning.get() is None
    for kind in ("PLAN", "REVIEW", "SIZES"):
        assert hd.f(cfg, kind).read_text(encoding="utf-8") == "previous " + kind
    assert json.loads(hd.f(cfg, "STAMP").read_text())["outcome"] == "paused"

    clock.now += cfg["daily_every_hours"] * 3600
    assert "today's run" in hd.run(cfg)
    assert seen == ["first.bin", "second.bin"]
    assert index[0] == index[1]
    assert len(applied) == 1 and applied[0]["deadline"] == clock.now + cfg["daily_minutes"] * 60
    assert "reused 2" in hd.f(cfg, "LOG").read_text(encoding="utf-8")


def test_resumed_plan_matches_fresh_actions_and_coverage(daily, monkeypatch):
    cfg, clock = daily
    cfg.update(agent_output=["out"], archive_enabled=False, obsolete_items={})
    now = h.time.time()
    scratch = cfg["root"] / "out" / "task" / "build"
    artifact = scratch / "previous.obj"
    touch(scratch / "CMakeCache.txt", now - 7 * 86400)
    touch(artifact, now - 7 * 86400)
    declare(cfg, artifact)
    only = {"build"}
    fresh = h.plan(cfg, now=now, only=only)
    assert [action["path"] for action in fresh["actions"]] == [str(artifact)]

    original_index = h.live_index
    interrupt = True

    def index(c):
        result = original_index(c)
        if interrupt:
            clock.tick += c["daily_plan_minutes"] * 60
        return result

    def plan_with_cache(control):
        token = h.daily_planning.set(control)
        try:
            with control:
                return h.plan(cfg, now=now, only=only)
        finally:
            h.daily_planning.reset(token)

    monkeypatch.setattr(h, "live_index", index)
    first = hd.PlanningControl(cfg, hd.code_sha256())
    with pytest.raises(hd.DailyDeferred, match="planning time limit reached"):
        plan_with_cache(first)
    assert first.saved > 0

    interrupt = False
    second = hd.PlanningControl(cfg, hd.code_sha256())
    resumed = plan_with_cache(second)
    assert second.reused > 0
    assert resumed == fresh


def test_live_index_sizes_match_across_directory_batches(daily):
    cfg, _ = daily
    cfg["min_bytes"] = 3
    live = cfg["root"] / "live"
    for number in range(256):
        (live / f"{number:03}.bin").touch()
    (live / "store.ini").write_bytes(b"state")
    tail = live / "tail.bin"
    tail.write_bytes(b"tail")
    nested = live / "nested" / "sample.bin"
    nested.parent.mkdir()
    nested.write_bytes(b"nested")
    expected = {3: [str(live / "first.bin"), str(live / "second.bin")], 4: [str(tail)], 6: [str(nested)]}

    def index():
        return {size: sorted(paths) for size, paths in h.live_index(cfg).items()}

    assert index() == expected
    for expected_reused in (0, 2):
        control = hd.PlanningControl(cfg, hd.code_sha256())
        token = h.daily_planning.set(control)
        try:
            with control:
                assert index() == expected
            assert control.reused == expected_reused
        finally:
            h.daily_planning.reset(token)


def test_resumed_live_index_skips_completed_listings(daily, monkeypatch):
    cfg, clock = daily
    live = cfg["root"] / "live"
    nested = live / "nested"
    nested.mkdir()
    (nested / "more.bin").write_bytes(b"more")
    scandir = os.scandir

    @contextmanager
    def reverse_reference_listing(path):
        with scandir(path) as entries:
            yield sorted(entries, key=lambda entry: entry.name, reverse=True) if path == live else entries

    monkeypatch.setattr(h.os, "scandir", reverse_reference_listing)
    expected = h.live_index(cfg)
    collect = h._live_listing
    calls = []
    first_run = True

    def listing(directory, files, control):
        calls.append(directory.name)
        if first_run and directory == nested:
            clock.tick += cfg["daily_plan_minutes"] * 60
        return collect(directory, files, control)

    monkeypatch.setattr(h, "_live_listing", listing)

    def daily_index():
        control = hd.PlanningControl(cfg, hd.code_sha256())
        token = h.daily_planning.set(control)
        try:
            with control:
                return h.live_index(cfg)
        finally:
            h.daily_planning.reset(token)

    with pytest.raises(hd.DailyDeferred, match="planning time limit reached"):
        daily_index()
    assert calls == ["live", "nested"]
    first_run = False
    calls.clear()
    assert daily_index() == expected == {
        3: [str(live / "first.bin"), str(live / "second.bin")], 4: [str(nested / "more.bin")],
    }
    assert calls == ["nested"]


def test_live_index_rechecks_directory_identity_before_reusing_listing(daily):
    cfg, _ = daily
    live = cfg["root"] / "live"

    def daily_index():
        control = hd.PlanningControl(cfg, hd.code_sha256())
        token = h.daily_planning.set(control)
        try:
            with control:
                return h.live_index(cfg)
        finally:
            h.daily_planning.reset(token)

    assert 4 not in daily_index()
    last = live.stat()
    child = live / "new.bin"
    child.write_bytes(b"more")
    os.utime(live, ns=(last.st_atime_ns, last.st_mtime_ns + 10_000_000_000))
    assert daily_index()[4] == [str(child)]


def test_incomplete_live_listing_is_not_cached(daily, monkeypatch):
    cfg, _ = daily
    collect = h._live_listing
    calls = []

    def listing(directory, files, control):
        calls.append(control is not None)
        if len(calls) == 1:
            raise OSError("temporary metadata error")
        return collect(directory, files, control)

    monkeypatch.setattr(h, "_live_listing", listing)
    control = hd.PlanningControl(cfg, hd.code_sha256())
    token = h.daily_planning.set(control)
    try:
        with control:
            assert h.live_index(cfg)
            assert control.cache.execute("SELECT count(*) FROM inventory WHERE kind='live-listing'").fetchone() == (0,)
            assert h.live_index(cfg)
            assert control.cache.execute("SELECT count(*) FROM inventory WHERE kind='live-listing'").fetchone() == (1,)
    finally:
        h.daily_planning.reset(token)
    assert calls == [True, False, True]


def test_apply_rejects_state_files_as_live_references(daily, monkeypatch):
    cfg, _ = daily
    candidate = cfg["root"] / "saved.ini"
    live = cfg["root"] / "live" / "state.INI"
    candidate.write_bytes(b"important history")
    live.write_bytes(candidate.read_bytes())
    action = {"class": "recreatable", "path": str(candidate), "live": str(live),
              "task": str(cfg["root"]), "bytes": candidate.stat().st_size, "hash": h.blake(candidate)}
    guard = SimpleNamespace(why_protected=lambda path: "")
    memo = SimpleNamespace(task_newest=lambda path: 0)
    assert h.check(action, cfg, guard, h.time.time(), memo) == "state files cannot serve as live references"


def test_live_index_excludes_symlinked_subdirectories(daily):
    cfg, _ = daily
    outside = cfg["root"] / "outside"
    outside.mkdir()
    (outside / "outside.bin").write_bytes(b"hidden")
    link = cfg["root"] / "live" / "alias"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"could not create a directory symlink: {exc}")
    assert set(h.live_index(cfg)) == {3}


def test_game_start_during_hashing_keeps_partial_proof_off_disk(daily, monkeypatch):
    cfg, clock = daily
    def games(names, **kwargs):
        return ["SkyrimVR.exe"] if clock.tick >= 11 else []

    def interrupted_hash(path, deadline, chunk, *, checkpoint):
        clock.tick = 11
        checkpoint()
        pytest.fail("hashing continued while the game was running")

    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(h._archive_module(), "_retirement_hash", interrupted_hash)
    monkeypatch.setattr(h, "plan", lambda c: h.blake(c["root"] / "live/first.bin"))
    assert "SkyrimVR.exe" in hd.run(cfg)
    assert not hd.f(cfg, "PLAN").exists()
    assert "inventory units saved 0" in hd.f(cfg, "LOG").read_text(encoding="utf-8")


@pytest.mark.parametrize("probe_fails", [False, True])
def test_game_or_probe_failure_between_plan_and_apply(daily, monkeypatch, probe_fails):
    cfg, clock = daily

    write = hd.atomic_text

    def publish(path, text):
        write(path, text)
        if path == hd.f(cfg, "PLAN"):
            clock.tick += 1  # within the probe interval, but the game starts after the new plan

    def games(names, **kwargs):
        if not clock.tick:
            return []
        if probe_fails:
            raise hd.GameProbeUnavailable("game status could not be checked")
        return ["SkyrimVR.exe"]

    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(hd, "atomic_text", publish)
    monkeypatch.setattr(h, "plan", lambda _cfg: plan_doc())
    monkeypatch.setattr(h, "apply", lambda *a, **kw: pytest.fail("apply started"))
    assert "apply deferred" in hd.run(cfg)
    assert json.loads(hd.f(cfg, "PLAN").read_text()) == plan_doc()


@pytest.mark.parametrize("unanswered, finished", [(2, True), (3, False)])
def test_planning_goes_on_until_the_third_game_probe_in_a_row_is_unanswered(daily, monkeypatch, unanswered, finished):
    cfg, clock = daily
    failing = set()

    def games(names, **kwargs):
        if clock.tick in failing:
            raise hd.GameProbeUnavailable("game status could not be checked")
        return []

    def plan(_cfg):
        for _round in range(2):                         # an answer in between starts the count again
            for _probe in range(unanswered):
                clock.tick += 11
                failing.add(clock.tick)
                h.planning_checkpoint()
            clock.tick += 11
            h.planning_checkpoint()
        return dict(plan_doc(), actions=[])

    monkeypatch.setattr(hd, "running_games", games)
    monkeypatch.setattr(h, "plan", plan)
    summary = hd.run(cfg)
    assert hd.f(cfg, "PLAN").exists() is finished, summary
    assert ("game status could not be checked" in summary) is not finished


def test_game_starts_while_rendering_plan_and_previous_plan_is_retained(daily, monkeypatch):
    cfg, clock = daily
    path = hd.f(cfg, "PLAN")
    path.parent.mkdir(parents=True)
    path.write_text("previous plan", encoding="utf-8")

    def render(*args):
        clock.tick += 1

    monkeypatch.setattr(h, "plan", lambda _cfg: plan_doc())
    monkeypatch.setattr(h, "print_rows", render)
    monkeypatch.setattr(h, "apply", lambda *a, **kw: pytest.fail("apply started"))
    monkeypatch.setattr(hd, "running_games", lambda *a, **kw: ["SkyrimVR.exe"] if clock.tick else [])
    assert "previous plan retained" in hd.run(cfg)
    assert path.read_text(encoding="utf-8") == "previous plan"


def test_finished_timestamp_controls_spacing_and_dry_run_does_not_write_stamp(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", lambda c: dict(plan_doc(), actions=[]))
    hd.run(cfg, now=clock.now - 500)
    stamp = hd.f(cfg, "STAMP")
    before = stamp.read_bytes()
    record = json.loads(before)
    assert record["finished"] == clock.now and record["started"] == clock.now - 500
    assert "ran" in hd.due(cfg, clock.now + cfg["daily_every_hours"] * 3600 - 1)
    hd.run(cfg, dry=True)
    assert stamp.read_bytes() == before


def test_changed_file_or_config_does_not_reuse_obsolete_units(daily):
    cfg, _ = daily
    path = cfg["root"] / "live/first.bin"
    sha = hd.code_sha256()
    with hd.PlanningControl(cfg, sha) as progress:
        assert progress.hash_file(path, lambda: "old") == "old"
    path.write_bytes(b"new contents")
    with hd.PlanningControl(cfg, sha) as progress:
        assert progress.hash_file(path, lambda: "new") == "new"
        assert progress.reused == 0
    cfg["min_bytes"] += 1
    with hd.PlanningControl(cfg, sha) as progress:
        assert progress.hash_file(path, lambda: "fresh scope") == "fresh scope"
        assert progress.reused == 0


def test_pause_checks_again_before_recycling(daily, monkeypatch):
    cfg, _ = daily
    checked = []
    window = []
    monkeypatch.setattr(h, "Guard", lambda c: None)
    monkeypatch.setattr(h, "check", lambda *a: checked.append(1) or "")
    path = cfg["root"] / "fixture"
    doc = {"actions": [{"class": "build", "path": str(path), "bytes": 1}]}

    def pause(*, force=False):
        window.append(force)
        return "game started" if force else ""

    result = h.apply(doc, cfg, summary=True, pause=pause, recycler=lambda *_: pytest.fail("recycle started"))
    assert checked and any(window)
    assert result == {"gib": 0, "failed": 0, "deferred": 1, "paused": "game started"}


@pytest.mark.parametrize("cached_pause", [False, True])
def test_archive_payload_left_when_game_starts_gets_a_receipt(daily, monkeypatch, capsys, cached_pause):
    cfg, _ = daily
    cfg["after_archive"] = "recycle"              # deleting goes folder by folder and leaves nothing half done
    path = cfg["root"] / "archived-task"
    target = str(path / "payload")
    action = {"class": "archive", "path": str(path), "nas": str(cfg["root"] / "archive"), "bytes": 1}
    monkeypatch.setattr(h, "Guard", lambda c: SimpleNamespace(tracked=set(), links=set()))
    monkeypatch.setattr(h, "check", lambda *a: "")
    monkeypatch.setattr(h, "archive_keeps", lambda *_: [])
    archive = h._archive_module()
    started = []

    def archive_folder(*_args):
        started.append(True)
        return {"victims": [target], "zip": "verified.zip"}

    monkeypatch.setattr(archive, "archive_folder", archive_folder)
    monkeypatch.setattr(archive, "verify_source", lambda *a: None)
    left = []
    monkeypatch.setattr(archive, "note_leftovers", lambda p, rows: left.append((p, rows)))
    result = h.apply({"actions": [action]}, cfg, summary=True,
                     pause=lambda *, force=False: "game started" if (force or cached_pause) and started else "",
                     recycler=lambda *_: pytest.fail("archive payload recycle started"))
    assert result == {"gib": 0, "failed": 1, "deferred": 0, "paused": "game started"}
    assert left == [(path, {target: "game started"})]
    assert "still need review" in capsys.readouterr().out


@pytest.mark.parametrize("change_replacement", [False, True])
def test_paused_gzip_reuses_only_a_verified_replacement(daily, monkeypatch, change_replacement):
    cfg, _ = daily
    source = cfg["root"] / "launch.log"
    source.write_bytes(b"original log")
    zipped = source.with_suffix(".log.gz")
    action = {"class": "gzip", "path": str(source), "bytes": source.stat().st_size, "hash": h.blake(source)}
    doc = {"actions": [action]}
    monkeypatch.setattr(h, "Guard", lambda c: SimpleNamespace(why_protected=lambda path: ""))
    first = h.apply(doc, cfg, summary=True, pause=lambda **kw: "game started" if zipped.exists() else "",
                    recycler=lambda *_: pytest.fail("original was recycled during pause"))
    assert first["deferred"] == 1
    assert source.exists() and gzip.decompress(zipped.read_bytes()) == source.read_bytes()
    if change_replacement:
        zipped.write_bytes(gzip.compress(b"other log"))
    prior = zipped.read_bytes()
    recycled = []
    retry = h.apply(doc, cfg, summary=True, recycler=lambda paths: recycled.extend(paths) or {str(source): ""})
    assert zipped.read_bytes() == prior
    assert retry["failed"] == int(change_replacement)
    assert recycled == ([] if change_replacement else [str(source)])


def test_game_started_between_recheck_and_link_defers_the_write(daily, monkeypatch):
    cfg, _ = daily
    checked = []
    monkeypatch.setattr(h, "Guard", lambda c: None)
    monkeypatch.setattr(h, "check", lambda *a: checked.append(True) or "")
    monkeypatch.setattr(h, "link", lambda *a: pytest.fail("link started while game was running"))
    item = {"class": "link", "path": "fixture", "canonical": "original", "bytes": 1}
    result = h.apply({"actions": [item]}, cfg, summary=True,
                     pause=lambda *, force=False: "game started" if force and checked else "")
    assert checked and result == {"gib": 0, "failed": 0, "deferred": 1, "paused": "game started"}


def _plan_taking(clock, minutes):
    """A plan whose work takes `minutes` of the planning budget, checked at its end like real work is."""
    def plan(c):
        clock.tick += minutes * 60
        h.planning_checkpoint()
        return dict(plan_doc(), actions=[])
    return plan


def test_a_plan_cut_off_by_the_time_limit_gets_double_the_time_next_run(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 15))
    assert "planning time limit reached" in hd.run(cfg)
    stamp = json.loads(hd.f(cfg, "STAMP").read_text())
    assert stamp["plan_minutes"] == 10 and stamp["next_plan_minutes"] == 20
    clock.now += 3600
    assert "today's run planned" in hd.run(cfg)


def test_a_plan_that_got_done_is_kept_although_its_time_was_up_by_then(daily, monkeypatch):
    """Everything was read, 80 minutes were over, and all of it was thrown away (2026-12-31)."""
    cfg, clock = daily

    def plan(cfg):
        clock.tick += 15 * 60
        return {"rows": {}, "actions": [], "coverage": {}}
    monkeypatch.setattr(h, "plan", plan)
    monkeypatch.setattr(h, "print_coverage", lambda doc: None)
    assert "today's run planned" in hd.run(cfg)
    assert json.loads(hd.f(cfg, "PLAN").read_text())["actions"] == []


@pytest.mark.parametrize("why", ["game", "off"])
def test_a_plan_that_got_done_late_still_gives_way(daily, monkeypatch, why):
    cfg, clock = daily

    def plan(cfg):
        clock.tick += 15 * 60
        if why == "game":
            monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: ["SkyrimVR.exe"])
        else:
            monkeypatch.setattr(h.consent, "may_look", lambda root: False)
        return {"rows": {}, "actions": [], "coverage": {}}
    monkeypatch.setattr(h, "plan", plan)
    monkeypatch.setattr(h, "print_coverage", lambda doc: None)
    assert "deferred" in hd.run(cfg) and not hd.f(cfg, "PLAN").exists()


def test_the_planning_budget_doubles_only_up_to_its_cap(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1000))
    budgets = []
    for _ in range(5):
        hd.run(cfg)
        budgets.append(json.loads(hd.f(cfg, "STAMP").read_text())["plan_minutes"])
        clock.now += 3600
    assert budgets == [10, 20, 40, 80, 80]
    assert cfg["daily_plan_max_minutes"] == 80
    assert json.loads(hd.f(cfg, "STAMP").read_text())["next_plan_minutes"] == 80


def test_a_lowered_cap_wins_over_a_larger_saved_budget(daily, monkeypatch):
    cfg, clock = daily
    stamp = hd.f(cfg, "STAMP")
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(json.dumps({"finished": 0, "outcome": "paused", "next_plan_minutes": 80}), encoding="utf-8")
    cfg["daily_plan_max_minutes"] = 40
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1000))
    hd.run(cfg)
    assert json.loads(stamp.read_text())["plan_minutes"] == 40


def test_a_completed_plan_sets_the_next_budget_from_the_time_it_needed(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 8))
    hd.run(cfg)
    assert json.loads(hd.f(cfg, "STAMP").read_text())["next_plan_minutes"] == 12  # 8 min needed, with room
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1))
    clock.now += cfg["daily_every_hours"] * 3600
    hd.run(cfg)
    assert json.loads(hd.f(cfg, "STAMP").read_text())["next_plan_minutes"] == cfg["daily_plan_minutes"]


def test_a_deferred_run_is_due_at_the_next_hourly_start_and_a_completed_one_after_a_day(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 15))
    hd.run(cfg)
    assert "ran" in hd.due(cfg, clock.now + 14 * 60)        # not at once: a session may start any minute
    assert hd.due(cfg, clock.now + 44 * 60) == ""           # cut off at :13, and the hourly start is at :57 (2026-12-30)
    clock.now += 3600
    hd.run(cfg)
    assert "ran" in hd.due(cfg, clock.now + 3600)


def test_a_deferred_plan_keeps_earlier_alerts_visible_and_says_it_is_incomplete(daily, monkeypatch):
    cfg, clock = daily
    alerts = hd.f(cfg, "ALERTS")
    alerts.parent.mkdir(parents=True, exist_ok=True)
    alerts.write_text("pinned (.housekeep-keep) 9.0 GiB: big\n", encoding="utf-8")
    os.utime(alerts, (0, 0))
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1000))
    hd.run(cfg)
    hd.run(cfg)
    lines = alerts.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "pinned (.housekeep-keep) 9.0 GiB: big"
    assert len(lines) == 2 and lines[1].startswith("housekeep plan incomplete")
    assert alerts.stat().st_mtime > 0
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1))
    hd.run(cfg)
    assert "plan incomplete" not in alerts.read_text(encoding="utf-8")


def test_a_plan_that_cannot_finish_at_the_cap_says_so(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1000))
    for _ in range(4):
        hd.run(cfg)
    note = hd.f(cfg, "ALERTS").read_text(encoding="utf-8")
    assert "cannot finish within daily_plan_max_minutes (80)" in note
    assert "--dry-run" not in note


def test_a_plan_finished_over_several_runs_learns_the_time_of_the_whole_chain(daily, monkeypatch):
    # Review finding: a resumed run reuses saved work and needs little time, but the next day starts from nothing.
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 15))
    hd.run(cfg)                                    # cut off: 15 min of work against 10
    clock.now += 3600
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 5))
    hd.run(cfg)                                    # resumed: 5 more minutes finish it
    stamp = json.loads(hd.f(cfg, "STAMP").read_text())
    assert stamp["outcome"] == "completed"
    assert stamp["next_plan_minutes"] == 30        # 20 min over the chain, with room
    assert "incomplete_plan_seconds" not in stamp


def test_a_cut_off_at_the_cap_that_still_saved_work_is_not_called_hopeless(daily, monkeypatch):
    cfg, clock = daily
    cfg["daily_plan_max_minutes"] = cfg["daily_plan_minutes"]

    def plan(c):
        h.blake(c["root"] / "live/first.bin")      # one finished unit is saved for the next run
        clock.tick += 1000 * 60
        h.planning_checkpoint()

    monkeypatch.setattr(h, "plan", plan)
    hd.run(cfg)
    note = hd.f(cfg, "ALERTS").read_text(encoding="utf-8")
    assert "plan incomplete" in note and "cannot finish" not in note


def test_the_hopeless_note_gives_no_dry_run_advice(daily, monkeypatch):
    cfg, clock = daily
    cfg["daily_plan_max_minutes"] = cfg["daily_plan_minutes"]
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1000))
    hd.run(cfg)
    note = hd.f(cfg, "ALERTS").read_text(encoding="utf-8")
    assert "cannot finish" in note and "--dry-run" not in note


def test_a_dry_run_cut_off_schedules_nothing_and_does_not_say_it_does(daily, monkeypatch):
    cfg, clock = daily
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1000))
    summary = hd.run(cfg, dry=True)
    assert "next attempt" not in summary and "dry run" in summary
    assert not hd.f(cfg, "STAMP").exists()


def test_a_game_probe_cut_short_by_the_budget_counts_as_a_cut_off(daily, monkeypatch):
    cfg, clock = daily

    def probe(names, **kwargs):
        clock.tick += 1000 * 60                    # tasklist overran the last seconds of the budget
        raise hd.GameProbeUnavailable("game status could not be checked")

    monkeypatch.setattr(hd, "running_games", probe)
    monkeypatch.setattr(h, "plan", _plan_taking(clock, 1))
    assert "planning time limit reached" in hd.run(cfg)
    assert json.loads(hd.f(cfg, "STAMP").read_text())["next_plan_minutes"] == 20


# --------------------------------------------------------------------------- what is known of each work folder

@pytest.fixture
def folders(tmp_path, monkeypatch):
    """Four finished work folders, a place to archive them, and a count of how often each one is walked while planning."""
    monkeypatch.setattr(h, "FOLDER_FACTS", True)            # so that every system tests it
    nas = tmp_path / "nas"
    nas.mkdir()
    (nas / ".housekeep-archive").write_text("")
    cfg = dict(h.DEFAULTS, root=tmp_path / "game", live_roots=[], agent_output=["out"], archive_root=str(nas), archive_named=True,
               approved_sha256="", limit_gib=0)
    old = time.time() - 40 * 86400
    for name in ("a", "b", "c", "d"):
        path = tmp_path / "game/out" / name / "deep/data.txt"
        path.parent.mkdir(parents=True)
        path.write_text("a line\n" * 2000)
        os.utime(path, (old, old))
        for folder in (path.parent, path.parent.parent):
            os.utime(folder, (old, old))
    monkeypatch.setattr(hd, "low_priority", lambda: None)
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    monkeypatch.setattr(h, "rb_job_cwds", lambda: [])
    monkeypatch.setattr(h, "reads_recorded", lambda folder: True)
    monkeypatch.setattr(h.housekeep_reads, "system_texts", lambda root: [])     # only Windows can be asked; elsewhere all stays
    walked, real = [], h._scan_task
    monkeypatch.setattr(h, "_scan_task", lambda folder: walked.append(folder.name) or real(folder))
    return cfg, walked


def stop_after(monkeypatch, walked, count):
    real = hd.PlanningControl.check

    def check(self, **kwargs):
        if len(walked) >= count:
            raise hd.DailyDeferred("game or VR runtime running: SkyrimVR.exe")
        return real(self, **kwargs)
    monkeypatch.setattr(hd.PlanningControl, "check", check)
    return lambda: monkeypatch.setattr(hd.PlanningControl, "check", real)


def planned(cfg):
    return {Path(a["path"]).name: a for a in json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8"))["actions"]}


def test_a_plan_a_game_stopped_does_not_walk_the_same_folders_again(folders, monkeypatch):
    cfg, walked = folders
    let_go = stop_after(monkeypatch, walked, 3)
    assert "deferred" in hd.run(cfg)
    first = list(walked)
    let_go()
    assert "PLANNED" in hd.run(cfg)
    assert sorted(walked) == ["a", "b", "c", "d"] or sorted(walked) == sorted([*"abcd", first[-1]]), "at most the one it was at"
    assert sorted(planned(cfg)) == ["a", "b", "c", "d"]


def test_each_folder_is_walked_once_for_both_questions_about_it(folders):
    cfg, walked = folders
    hd.run(cfg)
    assert sorted(walked) == ["a", "b", "c", "d"]


def test_a_folder_that_stays_is_not_walked_a_second_time_and_its_size_counts(folders, monkeypatch):
    cfg, walked = folders
    new = cfg["root"] / "out/d/deep/data.txt"
    os.utime(new, (new.stat().st_atime, time.time() - 5 * 86400))              # idle, and not long enough
    exact, real = [], h.archive_facts
    monkeypatch.setattr(h, "archive_facts", lambda folder, *more: exact.append(folder.name) or real(folder, *more))
    hd.run(cfg)
    assert sorted(exact) == ["a", "b", "c"] == sorted(planned(cfg)) and sorted(walked) == ["a", "b", "c", "d"]
    total = json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8"))["agent_total"]
    assert total == sum(p.stat().st_size for p in (cfg["root"] / "out").rglob("*") if p.is_file())


@pytest.mark.parametrize("staging", [False, True])
def test_a_folder_in_use_counts_with_its_known_size_and_is_not_listed_again(folders, monkeypatch, staging):
    """2026-12-28: planning listed 800,000 files of folders in use a second time, only to add up their sizes, and never
    finished: five runs of 80 minutes ended in the same place."""
    cfg, _ = folders
    (cfg["root"] / "out/a/deep/notes.txt").write_text("somebody works here")
    if staging:                                             # its folders are counted in a row of their own
        cfg["staging_roots"] = ["out/a/deep"]
    listed, real = [], h.walk_files
    monkeypatch.setattr(h, "walk_files", lambda target, **kw: listed.append(Path(target).name) or real(target, **kw))
    hd.run(cfg)
    rows = json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8"))["rows"]
    size = sum(p.stat().st_size for p in (cfg["root"] / "out/a").rglob("*") if p.is_file())
    assert ("a" in listed) is staging
    assert rows.get("kept: task folder active (written within active_hours)", 0) == (0 if staging else size), rows


def test_what_is_planned_carries_the_exact_state_of_the_folder_as_apply_reads_it(folders):
    cfg, _ = folders
    hd.run(cfg)
    for name, action in planned(cfg).items():
        path = Path(action["path"])
        assert action["fingerprint"] == h.fingerprint(path) and action["bytes"] == action["fingerprint"][1]
        assert h.check(action, dict(cfg, read_veto_hours=0), h.Guard(cfg), time.time()) == ""


@pytest.mark.parametrize("change", ["write", "read"])
def test_a_folder_used_since_its_facts_were_saved_is_not_planned(folders, monkeypatch, change):
    cfg, walked = folders
    let_go = stop_after(monkeypatch, walked, 4)
    hd.run(cfg)
    let_go()
    path = cfg["root"] / "out/a/deep/data.txt"               # the folder itself does not show it
    info = path.stat()
    os.utime(path, (time.time(), info.st_mtime) if change == "read" else (info.st_atime, time.time()))
    hd.run(cfg)
    assert sorted(planned(cfg)) == ["b", "c", "d"]


def test_the_copy_that_is_kept_is_not_taken_from_a_folder_in_use_by_now(folders, monkeypatch):
    """Both names of a linked file become read-only: the next write of whoever works there would fail."""
    cfg, walked = folders
    cfg.update(archive_enabled=False, min_bytes=1000)
    let_go = stop_after(monkeypatch, walked, 4)
    hd.run(cfg)
    let_go()
    (cfg["root"] / "out/a/deep/notes.txt").write_text("somebody works here again")
    hd.run(cfg)
    links = [a for a in json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8"))["actions"] if a["class"] == "link"]
    assert [Path(a["canonical"]).parts[-3] for a in links] == ["a", "a", "a"], "the saved facts still call it idle"
    before = {name: (cfg["root"] / "out" / name / "deep/data.txt").stat().st_nlink for name in "abcd"}
    reasons = {h.check(a, dict(cfg, active_hours=48), h.Guard(cfg), time.time()) for a in links}
    assert len(reasons) == 1 and "kept copy" in reasons.pop()
    h.apply({"actions": links}, dict(cfg, approved_sha256=h.cleanup_code_sha256()), recycler=lambda paths: {p: None for p in paths}, summary=True)
    data = cfg["root"] / "out/a/deep/data.txt"
    assert before == {name: 1 for name in "abcd"} and data.stat().st_nlink == 1 and os.access(data, os.W_OK)


def test_an_entry_that_lags_behind_does_not_put_a_folder_off(folders, monkeypatch):
    cfg, _ = folders
    real = h._scan_task
    monkeypatch.setattr(h, "_scan_task", lambda folder: dict(real(folder), wrote=time.time() - 60 * 86400))     # an entry that lags behind
    hd.run(cfg)
    assert sorted(planned(cfg)) == ["a", "b", "c", "d"], "judged by the exact reading, 40 days, and not put off for the difference"


def test_a_size_that_turns_out_smaller_no_longer_counts_against_the_budget(folders, monkeypatch):
    cfg, walked = folders
    big = 3 * 1024 ** 3
    for name in "abcd":
        path = cfg["root"] / "out" / name / "deep/data.txt"
        os.utime(path, (path.stat().st_atime, time.time() - 9 * 86400))         # idle for the budget, too young without it
    real = h._scan_task
    monkeypatch.setattr(h, "_scan_task", lambda folder: dict(real(folder), bytes=big))
    cfg["budget_gib"] = 1
    hd.run(cfg)
    assert sorted(planned(cfg)) == ["a", "b", "c"], "by the time it gets to the last one, the rest is within the budget"


def test_what_is_planned_already_does_not_count_when_a_later_folder_turns_out_larger(folders, monkeypatch):
    cfg, _ = folders
    monkeypatch.setattr(h.shutil, "disk_usage", lambda path: h.shutil._ntuple_diskusage(10 ** 13, 0, 10 ** 13))      # not this PC's drive
    ages, sizes = {"a": 30, "b": 20, "c": 9, "d": 8}, {"a": 50, "b": 3, "c": 30, "d": 16}         # GiB; 99 with the old size of b
    real, exact = h._scan_task, h.archive_facts
    now = time.time()
    for name, days in ages.items():
        path = cfg["root"] / "out" / name / "deep/data.txt"
        os.utime(path, (path.stat().st_atime, now - days * 86400))
    gib = 1024 ** 3
    monkeypatch.setattr(h, "_scan_task", lambda folder: dict(real(folder), bytes=(1 if folder.name == "b" else sizes[folder.name]) * gib))

    def exact_sizes(folder, *_windows):
        fingerprint, wrote, read = exact(folder)
        return [fingerprint[0], sizes[folder.name] * gib, fingerprint[2]], wrote, now if folder.name == "b" else read       # b is in use
    monkeypatch.setattr(h, "archive_facts", exact_sizes)
    monkeypatch.setattr(h, "archive_leaves", lambda folder, guard: sizes[folder.name] * gib)
    cfg["budget_gib"] = 98
    hd.run(cfg)
    assert sorted(planned(cfg)) == ["a"], "by its age; what stays is 49 of 98 GiB, so c and d may stay their full time"


def test_a_folder_that_cannot_be_read_again_is_counted_once(folders, monkeypatch):
    cfg, _ = folders
    real = h.archive_facts
    monkeypatch.setattr(h, "archive_facts", lambda folder, *more: (_ for _ in ()).throw(OSError("closed")) if folder.name == "b" else real(folder, *more))
    hd.run(cfg)
    text = hd.f(cfg, "PLAN").read_text(encoding="utf-8")
    found = json.loads(text)["coverage"]["archive_inventory"]
    assert (found["candidates_requested"], found["candidates_inspected"], found["candidates_held"]) == (4, 3, 1)


def test_facts_older_than_three_days_are_collected_again(folders, monkeypatch):
    cfg, walked = folders
    let_go = stop_after(monkeypatch, walked, 4)
    hd.run(cfg)
    let_go()
    walked.clear()
    now = time.time()
    monkeypatch.setattr(h.time, "time", lambda: now + 73 * 3600)
    hd.run(cfg)
    assert sorted(walked) == ["a", "b", "c", "d"]


def test_right_before_deleting_every_folder_is_read_anew(folders):
    cfg, walked = folders
    hd.run(cfg)
    walked.clear()
    path = cfg["root"] / "out/a/deep/data.txt"
    path.write_text("changed after the plan")
    done = h.apply(json.loads(hd.f(cfg, "PLAN").read_text(encoding="utf-8")), dict(cfg, approved_sha256=h.cleanup_code_sha256(), read_veto_hours=0),
                   recycler=lambda paths: {p: None for p in paths}, summary=True)
    assert path.exists() and done["failed"] == 1 and not walked


@pytest.mark.parametrize("words", [["--help"], ["-h"], ["--dryrun"], ["plan"], ["--dry-run", "x"]])
def test_a_word_it_does_not_know_never_starts_a_run(monkeypatch, capsys, words):
    """Somebody asked for --help and got a real run."""
    monkeypatch.setattr(hd, "run", lambda *args, **kwargs: pytest.fail("it ran"))
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])
    asked = words[0] in ("--help", "-h")
    assert hd.main(words, cli=True) == (0 if asked else 2)
    said = capsys.readouterr()
    assert "--dry-run" in (said.out if asked else said.err)
