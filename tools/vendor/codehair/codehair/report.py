"""Reporters: one Run, three surfaces (terminal, Markdown for a PR comment, JSON for a machine).

Every surface prints the denominators it can: how many rules ran, how many could not, and how many
findings of each severity. A report that cannot be checked against its own totals is not a report.
"""
from __future__ import annotations

from . import REPORT_SCHEMA, __version__
from .model import SEVERITY_ORDER, SEVERITY_RANK


def _plural(n, one, many=None):
    return "{} {}".format(n, one if n == 1 else (many or one + "s"))


def result_label(run, fail_on="blocker", strict=False):
    counts = run.counts()
    failed = run.failed(fail_on)
    if failed:
        worst = run.worst(fail_on)
        summary = ", ".join("{} {}".format(counts[s], s) for s in SEVERITY_ORDER if counts[s])
        return "FAIL", summary
    if strict and run.notes:
        return "COULD-NOT-CHECK", _plural(len(run.notes), "rule") + " did not run"
    summary = _summary(run)
    # "PASS - 1 blocker" is a report arguing with itself: with --fail-on none nothing is gated.
    if fail_on == "none" and run.active():
        return "NOT GATED", summary
    return "PASS", summary


def _summary(run):
    counts = run.counts()
    text = ", ".join("{} {}".format(counts[s], s) for s in SEVERITY_ORDER if counts[s]) or "no findings"
    pre = len(run.pre_existing())
    if pre:
        text += " ({} pre-existing, not gating)".format(pre)
    return text


def exit_code(run, fail_on="blocker", strict=False):
    if run.failed(fail_on):
        return 1
    if strict and run.notes:
        return 3
    return 0


def render_text(run, fail_on="blocker", strict=False):
    pkg = run.package
    lines = [
        "CodeHair {} - verification report".format(__version__),
        "package   : {}".format(pkg.get("label", "")),
        "            {} files ({:.1f} KiB), {} plugin(s), {} compiled script(s), {} mesh(es)".format(
            pkg.get("files", 0), (pkg.get("bytes") or 0) / 1024.0,
            pkg.get("plugins", 0), pkg.get("scripts", 0), pkg.get("meshes", 0)),
    ]
    if run.baseline:
        lines.append("baseline  : {}".format(run.baseline.get("label", "")))
        d = run.diff or {}
        lines.append("changes   : {} changed, {} new, {} removed, {} unchanged".format(
            len(d.get("changed", [])), len(d.get("new", [])), len(d.get("missing", [])),
            d.get("unchanged", 0)))
        rec = d.get("records") or {}
        if rec:
            line = "records   : {} changed, {} new, {} removed in {} plugin(s)".format(
                sum(len(v.get("changed", [])) for v in rec.values()),
                sum(len(v.get("new", [])) for v in rec.values()),
                sum(len(v.get("removed", [])) for v in rec.values()), len(rec))
            renumbered = sum(1 for v in rec.values() if v.get("renumbered"))
            if renumbered:
                line += " ({} renumbered by a master change)".format(renumbered)
            lines.append(line)
    else:
        lines.append("baseline  : none (whole package in scope; --baseline narrows it to this change)")
    lines.append("checks    : {} rules ran, {} could not check".format(run.rules_run, len(run.notes)))
    lines.append("")

    if not run.active():
        lines.append("No findings in this change." if run.baseline else "No findings.")
        lines.append("")
    for severity in SEVERITY_ORDER:
        group = [f for f in run.sorted_findings() if f.severity == severity]
        if not group:
            continue
        lines.append("{} ({})".format(severity.upper(), len(group)))
        for f in group:
            # Most titles already end in the path; printing it twice is noise, not evidence.
            place = f.file + (":{}".format(f.line) if f.line else "")
            where = "  {}".format(place) if f.file and f.file not in f.title else ""
            lines.append("  {}  {}{}  [{}]".format(f.rule, f.title, where, f.evidence))
            if f.detail:
                for detail_line in f.detail.splitlines():
                    lines.append("      " + detail_line)
        lines.append("")

    pre = run.pre_existing()
    if pre:
        # Reported, not gated: players already have these, and fixing them is not this release's job.
        lines.append("PRE-EXISTING ({} - unchanged since the baseline, not gating)".format(len(pre)))
        for f in sorted(pre, key=lambda f: (SEVERITY_RANK[f.severity], f.rule, f.file)):
            extra = "  " + f.title if f.file and f.file not in f.title else ""
            lines.append("  {}  {}{}".format(f.rule, f.file or f.title, extra))
        lines.append("")

    if run.notes:
        lines.append("NOT CHECKED{}".format("" if strict else " (pass --strict to fail the run on these)"))
        for note in run.notes:
            lines.append("  {}  {}".format(note.rule, note.why))
        lines.append("")

    label, summary = result_label(run, fail_on, strict)
    lines.append("RESULT: {}{}  (fail on: {}, exit {})".format(
        label, " - " + summary if summary else "", fail_on, exit_code(run, fail_on, strict)))
    return "\n".join(lines) + "\n"


def render_markdown(run, fail_on="blocker", strict=False):
    label, _ = result_label(run, fail_on, strict)
    counts = run.counts()
    out = [
        "## CodeHair: {}".format(label.title() if label != "COULD-NOT-CHECK" else label),
        "",
        "| | |",
        "|---|---|",
        "| Package | `{}` |".format(run.package.get("label", "")),
        "| Files | {} |".format(run.package.get("files", 0)),
    ]
    if run.baseline:
        out.append("| Baseline | `{}` |".format(run.baseline.get("label", "")))
    out += [
        "| Rules run | {} |".format(run.rules_run),
        "| Blockers | {} |".format(counts["blocker"]),
        "| Major | {} |".format(counts["major"]),
        "| Minor | {} |".format(counts["minor"]),
        "| Info | {} |".format(counts["info"]),
        "| Could not check | {} |".format(len(run.notes)),
        "| Pre-existing (not gating) | {} |".format(len(run.pre_existing())),
        "",
    ]
    if not run.active():
        out += ["No findings in this change." if run.baseline else "No findings.", ""]
    for severity in SEVERITY_ORDER:
        group = [f for f in run.sorted_findings() if f.severity == severity]
        if not group:
            continue
        out.append("### {} ({})".format(severity.title(), len(group)))
        out.append("")
        for f in group:
            place = (f.file or "-") + (":{}".format(f.line) if f.line else "")
            out.append("- **{}** `{}` — {}{}".format(
                f.rule, place, f.title, "  \n  " + f.detail.replace("\n", "\n  ") if f.detail else ""))
        out.append("")
    if run.pre_existing():
        out += ["### Pre-existing ({}) - not gating".format(len(run.pre_existing())), ""]
        for f in sorted(run.pre_existing(), key=lambda f: (SEVERITY_RANK[f.severity], f.rule, f.file)):
            out.append("- `{}` `{}` — {}".format(f.rule, f.file or "-", f.title))
        out.append("")
    if run.notes:
        out += ["### Could not check ({})".format(len(run.notes)), ""]
        for note in run.notes:
            out.append("- `{}` — {}".format(note.rule, note.why))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def as_json(run, fail_on="blocker", strict=False):
    label, summary = result_label(run, fail_on, strict)
    return {
        "schema": REPORT_SCHEMA,
        "tool": "codehair",
        "version": __version__,
        "result": {
            "label": label.lower().replace("-", "_"),
            "summary": summary,
            "fail_on": fail_on,
            "strict": strict,
            # "package": every finding the run produced. "diff": baseline-scoped, so `findings`
            # is this change only and `pre_existing` holds the rest. A consumer must know which.
            "scope": "diff" if run.baseline else "package",
            "exit": exit_code(run, fail_on, strict),
            "worst": run.worst(),
            "counts": run.counts(),
        },
        "package": run.package,
        "baseline": run.baseline or None,
        "diff": run.diff or None,
        "rules_run": run.rules_run,
        # counts describe this list exactly; pre-existing findings are their own list below.
        "findings": [f.to_dict() for f in run.sorted_findings()],
        "pre_existing": {
            "count": len(run.pre_existing()),
            "findings": [f.to_dict() for f in run.pre_existing()],
        },
        "not_checked": [n.to_dict() for n in run.notes],
    }
