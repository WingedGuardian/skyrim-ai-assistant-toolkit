"""Check optional tool identities without opening plugins or starting a GUI."""

import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from skyrim_paths import find_7zip


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WINDOWS = os.name == "nt"


def row(label, status, detail=""):
    print(f"  {label:22} {status:13} {detail}".rstrip())


def executable(name, *locations):
    return next((str(path) for path in locations if path.is_file()), None) or shutil.which(name)


def probe(label, command, expected, root):
    try:
        result = subprocess.run(command, cwd=root, capture_output=True, stdin=subprocess.DEVNULL,
                                encoding="utf-8", errors="replace", timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        row(label, "CANNOT START", str(exc))
        return False
    output = result.stdout + "\n" + result.stderr
    # Some help commands return nonzero and xelib can fail during stdio
    # shutdown under Git Bash. The probe must exhibit its own identity.
    identity = re.search(expected, output, re.IGNORECASE | re.MULTILINE)
    if identity is None:
        detail = next((line.strip()[:100] for line in reversed(output.splitlines()) if line.strip()), "no output")
        row(label, "CANNOT START", f"exit {result.returncode}; {detail}")
        return False
    row(label, "ok", identity.group().strip())
    return True


def optional(label, path, args, expected, root):
    if path is None:
        row(label, "not installed", "(optional)")
        return True
    return probe(label, [str(path), *args], expected, root)


def probes(root):
    tools = root / "tools"
    ok = []
    if WINDOWS:
        for tool, banner in (("Champollion", "PEX decompiler"), ("Caprica", "Papyrus Compiler")):
            path = executable(tool, tools / tool / f"{tool}.exe")
            ok.append(optional(tool, path, ["--help"], rf"^\s*{tool} {banner}\s+v?\d[^\r\n]*", root))
        bin_root = tools / "automod/src/SpookysAutomod.Cli/bin/Release/net10.0/tools/bsarch"
        bsarch = executable("bsarch", bin_root / "bsarch.exe")
        ok.append(optional("BSArch", bsarch, [], r"^\s*BSArch\s+v?\d[^\r\n]*", root))
        packages = root / "node_modules"
        if ((packages / "xeditlib").exists() or (packages / "koffi").exists()
                or (tools / "xelib/xelib.js").is_file()):
            check = Path(__file__).with_name("xelib") / "probe-binding.js"
            ok.append(probe("XEditLib / koffi", ["node", str(check), str(root)],
                            r"^XEditLib / koffi ready$", root))
        else:
            row("XEditLib / koffi", "not installed", "(optional)")
        nifly = tools / "pynifly" / "io_scene_nifly"
        if (tools / "pynifly").exists():
            command = [sys.executable, "-B", "-c",
                       "import sys; sys.path.insert(0, sys.argv[1]); from pyn import pynifly; print('PyNifly ready')",
                       str(nifly)]
            ok.append(probe("PyNifly", command, r"^PyNifly ready$", root))
        else:
            row("PyNifly", "not installed", "(optional)")
    else:
        for tool in ("Champollion", "Caprica", "BSArch", "XEditLib / koffi", "PyNifly"):
            row(tool, "not supported", "(Windows tool)")

    if importlib.util.find_spec("pyffi") is None:
        row("PyFFI", "not installed", "(optional)")
    else:
        # The toolkit's PyFFI consumer supplies the same Python 3.8+ compatibility shim.
        ok.append(probe("PyFFI", [sys.executable, "-B", "-c",
                                 "import time; time.clock = time.perf_counter; "
                                 "from pyffi.formats.nif import NifFormat; print('PyFFI ready')"],
                        r"^PyFFI ready$", root))
    sevenz, how = find_7zip()
    if sevenz is None and os.environ.get("SEVENZIP"):
        row("7-Zip", "CANNOT START", how)
        ok.append(False)
    else:
        ok.append(optional("7-Zip", sevenz, [], r"^\s*(?:7-Zip|p7zip)\b[^\r\n]*", root))
    ok.append(optional("Blender", executable("blender"), ["--background", "--version"],
                       r"^\s*Blender\s+\d[^\r\n]*", root))
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if probes(Path(sys.argv[1]).resolve()) else 1)
