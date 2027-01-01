"""Housekeep does nothing on somebody's computer before that person has been told what it is and has said yes.

Until there is an answer it neither cleans, moves nor measures: it only asks, at every session start (user ruling
2026-12-27). The answer names the KINDS of work it covers. A later version that can do more asks again, and until then does
only what was agreed to. The answer lives in its own file, .claude/housekeep-consent.json, which no update replaces.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

FILE = Path(".claude") / "housekeep-consent.json"
NAMED = 6                           # folders spelled out in the question; the rest are counted
ANSWERS = ("clean", "report", "off")
#: Everything housekeep can do to a file by itself: {kind: the plan classes it covers}. A new kind is a new question.
KINDS = {"temp": (), "copies": ("derived", "recreatable", "link", "snapshot", "superseded", "build", "scratch"),
         "logs": ("gzip", "launch"), "archive": ("archive", "expire"), "builds": (),
         "unattended": (),              # the hourly start without a session (housekeep_task.py)
         "space": ()}                   # a goal for free space: old builds go sooner below it, the newest when nothing else makes room; and libraries


def _here(root) -> list:
    """Whose answer it is, and for which install: a copied or committed one is nobody's yes."""
    return [os.path.normcase(os.path.realpath(path)) for path in (root, os.path.expanduser("~"))]


def read(root) -> dict:
    """{"answer": "clean" | "report" | "off" | "", "kinds": [...]}. Anything that is not plainly an answer is none."""
    none = {"answer": "", "kinds": []}
    try:
        value = json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
        answer, kinds, given_for = value["answer"], value["kinds"], value["for"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return none
    if answer not in ANSWERS or not isinstance(kinds, list) or given_for != _here(root):
        return none
    return {"answer": answer, "kinds": [kind for kind in kinds if kind in KINDS]}


def record(root, answer) -> dict:
    """Write down what the user said, for everything this version can do."""
    if answer not in ANSWERS:
        raise ValueError("the answer is one of: {}".format(", ".join(ANSWERS)))
    value = {"answer": answer, "kinds": sorted(KINDS), "for": _here(root), "at": datetime.datetime.now().isoformat(timespec="minutes")}
    path = Path(root) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(".{}-{}.tmp".format(path.name, uuid.uuid4().hex))
    try:
        part.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)
    return value


def may(root, kind) -> bool:
    """May housekeep do this KIND of work here by itself?"""
    told = read(root)
    return told["answer"] == "clean" and kind in told["kinds"]


def may_look(root) -> bool:
    """May it measure and report?"""
    return read(root)["answer"] in ("clean", "report")


def classes(root) -> set:
    """The plan classes the user agreed to."""
    return {name for kind, names in KINDS.items() if may(root, kind) for name in names}


def unanswered(root) -> bool:
    """Is there something to ask: no answer yet, or a yes from before this version learned something new?"""
    told = read(root)
    return not told["answer"] or told["answer"] == "clean" and bool(set(KINDS) - set(told["kinds"]))


def build_mode(cfg) -> str:
    """What may happen to old builds: the user's own `builds.mode`, else what they agreed to; never more than that."""
    builds = cfg["builds"] if isinstance(cfg["builds"], dict) else {}
    wanted = builds.get("mode", "delete")
    return "report" if wanted == "delete" and not may(cfg["root"], "builds") else wanted


def _folders(cfg) -> list:
    root, seen = Path(cfg["root"]), []
    builds = cfg.get("builds") if isinstance(cfg.get("builds"), dict) else {}
    for value in [*cfg.get("agent_output", ()), *cfg.get("nested_task_roots", ()), *cfg.get("launch_logs", ()),
                  *cfg.get("legacy_snapshots", ()), *cfg.get("scratch", ()), *cfg.get("staging_roots", ()),
                  *cfg.get("archive_roots", ()), *builds.get("roots", ())]:
        path = Path(value) if Path(value).is_absolute() else root / value
        if str(path) not in seen:
            seen.append(str(path))
    return seen


def question(cfg) -> str:
    """What a session is given at its start until the user has answered: the question, and how to write the answer down."""
    folders = _folders(cfg)
    builds = cfg["builds"] if isinstance(cfg["builds"], dict) else {}
    named = ", ".join("`{}`".format(f) for f in folders[:NAMED]) + (
        " and {} more".format(len(folders) - NAMED) if len(folders) > NAMED else "")
    again = read(cfg["root"])["answer"] == "clean"
    place = cfg.get("archive_root") if cfg.get("archive_named") else ""
    newest, idle = builds.get("keep_newest", 2), builds.get("idle_hours", 48)
    low = min(builds.get("low_space_idle_hours", 6), idle)
    hourly = ", and once an hour after that, also when no session is open. The hourly start is a hidden Windows task. It ends by " \
             "itself one week after your last session, and the next session brings it back" if sys.platform == "win32" else ""
    gone = ["files a compiler makes again, from old builds (your newest {} of each project lose only what their finished libraries were built "
            "with, unless space runs out, see below)".format(newest),
            "those builds' libraries, once every byte of them was found in vcpkg's own store on this PC; one command brings them back"]
    binned = ["its own leftover temp folders", "copies of files that you still have", "snapshots that repeat another one",
              "old versions its own backup store no longer needs", "mod staging folders that a newer version replaced",
              "logs it has compressed"]
    lines = [
        "HOUSEKEEP NEEDS AN ANSWER FROM THE USER. Show them the text between the lines, whole, at the start of your next reply, "
        "then go on with their request. Never answer for them; no answer means no, and this comes back at the next session start.",
        "---",
        "**This toolkit includes housekeep, which keeps agent work from filling your drive.** Agents leave a lot behind: old "
        "builds, test copies, logs. " + ("It has learned to do more since you said yes, and it will only do the new things if "
                                         "you agree again." if again else "It does nothing here until you answer."),
        "",
        "**How it works**",
        "- **When it runs:** when a session starts{}. It waits while a game runs and never opens a window. The next session "
        "tells you what it did.".format(hourly),
        "- **Deleted for good:** {}.".format("; ".join(gone)),
        "- **To the Recycle Bin:** {}.".format("; ".join(binned)),
        "- **Stored once:** identical files in work folders share one copy on the disk, which is then read-only.",
        "- **Packed, not lost:** finished work becomes a zip. The original goes {}only after the zip was compared with it "
        "file by file. One command brings it back.".format("" if cfg["after_archive"] == "delete" else "to the Recycle Bin, and "),
        "- **Never touched:** saves, your installed game and mods, files under version control, anything you mark to keep, and "
        "work written to in the last {:g} hours (old builds: {:g}, or {:g} when space runs short). Your backups stay where they are{}.".format(
            cfg["active_hours"], idle, low, ", except old ones in the folders you chose for moving to another drive (archive_backups)"
            if cfg.get("archive_backups") else ""),
        "- **When space runs short:** it aims to keep a tenth of each drive free, at most 200 GB, and always room for Windows and your "
        "largest build. Below that, old builds go sooner. Your newest builds lose their compiler files and libraries too, but only when less is free than "
        "Windows' page or hibernation file and your largest build need, or less than a minimum you set, and nobody compiled there for "
        "at least {:g} hours. A smaller goal of your own limits that, but never below your minimum. If that is not enough, it tells you what "
        "takes the space. It never lowers its own safety rules for it.".format(builds.get("newest_idle_hours", 24)),
        "- **How sure it is:** it acts only on what it can prove, and when in doubt it leaves things alone. Everything is "
        "checked again right before it goes, and the daily log says what it did. The first run only shows you its plan, and "
        "nothing is cleaned before you approve that.",
        "- **Where it works:** " + (named if folders else "no folder yet; you choose them")
        + ", plus what the toolkit itself leaves in `{}` and `{}`. Nowhere else.".format(
            Path(cfg["root"]) / ".claude", tempfile.gettempdir()),
        "- **Moving things off this drive:** if you like, finished work goes to another hard drive or a NAS. {}"
        .format("Set to `{}`.".format(place) if place else
                                   "Without one it is zipped here, when that saves enough space."),
        "",
        "**Which do you want?**",
        "1. **Clean up for me (recommended).** All of the above.",
        "2. **Only tell me.** It measures and warns you when space runs low, and changes nothing.",
        "3. **Off.** It does nothing and does not ask again.",
        "",
        "You can change this at any time. Your agent can also switch single parts off, change the waiting times, choose the "
        "folders and keep single ones: just ask.",
        "---",
        "Write their answer down with: python tools/housekeep.py consent clean (or: report, off). After \"clean\", ask two more "
        "things and put the answers in .claude/housekeep.json: which folders hold their projects (builds.roots), and whether "
        "finished work should go to another drive or a NAS (archive_root; the folder has to exist, and is marked with: python "
        "tools/housekeep.py archive-to <folder>).",
    ]
    return "\n".join(lines)
