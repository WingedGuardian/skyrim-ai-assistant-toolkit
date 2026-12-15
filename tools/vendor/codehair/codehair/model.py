"""The only shapes the rest of CodeHair passes around: a Finding, a Note, and a Run.

A Finding is something a check PROVED. A Note is a check that could not run: it is never a
finding, because nothing was proved either way, and it is reported separately so a run cannot
look clean when part of it never happened.
"""
from __future__ import annotations

from dataclasses import dataclass, field

SEVERITY_ORDER = ("blocker", "major", "minor", "info")
SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITY_ORDER)}

EVIDENCE_ORDER = ("MEASURED", "READ", "INFERRED", "ASSUMED")


SCOPES = ("in-diff", "pre-existing")


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    title: str
    detail: str = ""
    file: str = ""
    evidence: str = "READ"
    # Tier 1: a finding on a file that did not change since the baseline is pre-existing. It is
    # still reported (players already have it) but it does not gate the release.
    scope: str = "in-diff"
    # Aggregated findings (a group of junk files) name every file, so scoping sees the one that
    # changed instead of judging the group by its first member.
    files: tuple = ()
    # The records a finding is about, as "FormID:TYPE". A record-level scope judges a finding on a
    # changed plugin by these, so an untouched record's finding stays pre-existing. Every plugin
    # rule aggregates, so this is always the set -- there is no single-record form to keep.
    records: tuple = ()
    # Where inside the record a line-level pass pointed (Spriggit YAML): 0 means "not known".
    line: int = 0

    def __post_init__(self):
        if self.severity not in SEVERITY_RANK:
            raise ValueError("unknown severity {!r}".format(self.severity))
        if self.evidence not in EVIDENCE_ORDER:
            raise ValueError("unknown evidence {!r}".format(self.evidence))
        if self.scope not in SCOPES:
            raise ValueError("unknown scope {!r}".format(self.scope))

    def paths(self):
        """Every file this finding is about (empty for a package-level finding)."""
        if self.files:
            return tuple(self.files)
        return (self.file,) if self.file else ()

    def to_dict(self):
        out = {
            "rule": self.rule,
            "severity": self.severity,
            "title": self.title,
            "detail": self.detail,
            "file": self.file,
            "evidence": self.evidence,
            "scope": self.scope,
        }
        if self.files:
            out["files"] = list(self.files)
        if self.records:
            out["records"] = list(self.records)
        if self.line:
            out["line"] = self.line
        return out


@dataclass(frozen=True)
class Note:
    """A check that could not run, and why. Never counted as a finding."""

    rule: str
    why: str

    def to_dict(self):
        return {"rule": self.rule, "why": self.why}


@dataclass
class Run:
    findings: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    rules_run: int = 0
    package: dict = field(default_factory=dict)
    baseline: dict = field(default_factory=dict)
    diff: dict = field(default_factory=dict)

    def active(self):
        """Findings this change is responsible for. Pre-existing ones are reported separately."""
        return [f for f in self.findings if f.scope != "pre-existing"]

    def pre_existing(self):
        return [f for f in self.findings if f.scope == "pre-existing"]

    def counts(self):
        out = {name: 0 for name in SEVERITY_ORDER}
        for f in self.active():
            out[f.severity] += 1
        return out

    def sorted_findings(self):
        return sorted(self.active(), key=lambda f: (SEVERITY_RANK[f.severity], f.rule, f.file, f.title))

    def worst(self, floor="info"):
        """The worst severity at or above `floor` among active findings, or None."""
        rank = SEVERITY_RANK[floor]
        found = [f for f in self.active() if SEVERITY_RANK[f.severity] <= rank]
        return min((f.severity for f in found), key=lambda s: SEVERITY_RANK[s], default=None)

    def failed(self, fail_on="blocker"):
        """True when a finding at or above `fail_on` exists. fail_on='none' never fails."""
        if fail_on == "none":
            return False
        return self.worst(fail_on) is not None
