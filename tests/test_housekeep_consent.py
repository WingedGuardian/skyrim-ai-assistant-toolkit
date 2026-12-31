"""Nothing happens before the user was told what housekeep is and said yes; and only what they said yes to."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_housekeep_rules import h, hd

consent = h.consent
REAL_CONSENT = True                     # tests/conftest.py: these tests are about the answer itself


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setattr(hd, "running_games", lambda names, **kwargs: [])       # not the games of this machine
    root = tmp_path / "game"
    (root / "out/task").mkdir(parents=True)
    cfg = dict(h.DEFAULTS, root=root, live_roots=[], agent_output=["out"], archive_named=False,
               builds={"roots": ["C:/projects"]}, approved_sha256=hd.code_sha256())
    did = []
    monkeypatch.setattr(h, "sweep_switched_off", lambda: False)
    monkeypatch.setattr(h, "_daily_module", lambda: hd)
    monkeypatch.setattr(hd, "due", lambda cfg, now=None: "")
    quiet = {"rows": {"recycled": 0, "failed": 0, "waiting: no Recycle Bin here": 0}, "waiting_bytes": 0, "failed": []}
    monkeypatch.setattr(h, "sweep_temp", lambda cfg, **kw: did.append("sweep") or quiet)
    monkeypatch.setattr(h, "sweep_retired", lambda roots: did.append("retired") or quiet)
    monkeypatch.setattr(hd, "run", lambda cfg: did.append("run") or "housekeep: ran")
    monkeypatch.setattr(hd, "clean_builds", lambda cfg: did.append("builds") or "")
    monkeypatch.setattr(hd, "look", lambda cfg: did.append("look") or "")
    monkeypatch.setattr(hd, "space_note", lambda cfg: did.append("measure") or "")
    monkeypatch.setattr(h, "dir_size", lambda path: did.append("look") or 0)
    return cfg, did, tmp_path / "note.txt"


def test_without_an_answer_it_does_not_even_look(install):
    cfg, did, note = install
    h.session(cfg, note)
    assert did == [] and not (cfg["root"] / ".claude/diag").exists()


def test_it_asks_at_every_session_start_until_there_is_an_answer(install):
    cfg, _, _ = install
    for _ in range(3):
        assert "NEEDS AN ANSWER" in hd.announcement(cfg)
    for answer in ("report", "off", "clean"):
        consent.record(cfg["root"], answer)
        assert "NEEDS AN ANSWER" not in hd.announcement(cfg)


def test_off_does_nothing_and_says_nothing(install):
    cfg, did, note = install
    consent.record(cfg["root"], "off")
    note.write_text("DISK: what an earlier run had to say")
    os.utime(note, (0, 0))
    h.session(cfg, note)
    assert did == [] and hd.announcement(cfg) == "" and note.read_text() == ""


def test_only_tell_me_measures_and_never_sweeps(install):
    cfg, did, note = install
    consent.record(cfg["root"], "report")
    h.session(cfg, note)
    assert {"run", "builds", "measure"} <= set(did) and not {"sweep", "retired"} & set(did)


def test_clean_does_all_of_it(install):
    cfg, did, note = install
    consent.record(cfg["root"], "clean")
    h.session(cfg, note)
    assert {"sweep", "retired", "run", "builds", "measure"} <= set(did)


@pytest.mark.parametrize("answer", ["", "off"])
def test_the_recycle_bin_is_not_even_looked_at_without_a_yes(install, monkeypatch, answer):
    cfg, _, note = install
    if answer:
        consent.record(cfg["root"], answer)
    monkeypatch.setattr(h.certainty, "recycle_bin_note", lambda cfg: pytest.fail("looked"))
    monkeypatch.setattr(h.certainty, "storage_sense_note", lambda: pytest.fail("looked"))
    h.add_bin_note(cfg, note)
    assert not note.exists()


@pytest.mark.parametrize("answer, goes", [("", False), ("off", False), ("report", False), ("clean", True)])
def test_a_tool_that_cleans_by_itself_needs_the_yes_and_a_person_who_asks_does_not(install, monkeypatch, capsys, answer, goes):
    cfg, _, _ = install
    if answer:
        consent.record(cfg["root"], answer)
    old = cfg["root"] / "out/task/old"
    old.mkdir()
    binned = []
    monkeypatch.setattr(h, "recycle_refusal", lambda cfg, path: "")
    monkeypatch.setattr(h, "recycle", lambda paths: binned.extend(paths) or dict.fromkeys(paths))
    code = h._run("recycle", ["--by-itself", str(old)], cfg)
    assert (binned == [str(old)]) == goes and code == (0 if goes else 1)
    assert goes or "FAILED\t{}\t{}".format(old, "the user has not agreed") in capsys.readouterr().out
    binned.clear()
    assert h._run("recycle", [str(old)], cfg) == 0 and binned


def test_an_answer_given_for_another_folder_or_person_is_none(install, tmp_path, monkeypatch):
    cfg, _, _ = install
    consent.record(cfg["root"], "clean")
    copy = tmp_path / "copied install"
    (copy / ".claude").mkdir(parents=True)
    (copy / consent.FILE).write_bytes((cfg["root"] / consent.FILE).read_bytes())
    assert consent.read(copy)["answer"] == "" and consent.read(cfg["root"])["answer"] == "clean"
    monkeypatch.setattr(consent.os.path, "expanduser", lambda path: str(tmp_path / "somebody else"))
    assert consent.read(cfg["root"])["answer"] == ""


def test_what_belongs_to_one_computer_is_not_committed():
    ignored = (Path(h.__file__).parents[1] / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".claude/housekeep-consent.json" in ignored and ".claude/archive/" in ignored


@pytest.mark.parametrize("approved", ["", "the version before"])
def test_nothing_is_swept_before_the_plan_of_this_version_was_approved(install, approved):
    cfg, did, note = install
    cfg["approved_sha256"] = approved
    consent.record(cfg["root"], "clean")
    h.session(cfg, note)
    assert "run" in did and not {"sweep", "retired"} & set(did)


@pytest.mark.parametrize("text", ["", "{", "[]", '"clean"', '{"answer": "clean", FOR}', '{"answer": "Clean", "kinds": ["temp"], FOR}',
                                  '{"answer": true, "kinds": [], FOR}', '{"answer": "clean", "kinds": "temp", FOR}',
                                  '{"answer": "clean", "kinds": ["temp"]}'])
def test_what_is_not_plainly_an_answer_is_none(install, text):
    cfg, did, note = install
    path = cfg["root"] / consent.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("FOR", '"for": ' + json.dumps(consent._here(cfg["root"]))))
    h.session(cfg, note)
    assert did == [] and consent.unanswered(cfg["root"])


def test_a_version_that_can_do_more_asks_again_and_until_then_does_what_was_agreed(install, monkeypatch):
    cfg, did, note = install
    consent.record(cfg["root"], "clean")
    monkeypatch.setitem(consent.KINDS, "shred", ("shredding",))
    assert consent.unanswered(cfg["root"]) and "learned to do more" in hd.announcement(cfg)
    assert not consent.may(cfg["root"], "shred") and consent.may(cfg["root"], "archive")
    h.session(cfg, note)
    assert "sweep" in did


@pytest.mark.parametrize("answer", ["off", "report"])
def test_a_no_is_not_asked_again_by_a_version_that_can_do_more(install, monkeypatch, answer):
    cfg, _, _ = install
    consent.record(cfg["root"], answer)
    monkeypatch.setitem(consent.KINDS, "shred", ("shredding",))
    assert not consent.unanswered(cfg["root"])


@pytest.mark.parametrize("answer, applied", [("report", 0), ("clean", 1)])
def test_the_daily_run_acts_only_on_a_yes_and_otherwise_says_what_it_found(tmp_path, monkeypatch, answer, applied):
    root, calls = tmp_path / "game", []
    root.mkdir()
    cfg = dict(h.DEFAULTS, root=root, approved_sha256=hd.code_sha256(), pause_while_running=[])
    consent.record(root, answer)
    monkeypatch.setattr(hd, "low_priority", lambda: None)   # it would slow down every test after this one
    action = {"class": "recreatable", "path": str(root / "x"), "bytes": 3 * 1024 ** 3}
    monkeypatch.setattr(hd.housekeep, "plan", lambda cfg: {"rows": {}, "actions": [action], "coverage": {}})
    monkeypatch.setattr(hd.housekeep, "print_coverage", lambda doc: None)
    monkeypatch.setattr(hd.housekeep, "print_rows", lambda *args: None)
    monkeypatch.setattr(hd.housekeep, "apply", lambda *args, **kw: calls.append(1) or {"gib": 3, "failed": 0, "deferred": 0})
    said = hd.run(cfg)
    assert len(calls) == applied and ("planned 1 action(s), 3.0 GiB" in said) == (not applied)


def test_every_plan_class_belongs_to_a_kind_the_user_is_asked_about():
    assert set(h.CLASSES) == {name for names in consent.KINDS.values() for name in names}


def plan_file(cfg, tmp_path):
    victim = cfg["root"] / "out/task/copy.bin"
    victim.write_bytes(b"x")
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"rows": {}, "actions": [{"class": "recreatable", "path": str(victim), "bytes": 1, "hash": ""}]}))
    return path


@pytest.mark.parametrize("answer", ["", "report", "off"])
def test_applying_a_plan_by_hand_needs_the_yes_as_well(install, tmp_path, capsys, monkeypatch, answer):
    cfg, _, _ = install
    if answer:
        consent.record(cfg["root"], answer)
    monkeypatch.setattr(h, "apply", lambda *a, **kw: pytest.fail("applied"))
    monkeypatch.setattr(h, "sweep_temp", lambda *a, **kw: pytest.fail("swept"))
    assert h._run("apply", [str(plan_file(cfg, tmp_path))], cfg) == 1
    assert h._run("sweep-temp", [], cfg) == 1
    assert "consent" in capsys.readouterr().err


def test_an_action_of_a_kind_not_agreed_to_is_refused_whatever_the_plan_says(install, tmp_path, monkeypatch, capsys):
    cfg, _, _ = install
    path = cfg["root"] / consent.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    consent.record(cfg["root"], "clean")
    path.write_text(json.dumps(dict(json.loads(path.read_text()), kinds=["temp", "logs"])))
    doc = json.loads(plan_file(cfg, tmp_path).read_text())
    done = h.apply(doc, cfg, recycler=lambda paths: pytest.fail("recycled"), summary=True)
    assert done["failed"] == 1 and "not agreed" in capsys.readouterr().out


def test_builds_are_only_deleted_with_the_yes(install, monkeypatch):
    cfg, _, _ = install
    cfg["approved_sha256"] = hd.code_sha256()
    monkeypatch.undo()
    for answer, mode in (("report", "report"), ("clean", "delete")):
        consent.record(cfg["root"], answer)
        assert hd.build_mode(cfg) == mode
    assert hd.build_mode(dict(cfg, builds={"mode": "report"})) == "report"  # the user's own setting wins
    consent.record(cfg["root"], "report")
    assert hd.build_mode(dict(cfg, builds={"mode": "delete"})) == "report"  # but never beyond the answer


def test_the_question_says_what_the_user_wants_to_know(install):
    cfg, _, _ = install
    text = consent.question(cfg)
    for part in ("Deleted for good", "Recycle Bin", "Never touched", "saves", "How sure it is", "recommended", "NAS", "hard drive",
                 "Only tell me", "Off", str(cfg["root"] / "out"), "projects"):
        assert part in text, part
    assert text.index("recommended") < text.index("Only tell me")
    for part in ("When it runs", "Packed, not lost", "switch single parts off", "old builds: 48, or 6 when"):
        assert part in text, part
    assert text.index("When it runs") < text.index("Deleted for good")
    deleted = text.split("- **Deleted for good:**")[1].split("\n")[0]
    assert "original" not in deleted and "The original goes only after" in " ".join(text.split())
    assert "The original goes to the Recycle Bin, and only after" in " ".join(
        consent.question(dict(cfg, after_archive="recycle")).split())
    assert "newest 3 " in consent.question(dict(cfg, builds={"roots": ["C:/p"], "keep_newest": 3}))
    many = consent.question(dict(cfg, agent_output=["out%d" % n for n in range(30)]))
    assert "and 25 more" in many and len(many.encode()) < 5000             # a host may cut a long session start
    assert "`D:/archive`" in consent.question(dict(cfg, archive_named=True, archive_root="D:/archive"))


@pytest.mark.parametrize("platform, says", [("win32", True), ("linux", False)])
def test_the_question_promises_the_hourly_start_only_where_there_is_one(install, monkeypatch, platform, says):
    cfg, _, _ = install
    monkeypatch.setattr(consent.sys, "platform", platform)
    assert ("once an hour" in consent.question(cfg)) == says


def test_the_command_writes_the_answer_down(tmp_path):
    root = tmp_path / "game"
    (root / ".claude").mkdir(parents=True)
    config = tmp_path / "cfg.json"
    config.write_text(json.dumps({"root": str(root)}))
    tool = Path(h.__file__)

    def run(*args):
        return subprocess.run([sys.executable, "-B", str(tool), "--config", str(config), "consent", *args], capture_output=True,
                              text=True, timeout=60, **h.NO_WINDOW)
    assert "no answer yet" in run().stdout
    assert run("yes").returncode == 2 and not (root / consent.FILE).exists()
    assert run("clean").returncode == 0
    assert consent.read(root)["answer"] == "clean" and "clean" in run().stdout


def test_answering_does_not_wait_for_a_running_cleanup(install, tmp_path, monkeypatch):
    """The backup rotation asks for the answer inside the session-start hook, which is stopped after some seconds."""
    from modding_harness import housekeep_budget
    monkeypatch.setattr(housekeep_budget, "run", lambda *args, **kw: pytest.fail("waited for the worker lock"))
    cfg, _, _ = install
    config = tmp_path / "cfg.json"
    config.write_text(json.dumps({"root": str(cfg["root"])}))
    for args in (["consent"], ["consent", "report"], ["consent", "off"]):
        assert h.main(["--config", str(config), *args], cli=True) == 0


def test_who_only_wants_to_be_told_is_not_asked_to_approve_code(install, tmp_path):
    cfg, _, _ = install
    cfg["approved_sha256"] = "older"
    for answer, asked in (("report", False), ("clean", True)):
        consent.record(cfg["root"], answer)
        assert bool(h._review_note(cfg, tmp_path / "REVIEW-NEEDED.md")) == asked


def test_a_game_under_proton_is_seen_as_running(tmp_path):
    for pid, words in (("12", ["Z:\\Games\\Skyrim\\SkyrimSE.exe", ""]), ("13", ["/usr/bin/bash", "-c", "SkyrimVR.exe.txt"])):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "cmdline").write_bytes("\0".join(words).encode())
    (tmp_path / "self").mkdir()
    assert hd._running_elsewhere(["SkyrimVR.exe", "SkyrimSE.exe"], tmp_path) == ["SkyrimSE.exe"]
