"""Check registry and the run loop.

A check is a function registered against a rule id. It returns Findings, and Notes for anything it
could not establish. A check that raises is reported as a Note, not as a pass: a crashed check
proved nothing, and `--strict` refuses to call such a run clean.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatch

from ..model import Finding, Note

REGISTRY = {}


def rule(rule_id):
    """Register a check function under a rule id. One implementation per rule, enforced."""

    def register(fn):
        if rule_id in REGISTRY:
            raise RuntimeError("rule {} already has a check".format(rule_id))
        REGISTRY[rule_id] = fn
        return fn

    return register


@dataclass
class Context:
    package: object
    cfg: dict
    baseline: dict | None = None
    opts: dict = field(default_factory=dict)
    _cache: dict = field(default_factory=dict)

    def entries(self):
        ignore = self.cfg.get("ignore") or []
        if not ignore:
            return list(self.package.entries)
        return [e for e in self.package.entries
                if not any(fnmatch(e.path, p) or fnmatch(e.path.lower(), p.lower()) for p in ignore)]

    def cache(self, key, build):
        if key not in self._cache:
            self._cache[key] = build()
        return self._cache[key]

    def opt(self, name, default=None):
        return self.opts.get(name, default)

    @property
    def is_vr(self):
        return self.cfg.get("target") == "vr"

    @property
    def profile(self):
        """release (a package about to be published) or installed (a folder in a modlist)."""
        return self.cfg.get("profile") or "release"


def run_all(ctx):
    """Run every registered rule in catalogue order -> (findings, notes, rules_run)."""
    from ..rules import RULES

    findings, notes, rules_run = [], [], 0
    only = ctx.opt("only")
    for rule_id in RULES:
        if only and not rule_id.startswith(tuple(only)):
            continue
        fn = REGISTRY.get(rule_id)
        if fn is None:
            notes.append(Note(rule_id, "no check is registered for this rule (engine bug)"))
            continue
        rules_run += 1
        try:
            produced = list(fn(ctx) or [])
        except Exception as exc:  # a crashed check proves nothing, so it cannot pass silently
            notes.append(Note(rule_id, "check crashed: {}: {}".format(type(exc).__name__, exc)))
            continue
        for item in produced:
            if isinstance(item, Note):
                notes.append(item)
            elif isinstance(item, Finding):
                findings.append(item)
            else:
                raise TypeError("{} returned {!r}, not a Finding or Note".format(rule_id, item))
    return findings, notes, rules_run


from . import packaging, plugins, content, baseline, papyrus, secrets  # noqa: E402,F401  (registration side effects)
