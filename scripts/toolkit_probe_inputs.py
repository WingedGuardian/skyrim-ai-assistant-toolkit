"""Committed inputs and build-directory recovery for a ToolkitProbe receipt."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from package_toolkit_probe import git, source_members


NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def run_build_command(command, *, cwd=None):
    """Relay diagnostics from Windows processes launched without a console."""
    with subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding='utf-8', errors='replace',
                          creationflags=NO_WINDOW) as child:
        for line in child.stdout:
            print(line, end='', file=sys.stderr, flush=True)
        status = child.wait()
        if status:
            raise subprocess.CalledProcessError(status, command)


def revision(repo):
    return git(repo, 'rev-parse', 'HEAD').decode().strip()


def plain_path(path):
    info = path.lstat()
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400)


def tree_path(root, name):
    path = root / name
    if not path.is_relative_to(root) or not path.resolve().is_relative_to(root) or '..' in Path(name).parts:
        raise ValueError(f'input path is outside its snapshot: {name}')
    return path


def gitlinks(repo, sha):
    for row in git(repo, 'ls-tree', '-rz', sha).split(b'\0'):
        if row:
            info, name = row.split(b'\t', 1)
            mode, _, pin = info.decode().split()
            if mode == '160000':
                yield name.decode('utf-8'), pin


def copy_dependency(source, target, sha):
    """Borrow Git objects, and give this build its own checked-out files."""
    if not plain_path(source) or Path(git(source, 'rev-parse', '--show-toplevel').decode().strip()).resolve() != source:
        raise ValueError(f'expected a dependency checkout at {source}')
    subprocess.run(['git', 'clone', '--quiet', '--shared', '--no-checkout', '--', str(source), str(target)],
                   check=True, creationflags=NO_WINDOW)
    git(target, '-c', 'core.autocrlf=false', 'checkout', '--quiet', '--detach', sha)
    for name, pin in gitlinks(target, sha):
        copy_dependency(tree_path(source, name), tree_path(target, name), pin)


def verify_dependency(repo, sha):
    if (not plain_path(repo)
            or Path(git(repo, 'rev-parse', '--show-toplevel').decode().strip()).resolve() != repo
            or revision(repo) != sha
            or git(repo, 'status', '--porcelain', '--untracked-files=normal', '--ignore-submodules=all')):
        raise ValueError(f'pinned dependency inputs changed: {repo.name}')
    for name, pin in gitlinks(repo, sha):
        verify_dependency(tree_path(repo, name), pin)


def vcpkg_digest(vcpkg):
    executable = vcpkg / ('vcpkg.exe' if sys.platform == 'win32' else 'vcpkg')
    if not executable.is_file() or not plain_path(executable):
        raise ValueError('vcpkg bootstrap did not produce an executable in the dependency snapshot')
    return hashlib.sha256(executable.read_bytes()).hexdigest()


def bootstrap_vcpkg(vcpkg):
    command = (['cmd.exe', '/d', '/c', 'bootstrap-vcpkg.bat'] if sys.platform == 'win32'
               else ['sh', 'bootstrap-vcpkg.sh'])
    run_build_command([*command, '-disableMetrics'], cwd=vcpkg)


def verify_vcpkg_baseline(repo, baseline):
    if (git(repo, 'cat-file', '-t', baseline).strip() != b'commit'
            or git(repo, 'cat-file', '-t', f'{baseline}:versions/baseline.json').strip() != b'blob'):
        raise ValueError('the vcpkg baseline must identify a Git commit with a registry baseline')


def verify_inputs(inputs, pins, members, vcpkg_hash):
    if not plain_path(inputs):
        raise ValueError('build input snapshot cannot be a link')
    pin_file = inputs / 'pins.json'
    if not plain_path(pin_file) or json.loads(pin_file.read_text(encoding='utf-8')) != pins:
        raise ValueError('build directory belongs to different pinned inputs; select a new build directory')
    project = inputs / 'toolkit'
    if not plain_path(project):
        raise ValueError('ToolkitProbe snapshot contains a link')
    files = {}
    for directory, dirs, names in os.walk(project):
        folder = Path(directory)
        if any(not plain_path(folder / name) for name in dirs + names):
            raise ValueError('ToolkitProbe snapshot contains a link')
        for name in names:
            path = folder / name
            files[path.relative_to(project).as_posix()] = path
    if files.keys() != members.keys() or any(files[name].read_bytes() != data for name, data in members.items()):
        raise ValueError('committed ToolkitProbe snapshot changed')
    verify_dependency(inputs / 'commonlib', pins['commonlib'])
    verify_dependency(inputs / 'vcpkg', pins['vcpkg'])
    verify_vcpkg_baseline(inputs / 'vcpkg', pins['vcpkgBaseline'])
    if vcpkg_digest(inputs / 'vcpkg') != vcpkg_hash:
        raise ValueError('vcpkg executable differs from the bootstrapped snapshot')


def prepare_inputs(workspace, repo, sha, commonlib, commonlib_sha, vcpkg, vcpkg_sha):
    members = source_members(repo, sha)
    baseline = json.loads(members['tools/toolkit-probe/vcpkg.json'])['builtin-baseline']
    if not isinstance(baseline, str) or not re.fullmatch(r'[0-9a-f]{40}', baseline):
        raise ValueError('the vcpkg baseline must be a full Git commit ID')
    pins = {'toolkit': sha, 'commonlib': commonlib_sha, 'vcpkg': vcpkg_sha, 'vcpkgBaseline': baseline}
    inputs = workspace / 'inputs'
    if not inputs.exists():
        with tempfile.TemporaryDirectory(prefix='prepare-', dir=workspace) as scratch:
            stage = Path(scratch) / 'inputs'
            project = stage / 'toolkit'
            project.mkdir(parents=True)
            for name, data in members.items():
                path = tree_path(project, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            copy_dependency(commonlib, stage / 'commonlib', commonlib_sha)
            copy_dependency(vcpkg, stage / 'vcpkg', vcpkg_sha)
            verify_vcpkg_baseline(stage / 'vcpkg', baseline)
            bootstrap_vcpkg(stage / 'vcpkg')
            (stage / 'vcpkg.sha256').write_text(vcpkg_digest(stage / 'vcpkg'), encoding='ascii')
            (stage / 'pins.json').write_text(json.dumps(pins), encoding='utf-8')
            stage.rename(inputs)
    hash_file = inputs / 'vcpkg.sha256'
    if not plain_path(hash_file):
        raise ValueError('vcpkg digest record cannot be a link')
    vcpkg_hash = hash_file.read_text(encoding='ascii')
    verify_inputs(inputs, pins, members, vcpkg_hash)
    return inputs, pins, members, vcpkg_hash


@contextmanager
def build_slot(workspace):
    """Reuse completed slots and leave abandoned compiler outputs in their own tree."""
    slots = sorted(int(p.name[6:]) for p in workspace.glob('cmake-*') if re.fullmatch(r'cmake-[1-9]\d*', p.name))
    current = workspace / f'cmake-{slots[-1] if slots else 1}'
    if current.exists() and (not current.is_dir() or not plain_path(current)):
        raise ValueError('invalid ToolkitProbe build output directory')
    if (current / '.in-progress').exists():
        current = workspace / f'cmake-{slots[-1] + 1}'
    current.mkdir(exist_ok=True)
    marker = current / '.in-progress'
    marker.touch(exist_ok=False)
    try:
        yield current
    except (OSError, ValueError, KeyError):
        marker.unlink()
        raise
    else:
        marker.unlink()
