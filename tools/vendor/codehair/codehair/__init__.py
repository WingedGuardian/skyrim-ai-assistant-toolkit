"""CodeHair — a verification gate for Skyrim mod packages.

Tier 0 answers one question about a package (folder or zip): *is anything in it provably wrong?*
It reports findings with a rule id, a severity and an evidence tier, and never fixes anything.

    python -m codehair verify <package> [--baseline SHIPPED-MANIFEST.json]

The rule catalogue lives in codehair/rules.py and its prose in docs/RULES.md.
"""

__version__ = "0.10.1"

# /2: `findings` is this change's findings only, and `result.counts` describes exactly that list.
# Everything on an unchanged file moved to `pre_existing`, and `result.scope` says which of the two
# modes ran. A /1 consumer that counted `findings` would still be right, but one that assumed the
# list covered the whole package would silently narrow -- hence the major bump, not a new field.
REPORT_SCHEMA = "codehair.report/2"
# /2: per-record body fingerprints, so record-level scope works offline. A /1 manifest loads as an
# error rather than as a baseline with silently missing record data.
MANIFEST_SCHEMA = "codehair.manifest/2"
