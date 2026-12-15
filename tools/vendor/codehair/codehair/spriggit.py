"""Line-level attribution through Spriggit.

Record-level scope already answers *which record* changed (manifest fingerprints). This answers
*where inside it*: Spriggit serializes each record to its own YAML, one top-level key per subrecord,
so a finding can name a line instead of a record.

Measured shape (Spriggit 0.41.0, Spriggit.Yaml.Skyrim, `-g SkyrimSE`):

    <Category>/<Name> - <FormID>_<ModKey>.yaml     one file per record
    RecordData.yaml                               header and master list
    spriggit-meta.json

and the per-record file starts:

    1  FormKey: 001828:SimplyKnock.esp
    2  EditorID: _SK_KnockPerk

so a record's YAML file is its own review surface: in a Spriggit-backed repository each record is a
separate file with a separate diff. The pointer a finding gets is that file and its first line.
Subrecord names and their lines are deliberately NOT indexed yet: nothing consumes them until a
rule names a subrecord, and the subrecord *diff* needs the previous release serialized first.

Deliberately optional: Spriggit is .NET, resolves a nuget package and takes seconds per plugin, so
`--lines` is opt-in and a missing tool is a usage error, not a silent no-op.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window for child processes on Windows
import tempfile
from functools import lru_cache

from . import esp

PACKAGE = "Spriggit.Yaml.Skyrim"
RELEASES = {"se": "SkyrimSE", "ae": "SkyrimSE", "vr": "SkyrimVR", "le": "Skyrim"}

_VERSION_RE = re.compile(r"Spriggit version\s+(\d+\.\d+\.\d+)")


def available():
    """(path or None, reason). Checks the tool, not a config file."""
    exe = shutil.which("spriggit")
    if exe:
        return exe, ""
    return None, "spriggit is not on PATH (dotnet tool install --global Spriggit.CLI)"


@lru_cache(maxsize=4)
def version(exe):
    """The CLI version, which is also the serialization package version it resolves (cached: one
    process per run, not one per plugin)."""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60,
                             creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    match = _VERSION_RE.search(out.stdout or "")
    if not match:
        return None, "could not read a version from `spriggit --version`"
    return match.group(1), ""


def index_dir(directory):
    """{FormID: {'file', 'line'}} from a Spriggit output folder. Pure, so it is testable."""
    index = {}
    for base, _, files in os.walk(directory):
        for name in files:
            if not name.lower().endswith(".yaml") or name == "RecordData.yaml":
                continue
            path = os.path.join(base, name)
            formid, form_line = None, 0
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    for number, line in enumerate(handle, 1):
                        if line.startswith("FormKey:"):
                            formid = line.split(":", 1)[1].strip().split(":")[0]
                            form_line = number
                            break
            except OSError:
                continue
            if formid:
                index[int(formid, 16)] = {
                    "file": os.path.relpath(path, directory).replace("\\", "/"),
                    "line": form_line,
                }
    return index


def serialize(package, plugin_path, cfg, workdir):
    """(index or None, error). One plugin, serialized into a scratch folder under `workdir`."""
    exe, reason = available()
    if not exe:
        return None, reason
    pkg_version, reason = version(exe)
    if not pkg_version:
        return None, reason
    name = plugin_path.rsplit("/", 1)[-1]
    source = os.path.join(workdir, name)
    with open(source, "wb") as handle:
        handle.write(package.read(plugin_path))
    target = os.path.join(workdir, name + "-yaml")
    command = [exe, "serialize", "-i", source, "-o", target,
               "-g", RELEASES.get(cfg.get("target") or "se", "SkyrimSE"),
               "-p", PACKAGE, "-v", pkg_version]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=600,
                                creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    if result.returncode != 0 or not os.path.isdir(target):
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        return None, "spriggit failed: {}".format(tail[-1] if tail else "no output")
    index = index_dir(target)
    if not index:
        return None, "spriggit produced no record YAML"
    return index, ""


def lookup(index, record_key):
    """The YAML entry for a 'FormID:TYPE' key, tolerating Spriggit's short FormID form."""
    try:
        formid = int(record_key.split(":", 1)[0], 16)
    except ValueError:
        return None
    hit = index.get(formid)
    if hit:
        return hit
    # A light plugin's record may be written with a shorter FormID; match on the low 24 bits, but
    # only when exactly one record answers, since overrides share that space.
    low = formid & 0x00FFFFFF
    matches = [value for key, value in index.items() if (key & 0x00FFFFFF) == low]
    return matches[0] if len(matches) == 1 else None


def annotate(ctx, findings):
    """(findings with line/field attached, warnings). Serializes each plugin at most once."""
    from dataclasses import replace

    out, warnings, cache = [], [], {}
    for finding in findings:
        keys = finding.records
        if not keys or not finding.file.lower().endswith(esp.PLUGIN_EXT):
            out.append(finding)
            continue
        if finding.file not in cache:
            root = ctx.cache("spriggit-work", lambda: tempfile.mkdtemp(prefix="codehair-spriggit-"))
            workdir = os.path.join(root, finding.file.replace("/", "_"))
            os.makedirs(workdir, exist_ok=True)
            cache[finding.file] = serialize(ctx.package, finding.file, ctx.cfg, workdir)
        index, error = cache[finding.file]
        if index is None:
            warnings.append("{}: {}".format(finding.file, error))
            out.append(finding)
            continue
        # Aggregated findings list many records; the pointer names the first one and the report's
        # detail already says which records are meant.
        hit = lookup(index, keys[0])
        if hit:
            out.append(replace(finding, line=hit["line"]))
        else:
            warnings.append("{}: no YAML for record {}".format(finding.file, keys[0]))
            out.append(finding)
    return out, warnings
