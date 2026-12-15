"""Tier 1: which findings belong to THIS change.

Two levels, applied in order:

1. **File.** A finding about a file that is byte-identical to the baseline is `pre-existing`: still
   reported, because players already have it, but it does not gate the release.
2. **Record.** When a plugin's bytes changed, a finding that names records follows those records.
   The manifest carries a body fingerprint per record, so a release that edits one weapon in a
   2,000-record plugin gates on that weapon and files the rest as pre-existing.

Three deliberate choices, each with a test:

- **No baseline means whole-package scope.** Every finding stays in scope and the report says so.
  A quietly narrower scope would make a clean run mean less than it appears to.
- **A path the package does not contain stays in scope.** That is the removal finding (`CH-BL-001`)
  and any baseline entry that vanished: judging it by "unchanged" would silence the one rule that
  exists to report exactly that.
- **A record-attributed finding on a plugin with no fingerprints to compare stays in scope.**
  "Nothing to compare" must not read as "nothing changed" -- the same reason a rule that cannot run
  is a note rather than a pass.
"""
from __future__ import annotations

from dataclasses import replace

# A finding is a property of the RELEASE, not of a file's bytes, when its evidence is a run argument.
# CH-CLM-001 compares the package's claim with --expect-version: bump the release and forget the
# Info.xml, and the file is byte-identical while the mismatch is brand new. Scoping that out would
# hide the exact mistake the rule exists to catch.
# A credential is never "somebody else's old problem" either: an unchanged file that holds a key is still a
# key in every download, and the fix (rotate it) is this release's to make.
NEVER_PRE_EXISTING = frozenset({"CH-CLM-001", "CH-SEC-001", "CH-SEC-002"})


def classify(findings, diff, package_paths_lower):
    """Mark findings `pre-existing` when neither their file nor their records changed."""
    changed = {p.lower() for p in diff.get("changed", [])}
    changed |= {p.lower() for p in diff.get("new", [])}
    present = {p.lower() for p in package_paths_lower}
    compared = {p.lower() for p in diff.get("record_baseline", [])}
    # A removed record is part of this change by definition: it is what CH-BL-002 reports, and
    # leaving it out of `touched` would file the deletion as pre-existing -- the one finding whose
    # whole subject is the change.
    touched = {path.lower(): set(entry.get("changed", [])) | set(entry.get("new", []))
                                        | set(entry.get("removed", []))
               for path, entry in (diff.get("records") or {}).items()}

    out = []
    for finding in findings:
        if finding.rule in NEVER_PRE_EXISTING:
            out.append(finding)
            continue
        paths = [p.lower() for p in finding.paths()]
        if not paths:
            out.append(finding)              # package-level: always this change's problem
        elif any(p in changed for p in paths):
            keys = finding.records
            if keys and len(paths) == 1 and paths[0] in compared:
                # The plugin changed: judge the finding by the records it names. A plugin with no
                # fingerprints in the manifest falls through to "in scope" on purpose.
                keys_touched = touched.get(paths[0], set())
                if any(k in keys_touched for k in keys):
                    out.append(finding)
                else:
                    out.append(replace(finding, scope="pre-existing"))
            else:
                out.append(finding)
        elif all(p in present for p in paths):
            out.append(replace(finding, scope="pre-existing"))
        else:
            out.append(finding)              # a path the package no longer has: keep it loud
    return out
