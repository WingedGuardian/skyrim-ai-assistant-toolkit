"""codehair.json: the per-project facts a rule cannot guess.

This is data, not policy: a list of the author's private plugins, master names they document as
requirements, folders that are legitimately source. An unknown key is an error, so a typo cannot
silently leave a check unconfigured.
"""
from __future__ import annotations

import json
import os

DEFAULTS = {
    # "release" = a package about to be published; "installed" = a folder in a modlist.
    # Release-hygiene rules (a readme at the root, a version claim) do not apply to an install,
    # where those facts live on the mod page.
    "profile": "release",
    # se / ae / vr / le; only the VR-breaking-node rule changes severity on it today.
    "target": "se",
    # The plugins every Skyrim install has. A master outside this list must be shipped in the
    # package or named in declared_masters.
    "known_masters": [
        "Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm",
        "SkyrimVR.esm",
    ],
    # Official-content masters that ship with the game, matched case-insensitively (fnmatch).
    # Creation Club content is installed game content, not a mod dependency: a mod that requires
    # it states that on its page. Flagging ~40 cc*.esl files per patch mod is noise, not a finding.
    "official_master_patterns": ["cc*", "_resourcepack.esl"],
    # Masters the author documents as requirements (Nexus page, FOMOD, readme) but does not ship.
    "declared_masters": [],
    # A mods folder to scan for masters (e.g. an MO2 mods/ directory, or --mods-root). When a
    # master lives in another package there, it is reported as info (a documentation question),
    # not as major (a missing file): on this machine it is installed, for a player it is not.
    "installed_masters_root": None,
    # Base names that must never be published, at any depth.
    "private_plugins": [],
    # Folders where source is mod content, not build scaffolding (Papyrus sources).
    "allowed_source_dirs": ["scripts/source"],
    # fnmatch patterns, relative to the package root.
    "ignore": [],
    "allow_secrets": [],
    # Papyrus review (CH-PAP-*): False switches the whole family off, and says so as a Note-free skip.
    "papyrus": True,
    # Champollion.exe, for CH-SCR-004 and for packages that ship only .pex (else $CHAMPOLLION / PATH).
    "champollion": None,
    # A Papyrus.N.log to join the Papyrus findings against (turns on CH-PAP-009/010).
    "papyrus_log": None,
    # An MO2 profile folder (plugins.txt) so CH-PAP-004 knows which plugins are really active.
    "load_order_dir": None,
    # A suppression file for the Papyrus review: findings listed there are accepted (written by
    # `codehair papyrus --write-suppress FILE --reason ...`) and left out of CH-PAP-001..010.
    "papyrus_suppress": None,
    # Default gate: blocker / major / minor / none.
    "fail_on": "major",
}

TARGETS = ("se", "ae", "vr", "le")


class ConfigError(ValueError):
    """The config file cannot be used; the message says which key."""


def _check(cfg):
    unknown = sorted(set(cfg) - set(DEFAULTS))
    if unknown:
        raise ConfigError("unknown key(s): {}".format(", ".join(unknown)))
    if cfg["profile"] not in ("release", "installed"):
        raise ConfigError("profile must be release or installed")
    if cfg["target"] not in TARGETS:
        raise ConfigError("target must be one of {}".format(", ".join(TARGETS)))
    if cfg["fail_on"] not in ("blocker", "major", "minor", "none"):
        raise ConfigError("fail_on must be blocker, major, minor or none")
    for key in ("known_masters", "declared_masters", "private_plugins", "allowed_source_dirs", "ignore",
                "official_master_patterns", "allow_secrets"):
        if not isinstance(cfg[key], list) or not all(isinstance(v, str) for v in cfg[key]):
            raise ConfigError("{} must be a list of strings".format(key))
    cfg["allowed_source_dirs"] = [d.strip("/").lower() for d in cfg["allowed_source_dirs"]]
    cfg["known_masters"] = [m.lower() for m in cfg["known_masters"]]
    cfg["official_master_patterns"] = [p.lower() for p in cfg["official_master_patterns"]]
    for key in ("champollion", "papyrus_log", "load_order_dir", "papyrus_suppress"):
        if cfg[key] is not None and not isinstance(cfg[key], str):
            raise ConfigError("{} must be a path string or null".format(key))
    if not isinstance(cfg["papyrus"], bool):
        raise ConfigError("papyrus must be true or false")
    root = cfg["installed_masters_root"]
    if root is not None and not isinstance(root, str):
        raise ConfigError("installed_masters_root must be a path string or null")
    cfg["declared_masters"] = [m.lower() for m in cfg["declared_masters"]]
    cfg["private_plugins"] = [m.lower() for m in cfg["private_plugins"]]
    return cfg


def load(path=None, overrides=None):
    cfg = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    if path:
        if not os.path.isfile(path):
            raise ConfigError("no such config file: {}".format(path))
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except ValueError as exc:
            raise ConfigError("{} is not valid JSON: {}".format(path, exc))
        if not isinstance(data, dict):
            raise ConfigError("{} must hold a JSON object".format(path))
        cfg.update(data)
    for key, value in (overrides or {}).items():
        if value is not None:
            cfg[key] = value
    return _check(cfg)
