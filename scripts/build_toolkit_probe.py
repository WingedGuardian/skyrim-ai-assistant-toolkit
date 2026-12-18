#!/usr/bin/env python3
"""Build ToolkitProbe from pinned snapshots and write a receipt for the Release DLL."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPT_DIR), str(SCRIPT_DIR.parent / 'tools')]

from modding_harness.durable import atomic_json
from modding_harness.locking import exclusive
from toolkit_probe_inputs import NO_WINDOW, build_slot, plain_path, prepare_inputs, revision, verify_inputs

COMMONLIB_COMMIT = 'f82241e5daabfaadace7706bea14a202a7916e9c'
INPUTS = ['tools/toolkit-probe', 'LICENSE', 'scripts/build_toolkit_probe.py', 'scripts/package_toolkit_probe.py',
          'scripts/toolkit_probe_inputs.py']
CONFIGURATION = 'Release'


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True, timeout=60,
                                   creationflags=NO_WINDOW).strip()


def source_snapshot(root):
    if git(root, 'status', '--porcelain', '--untracked-files=all', '--', *INPUTS):
        raise ValueError('source inputs are uncommitted; commit before a provenance build')
    return git(root, 'rev-parse', 'HEAD')


def verify_snapshot(root, before):
    if source_snapshot(root) != before:
        raise ValueError('source commit changed during build; no receipt written')


def cache_values(build):
    values = {}
    for line in (build / 'CMakeCache.txt').read_text(encoding='utf-8').splitlines():
        m = re.match(r'^([^/#][^:]*):[^=]+=(.*)$', line)
        if m:
            values[m[1]] = m[2]
    return values


def verify_cache(root, build):
    values = cache_values(build)
    if Path(values.get('CMAKE_HOME_DIRECTORY', '')).resolve() != (root / 'tools/toolkit-probe').resolve():
        raise ValueError('build tree is configured for a different source directory')
    if values.get('COMMONLIB_PREBUILT', '').upper() not in ('OFF', 'FALSE', '0'):
        raise ValueError('source qualification requires COMMONLIB_PREBUILT=OFF')
    for runtime in ('SE', 'AE', 'VR'):
        if values.get('ENABLE_SKYRIM_' + runtime, '').upper() not in ('ON', 'TRUE', '1'):
            raise ValueError('configured build must support SE, AE and VR')
    if values.get('PROBE_PLUGIN', '').upper() not in ('ON', 'TRUE', '1'):
        raise ValueError('a plugin receipt requires PROBE_PLUGIN=ON')
    configs = values.get('CMAKE_CONFIGURATION_TYPES') or values.get('CMAKE_BUILD_TYPE', '')
    if CONFIGURATION not in configs.split(';'):
        raise ValueError('configure the build with a Release configuration')
    return values


def probe_artifact(build):
    """Resolve the primary plugin artifact recorded by CMake for this configuration."""
    build = build.resolve()
    descriptor = build / f'ToolkitProbe.{CONFIGURATION}.path'
    try:
        paths = descriptor.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError as exc:
        raise ValueError('CMake did not record a Release ToolkitProbe artifact; reconfigure the build') from exc
    if len(paths) != 1 or not Path(paths[0]).is_absolute():
        raise ValueError('CMake must record exactly one absolute ToolkitProbe artifact path')
    artifact = Path(paths[0]).resolve()
    if not artifact.is_relative_to(build) or artifact.suffix.lower() != '.dll':
        raise ValueError('the ToolkitProbe artifact must be a DLL inside the build directory')
    return artifact


def configure(args, inputs, build):
    toolkit = inputs / 'toolkit'
    commonlib = inputs / 'commonlib'
    toolchain = inputs / 'vcpkg/scripts/buildsystems/vcpkg.cmake'
    command = [args.cmake, '-S', str(toolkit / 'tools/toolkit-probe'), '-B', str(build),
               f'-DCMAKE_BUILD_TYPE={CONFIGURATION}', '-DPROBE_PLUGIN=ON',
               f'-DCOMMONLIB_SOURCE_DIR={commonlib}', '-DCOMMONLIB_PREBUILT=OFF',
               f'-DCMAKE_TOOLCHAIN_FILE={toolchain}', '-DVCPKG_TARGET_TRIPLET=x64-windows-static-md',
               f'-DVCPKG_INSTALLED_DIR={build / "vcpkg_installed"}',
               '-DENABLE_SKYRIM_SE=ON', '-DENABLE_SKYRIM_AE=ON', '-DENABLE_SKYRIM_VR=ON', '-DBUILD_TESTS=OFF']
    if args.generator:
        command += ['-G', args.generator]
    if args.platform:
        command += ['-A', args.platform]
    subprocess.run(command, check=True, creationflags=NO_WINDOW)
    config = verify_cache(toolkit, build)
    if (Path(config['COMMONLIB_SOURCE_DIR']).resolve() != commonlib
            or Path(config['CMAKE_TOOLCHAIN_FILE']).resolve() != toolchain):
        raise ValueError('CMake did not use the pinned dependency snapshots')
    return config


def verify_previous_artifact(build, dll):
    if not dll.exists():
        return
    stamp = build / 'qualified-artifact.json'
    expected = {'path': dll.relative_to(build).as_posix(),
                'sha256': hashlib.sha256(dll.read_bytes()).hexdigest()}
    if not stamp.is_file() or json.loads(stamp.read_text(encoding='utf-8')) != expected:
        raise ValueError('the existing ToolkitProbe DLL has no matching build record; use a new build directory')


def qualified_build(args, workspace):
    sha = source_snapshot(args.repo)
    if revision(args.commonlib) != COMMONLIB_COMMIT:
        raise ValueError('CommonLib source differs from the pinned build input')
    if args.receipt.exists():
        raise ValueError('receipt already exists; use a new receipt path')
    inputs, pins, members, vcpkg_hash = prepare_inputs(workspace, args.repo, sha, args.commonlib, COMMONLIB_COMMIT,
                                                       args.vcpkg, revision(args.vcpkg))
    with build_slot(workspace) as build:
        config = configure(args, inputs, build)
        dll = probe_artifact(build)
        verify_previous_artifact(build, dll)
        subprocess.run([args.cmake, '--build', str(build), '--config', CONFIGURATION, '--parallel', '3',
                        '--target', 'ToolkitProbe', 'probe_logic_tests', 'probe_contract_tests'],
                       check=True, creationflags=NO_WINDOW)
        ctest = str(Path(args.cmake).with_name('ctest.exe' if sys.platform == 'win32' else 'ctest')) if Path(args.cmake).is_absolute() else 'ctest'
        subprocess.run([ctest, '--test-dir', str(build), '-C', CONFIGURATION,
                        '--output-on-failure', '--no-tests=error'], check=True, creationflags=NO_WINDOW)
        verify_snapshot(args.repo, sha)
        verify_inputs(inputs, pins, members, vcpkg_hash)
        if probe_artifact(build) != dll or not dll.is_file():
            raise ValueError('the configured ToolkitProbe artifact is missing or changed path during build')
        dll_hash = hashlib.sha256(dll.read_bytes()).hexdigest()
        staged_stamp = build / 'qualified-artifact.new.json'
        atomic_json(staged_stamp, {'path': dll.relative_to(build).as_posix(), 'sha256': dll_hash})
        staged_stamp.replace(build / 'qualified-artifact.json')

    manifest = json.loads(members['tools/toolkit-probe/vcpkg.json'])
    versions = []
    for info in (build / 'CMakeFiles').glob('*/CMakeCXXCompiler.cmake'):
        versions.extend(re.findall(r'set\(CMAKE_CXX_COMPILER_VERSION "([^"]+)"\)', info.read_text()))
    record = {'schemaVersion': 1, 'sourceCommit': sha,
              'dllSha256': dll_hash, 'dllPath': dll.relative_to(args.build_dir).as_posix(),
              'dependencies': {'commonlibCommit': pins['commonlib'], 'vcpkgBaseline': manifest['builtin-baseline'],
                               'vcpkgCommit': pins['vcpkg'], 'vcpkgExeSha256': vcpkg_hash},
              'toolchain': {'cmake': subprocess.check_output([args.cmake, '--version'], text=True,
                                                            creationflags=NO_WINDOW).splitlines()[0],
                            'compilerVersion': sorted(set(versions)), 'configuration': CONFIGURATION,
                            'runtimes': ['SE', 'AE', 'VR'], 'generator': config.get('CMAKE_GENERATOR', 'not recorded'),
                            'triplet': config.get('VCPKG_TARGET_TRIPLET', 'not recorded'),
                            'msvcRuntime': config.get('CMAKE_MSVC_RUNTIME_LIBRARY', 'CMake default')}}
    atomic_json(args.receipt, record)
    print(json.dumps({'dll': str(dll), 'receipt': str(args.receipt), 'sourceCommit': sha}))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--build-dir', type=Path, required=True)
    p.add_argument('--receipt', type=Path, required=True)
    p.add_argument('--commonlib', type=Path, required=True, help='local CommonLib repository with submodules')
    p.add_argument('--vcpkg', type=Path, required=True, help='local vcpkg repository for the selected toolchain')
    p.add_argument('--generator', help='CMake generator, for example Ninja')
    p.add_argument('--platform', help='CMake generator platform, for example x64 for Visual Studio')
    p.add_argument('--cmake', default='cmake')
    args = p.parse_args(argv)
    try:
        args.build_dir = args.build_dir.resolve()
        args.repo = args.repo.resolve(strict=True)
        args.commonlib = args.commonlib.resolve(strict=True)
        args.vcpkg = args.vcpkg.resolve(strict=True)
        workspace = args.build_dir / '.toolkitprobe'
        if any(p.is_relative_to(workspace) for p in (args.repo, args.commonlib, args.vcpkg)):
            raise ValueError('source repositories must be outside the managed build workspace')
        if args.receipt.resolve().is_relative_to(workspace):
            raise ValueError('receipt must be outside the managed input and CMake directories')
        workspace.mkdir(parents=True, exist_ok=True)
        if not plain_path(workspace):
            raise ValueError('build workspace cannot be a link')
        with exclusive(workspace / 'build.lock', wait=0):
            qualified_build(args, workspace)
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print('ToolkitProbe build refused: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
