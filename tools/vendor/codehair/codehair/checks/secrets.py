"""Secrets and personal data in a package: an API key shipped by accident cannot be taken back.

The rules never print a secret. A finding names the file, the line and the KIND of credential, plus
the first four characters and the length so the author can find it; the report (which gets pasted
into PRs) never carries the value.

Two tiers of confidence, on purpose:
- A token in a *vendor format* (a GitHub, AWS, Google, Slack, OpenAI/Anthropic, Stripe, Discord token,
  a private-key block, a JWT) is reported wherever it is, in text or in the strings of a binary.
- A *generic* `api_key = "..."` assignment is reported only in text files, only when the value is long,
  high-entropy and not a placeholder, because that shape has false positives.
"""
from __future__ import annotations

import math
import os
import re
from fnmatch import fnmatch

from ..model import Finding
from . import rule

MAX_READ = 16 * 1024 * 1024
SKIP_EXT = frozenset({
    ".dds", ".png", ".jpg", ".jpeg", ".tga", ".bmp", ".gif", ".nif", ".kf", ".hkx", ".wav", ".xwm", ".fuz",
    ".lip", ".ogg", ".mp3", ".mp4", ".bsa", ".ba2", ".esp", ".esm", ".esl", ".swf", ".ttf", ".otf", ".zip",
    ".7z", ".rar", ".gz", ".strings", ".ilstrings", ".dlstrings", ".seq", ".bik"})
BINARY_EXT = frozenset({".dll", ".exe", ".pex", ".pdb", ".so", ".dylib", ".bin", ".dat"})

# (kind, pattern). Specific enough that a match is a credential, not a lookalike.
TOKENS = (
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,}\b")),
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}\b")),
    ("Stripe live key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{16,}\b")),
    ("Discord bot token", re.compile(r"\b[MN][A-Za-z0-9]{23}\.[\w\-]{6}\.[\w\-]{27,}\b")),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY")),
)

# `name = "value"` / `"name": "value"` / `name: value` / an HTTP header, where the name says credential.
GENERIC = re.compile(
    r"""(?ix)
    (?P<name>[A-Za-z0-9_\-.]*(?:api[_\-]?key|apikey|secret|token|passw(?:or)?d|bearer|auth[_\-]?key|private[_\-]?key|nexus[_\-]?key)[A-Za-z0-9_\-.]*)
    ["']?\s*[:=]\s*["']?
    (?P<value>[A-Za-z0-9+/=_\-.~]{20,})
    """)
# `steam.apikey`, `github.token`: a dotted name whose last part is itself a credential word is a setting, not a file.
CREDENTIAL_SUFFIXES = {"apikey", "api_key", "key", "token", "secret", "password", "passwd", "pwd", "pass", "auth",
                       "credential", "credentials", "bearer"}
DIGEST = re.compile(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|[0-9a-fA-F]{128}")   # md5/sha1/sha256/sha512
PLACEHOLDER = re.compile(r"(?i)your|example|sample|placeholder|changeme|dummy|test|fake|insert|xxxx|\*\*\*|redact|todo|none|null|<|\$\{|%\(|\{\{")

SECRET_FILES = (".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.keystore", "*.jks", "id_rsa", "id_dsa",
                "id_ecdsa", "id_ed25519", "credentials.json", "client_secret*.json", "secrets.*", "*.kdbx",
                ".npmrc", ".pypirc", ".netrc", ".git-credentials", "*apikey*", "*api_key*", "*api-key*",
                "nexus*key*", "*.secret", "*.secrets")
SECRET_FILE_OK = ("*.pub",)

USER_PATH = re.compile(r"(?i)\b[a-z]:[\\/]+users[\\/]+([^\\/\s\"'<>:*?|\x00-\x1f]{2,40})")
GENERIC_USERS = frozenset({"user", "users", "username", "you", "yourname", "your_name", "name", "public", "default",
                           "all users", "example", "me", "<user>", "%username%", "someone", "admin", "player",
                           "yourusername", "your-name", "%userprofile%", "default user"})


def _entropy(text):
    if not text:
        return 0.0
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((n / len(text)) * math.log2(n / len(text)) for n in counts.values())


def _hint(value):
    return "{}... ({} chars)".format(value[:4], len(value))


def _is_text(data):
    return b"\x00" not in data[:4096]


def _allowed(ctx, path):
    return any(fnmatch(path, g) or fnmatch(path.lower(), g.lower()) for g in ctx.cfg.get("allow_secrets") or [])


def _scan_entries(ctx):
    """-> list of (entry, kind, line, hint) for credentials; cached, shared by SEC-001 and SEC-003."""
    def build():
        creds, paths, unread = [], [], []
        for e in ctx.entries():
            low = e.path.lower()
            ext = os.path.splitext(low)[1]
            if ("/" + low).find("/.git/") >= 0:
                continue
            if ext in SKIP_EXT or _allowed(ctx, e.path):
                continue
            if e.size > MAX_READ:
                unread.append(e.path)
                continue
            try:
                data = ctx.package.read(e.path)
            except Exception:
                unread.append(e.path)
                continue
            binary = ext in BINARY_EXT or not _is_text(data)
            text = data.decode("latin-1") if binary else data.decode("utf-8", "replace")
            seen = set()
            for lineno, line in enumerate(text.splitlines() if not binary else [text], 1):
                for kind, pat in TOKENS:
                    for m in pat.finditer(line):
                        if (kind, m.group(0)) in seen:
                            continue
                        seen.add((kind, m.group(0)))
                        creds.append((e, kind, 0 if binary else lineno, _hint(m.group(0))))
                if binary:
                    continue
                for m in GENERIC.finditer(line):
                    value = m.group("value")
                    if PLACEHOLDER.search(value) or PLACEHOLDER.search(line[:m.start("value")][-40:]):
                        continue
                    if any(value in token or token in value for _, token in seen if isinstance(token, str)):
                        continue          # the vendor-format pattern already reported this very value
                    if len(set(value)) < 8 or _entropy(value) < 3.5 or not re.search(r"[A-Za-z]", value) \
                            or not re.search(r"\d", value):
                        continue
                    if value.lower().endswith((".psc", ".pex", ".esp", ".json", ".dll", ".ini")) or "." in value[:-1] \
                            and re.search(r"[A-Za-z]{3,}\.[A-Za-z]{2,}\.", value):
                        continue          # a dotted identifier or a file name, not a secret
                    name_start = m.start("name")
                    ext = re.search(r"\.([A-Za-z][A-Za-z0-9]{0,9})$", m.group("name"))
                    path_like = line[name_start - 1:name_start] in ("/", "\\") \
                        or (ext and ext.group(1).lower() not in CREDENTIAL_SUFFIXES)
                    if path_like and DIGEST.fullmatch(value):
                        continue          # a manifest entry: a file path (that happens to say token/secret) -> its hash
                    if (m.group("name"), value) in seen:
                        continue
                    seen.add((m.group("name"), value))
                    creds.append((e, "value assigned to `{}`".format(m.group("name")[:40]), lineno, _hint(value)))
            for m in USER_PATH.finditer(text):
                name = m.group(1)
                if name.lower() in GENERIC_USERS or name.startswith(("%", "<", "{", "$")):
                    continue
                paths.append((e, name, text.count("\n", 0, m.start()) + 1 if not binary else 0))
        return creds, paths, unread

    return ctx.cache("secrets", build)


@rule("CH-SEC-001")
def credential_in_file(ctx):
    creds, _, unread = _scan_entries(ctx)
    groups = {}
    for e, kind, line, hint in creds:
        groups.setdefault((e.path, kind), []).append((line, hint))
    out = []
    for (path, kind), hits in sorted(groups.items()):
        lines = sorted({h[0] for h in hits if h[0]})
        out.append(Finding(
            "CH-SEC-001", "blocker",
            "Credential in the package: {} in {}{}".format(kind, path, " (x{})".format(len(hits)) if len(hits) > 1 else ""),
            "{}{}. Starts {}. Remove it and ROTATE the credential: anything that was ever in a published "
            "package or a public repo must be treated as leaked, even after the file is fixed.".format(
                "Line(s) " + ", ".join(str(n) for n in lines[:8]) if lines else "Found in the file's strings", "",
                ", ".join(sorted({h[1] for h in hits})[:3])),
            path, "MEASURED", line=lines[0] if lines else 0))
    from ..model import Note
    if any(("/" + e.path.lower()).find("/.git/") >= 0 for e in ctx.entries()):
        out.append(Note("CH-SEC-001", "the .git folder was not scanned: a key committed earlier survives in history "
                                      "even after its file is fixed (check with `git log -p -S<start of key>`)"))
    if unread:
        out.append(Note("CH-SEC-001", "{} file(s) not scanned (over {} MB or unreadable): {}".format(
            len(unread), MAX_READ // (1024 * 1024), ", ".join(unread[:3]))))
    return out


@rule("CH-SEC-002")
def credential_file(ctx):
    out = []
    for e in ctx.entries():
        base = e.path.rsplit("/", 1)[-1]
        low = base.lower()
        if _allowed(ctx, e.path) or any(fnmatch(low, g) for g in SECRET_FILE_OK):
            continue
        if any(fnmatch(low, g) for g in SECRET_FILES):
            out.append(Finding("CH-SEC-002", "blocker", "File that holds credentials by its name: {}".format(e.path),
                               "`{}` is the kind of file that carries keys, passwords or private keys "
                               "(.env, *.pem, id_rsa, credentials.json, *apikey*). If it is not one, add it to "
                               "`allow_secrets` in codehair.json.".format(base), e.path, "MEASURED"))
    return out


@rule("CH-SEC-003")
def personal_path(ctx):
    _, paths, _ = _scan_entries(ctx)
    groups = {}
    for e, name, line in paths:
        groups.setdefault((e.path, name), []).append(line)
    return [Finding("CH-SEC-003", "minor",
                    "Personal path in {}: a Windows user folder named `{}`".format(path, name),
                    "{}. A build path (a .pdb or log path inside a DLL, a script, a readme) names the author's "
                    "Windows account. Harmless in game, but it is personal data in every download.".format(
                        "Line(s) " + ", ".join(str(n) for n in sorted(set(l for l in lines if l))[:8])
                        if any(lines) else "Found in the file's strings"),
                    path, "MEASURED", line=next((l for l in lines if l), 0))
            for (path, name), lines in sorted(groups.items())]
