"""Build provenance must be captured before compilation, and rejected on drift."""
import importlib.util
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_toolkit_probe_package import fixture, git


def module():
    path = Path(__file__).resolve().parents[1] / 'scripts/build_toolkit_probe.py'
    spec = importlib.util.spec_from_file_location('probe_build', path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_hidden_build_command_reports_child_diagnostics(capsys):
    m = module()
    command = [sys.executable, '-c',
               'import sys; print("configure output"); print("configure error", file=sys.stderr); sys.exit(7)']
    with pytest.raises(subprocess.CalledProcessError) as error:
        m.run_build_command(command)
    assert error.value.returncode == 7
    output = capsys.readouterr()
    assert 'configure output' in output.err
    assert 'configure error' in output.err
    assert output.out == ''


def test_source_snapshot_rejects_changed_file(tmp_path):
    m = module()
    root, sha, *_ = fixture(tmp_path)
    snapshot = m.source_snapshot(root)
    assert snapshot == sha
    (root / 'tools/toolkit-probe/README.md').write_text('edited after compiler started')
    import pytest
    with pytest.raises(ValueError, match='source'):
        m.verify_snapshot(root, snapshot)


def test_source_snapshot_rejects_new_commit(tmp_path):
    m = module()
    root, sha, *_ = fixture(tmp_path)
    (root / 'unrelated').write_text('new commit')
    git(root, 'add', '--', 'unrelated')
    git(root, 'commit', '-qm', 'concurrent commit')
    import pytest
    with pytest.raises(ValueError, match='commit'):
        m.verify_snapshot(root, sha)


def test_wrong_configured_source_is_refused(tmp_path):
    m = module()
    root, *_ = fixture(tmp_path)
    build = tmp_path / 'build'
    build.mkdir()
    (build / 'CMakeCache.txt').write_text('CMAKE_HOME_DIRECTORY:INTERNAL=C:/different/source\n')
    import pytest
    with pytest.raises(ValueError, match='configured'):
        m.verify_cache(root, build)


def test_install_fixture_excludes_native_build_products(tmp_path, monkeypatch):
    import conftest
    source = tmp_path / 'source'
    native = source / 'tools/toolkit-probe'
    (native / 'build').mkdir(parents=True)
    (native / 'build/rebuildable.bin').write_bytes(b'build cache')
    (native / 'README.md').write_text('shipping source')
    (source / 'examples/build').mkdir(parents=True)
    (source / 'examples/build/recipe.txt').write_text('keep unrelated source')
    monkeypatch.setattr(conftest, 'REPO', source)
    destination = tmp_path / 'copy'
    conftest.copy_repo(destination)
    assert not (destination / 'tools/toolkit-probe/build').exists()
    assert (destination / 'tools/toolkit-probe/README.md').exists()
    assert (destination / 'examples/build/recipe.txt').exists()


def _cache(tmp_path, root, **values):
    build = tmp_path / 'build'
    build.mkdir(exist_ok=True)
    base = {'CMAKE_HOME_DIRECTORY': (root / 'tools/toolkit-probe').as_posix(), 'COMMONLIB_PREBUILT': 'OFF',
            'PROBE_PLUGIN': 'ON', 'CMAKE_BUILD_TYPE': 'Release',
            'ENABLE_SKYRIM_SE': 'ON', 'ENABLE_SKYRIM_AE': 'ON', 'ENABLE_SKYRIM_VR': 'ON'}
    base.update(values)
    (build / 'CMakeCache.txt').write_text(''.join('%s:STRING=%s\n' % kv for kv in base.items()))
    return build


@pytest.mark.parametrize('values, reason', [
    ({'PROBE_PLUGIN': 'OFF'}, 'PROBE_PLUGIN'),
    ({'CMAKE_BUILD_TYPE': 'Debug'}, 'Release configuration'),
])
def test_receipt_requires_a_release_plugin_configuration(tmp_path, values, reason):
    root, *_ = fixture(tmp_path)
    build = _cache(tmp_path, root, **values)
    with pytest.raises(ValueError, match=reason):
        module().verify_cache(root, build)


def test_missing_ambiguous_or_out_of_tree_artifact_is_refused(tmp_path):
    build = tmp_path / 'build'
    build.mkdir()
    m = module()
    descriptor = build / 'ToolkitProbe.Release.path'
    with pytest.raises(ValueError, match='did not record'):
        m.probe_artifact(build)
    dll = build / 'ToolkitProbe.dll'
    descriptor.write_text(f"{dll}\n{build / 'other.dll'}\n", encoding='utf-8')
    with pytest.raises(ValueError, match='exactly one'):
        m.probe_artifact(build)
    descriptor.write_text(str(tmp_path / 'external.dll'), encoding='utf-8')
    with pytest.raises(ValueError, match='inside the build directory'):
        m.probe_artifact(build)


def _repository(root, files):
    root.mkdir()
    git(root, 'init', '-q')
    git(root, 'config', 'user.name', 'Fixture')
    git(root, 'config', 'user.email', 'fixture@example.invalid')
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    git(root, 'add', '--all')
    git(root, 'commit', '-qm', 'fixture')
    return root


def _build_fixture(tmp_path, monkeypatch, relative='ToolkitProbe.dll', ctest_failed=False,
                   on_build=None, submodule=False, tag_baseline=False):
    m = module()
    root, _, *_ = fixture(tmp_path)
    commonlib = _repository(tmp_path / 'commonlib', {'input.h': b'committed CommonLib\n'})
    if submodule:
        child = _repository(tmp_path / 'child', {'child.h': b'committed submodule\n'})
        git(commonlib, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(child), 'deps/child')
        git(commonlib, 'commit', '-qm', 'pinned submodule')
    upstream_vcpkg = _repository(tmp_path / 'upstream-vcpkg', {'.gitignore': b'/vcpkg\n/vcpkg.exe\n',
                                                             'scripts/buildsystems/vcpkg.cmake': b'fixture toolchain\n',
                                                             'versions/baseline.json': b'{"default": {}}\n'})
    git(upstream_vcpkg, 'commit', '--allow-empty', '-qm', 'shallow tip')
    git(upstream_vcpkg, 'tag', '-am', 'registry release', 'registry-release')
    baseline = git(upstream_vcpkg, 'rev-parse', 'registry-release' if tag_baseline else 'HEAD')
    (root / 'tools/toolkit-probe/vcpkg.json').write_text(json.dumps({'builtin-baseline': baseline}), encoding='utf-8')
    git(root, 'add', '--', 'tools/toolkit-probe/vcpkg.json')
    git(root, 'commit', '-qm', 'fixture manifest')
    vcpkg = tmp_path / 'vcpkg'
    git(tmp_path, 'clone', '--quiet', '--no-local', '--depth', '1', str(upstream_vcpkg), str(vcpkg))
    assert git(vcpkg, 'rev-parse', '--is-shallow-repository') == 'true'
    monkeypatch.setattr(m, 'COMMONLIB_COMMIT', git(commonlib, 'rev-parse', 'HEAD'))
    work = tmp_path / 'build'
    calls = []
    configured = {}
    real_run = subprocess.run

    def run(command, **kwargs):
        if command[-1:] == ['-disableMetrics']:
            name = 'vcpkg.exe' if sys.platform == 'win32' else 'vcpkg'
            (kwargs['cwd'] / name).write_bytes(b'fixture vcpkg')
        elif command[:2] == ['cmake', '-S']:
            build = Path(command[command.index('-B') + 1])
            values = dict(arg[2:].split('=', 1) for arg in command if arg.startswith('-D'))
            values['CMAKE_HOME_DIRECTORY'] = command[2]
            if relative != 'ToolkitProbe.dll':
                values.update(CMAKE_CONFIGURATION_TYPES='Debug;Release', CMAKE_BUILD_TYPE='')
            (build / 'CMakeCache.txt').write_text(''.join(f'{k}:STRING={v}\n' for k, v in values.items()))
            stale = build / 'Release/ToolkitProbe.dll'
            stale.parent.mkdir(exist_ok=True)
            stale.write_bytes(b'left over from a different build')
            dll = build / relative
            dll.parent.mkdir(parents=True, exist_ok=True)
            (build / 'ToolkitProbe.Release.path').write_text(f'{dll}\n', encoding='utf-8')
            configured[build] = values
        elif command[:2] == ['cmake', '--build']:
            calls.append(command)
            build = Path(command[2])
            dll = build / relative
            values = configured[build]
            data = on_build(values, root, commonlib) if on_build else b'current target'
            if not dll.exists():
                dll.write_bytes(data)
        elif command[0] == 'ctest':
            if ctest_failed:
                raise subprocess.CalledProcessError(1, command)
        elif command[:2] == ['cmake', '--version']:
            return subprocess.CompletedProcess(command, 0, stdout='cmake fixture version\n')
        else:
            return real_run(command, **kwargs)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(m, 'run_build_command', run)
    monkeypatch.setattr(sys.modules['toolkit_probe_inputs'], 'run_build_command', run)

    def invoke(receipt):
        return m.main(['--repo', str(root), '--build-dir', str(work), '--receipt', str(receipt),
                       '--commonlib', str(commonlib), '--vcpkg', str(vcpkg)])

    return m, work, calls, invoke


@pytest.mark.parametrize('relative', ['ToolkitProbe.dll', 'bin/Release/output.dll'])
@pytest.mark.parametrize('ctest_failed', [False, True])
def test_receipt_uses_configured_target_and_requires_tests(tmp_path, monkeypatch, relative, ctest_failed):
    _, work, calls, invoke = _build_fixture(tmp_path, monkeypatch, relative, ctest_failed)
    receipt = tmp_path / 'build-receipt.json'
    result = invoke(receipt)
    assert calls[0][-4:] == ['--target', 'ToolkitProbe', 'probe_logic_tests', 'probe_contract_tests']
    build = Path(calls[0][2])
    if ctest_failed:
        assert result == 2
        assert not receipt.exists()
    else:
        assert result == 0
        record = json.loads(receipt.read_text(encoding='utf-8'))
        assert work / record['dllPath'] == build / relative
        assert record['dllSha256'] == hashlib.sha256(b'current target').hexdigest()
        incremental = receipt.with_name('incremental.json')
        assert invoke(incremental) == 0
        assert json.loads(incremental.read_text(encoding='utf-8')) == record
    assert (build / 'Release/ToolkitProbe.dll').read_bytes() == b'left over from a different build'


def test_compiler_reads_committed_inputs_while_original_sources_change(tmp_path, monkeypatch):
    def change_originals(config, toolkit, commonlib):
        originals = [toolkit / 'tools/toolkit-probe/README.md', commonlib / 'input.h',
                     commonlib / 'deps/child/child.h']
        old = [p.read_bytes() for p in originals]
        try:
            for path in originals:
                path.write_bytes(b'concurrent working tree edit')
            dependency = Path(config['COMMONLIB_SOURCE_DIR'])
            snapshot = [Path(config['CMAKE_HOME_DIRECTORY']) / 'README.md', dependency / 'input.h',
                        dependency / 'deps/child/child.h']
            return b''.join(p.read_bytes() for p in snapshot)
        finally:
            for path, data in zip(originals, old):
                path.write_bytes(data)

    _, _, _, invoke = _build_fixture(tmp_path, monkeypatch, on_build=change_originals, submodule=True)
    receipt = tmp_path / 'build-receipt.json'
    assert invoke(receipt) == 0
    record = json.loads(receipt.read_text(encoding='utf-8'))
    assert record['dllSha256'] == hashlib.sha256(
        b'Test source only\ncommitted CommonLib\ncommitted submodule\n').hexdigest()


def test_persistent_change_refuses_receipt(tmp_path, monkeypatch):
    def change_original(config, toolkit, commonlib):
        (toolkit / 'tools/toolkit-probe/README.md').write_bytes(b'persistent edit')
        return b'compiled fixture'

    _, _, _, invoke = _build_fixture(tmp_path, monkeypatch, on_build=change_original)
    receipt = tmp_path / 'build-receipt.json'
    assert invoke(receipt) == 2
    assert not receipt.exists()


def test_unverified_existing_output_cannot_get_another_receipt(tmp_path, monkeypatch):
    _, work, calls, invoke = _build_fixture(tmp_path, monkeypatch)
    first = tmp_path / 'build-receipt.json'
    assert invoke(first) == 0
    record = json.loads(first.read_text(encoding='utf-8'))
    (work / record['dllPath']).write_bytes(b'a replacement without build evidence')
    fresh = tmp_path / 'new-receipt.json'
    assert invoke(fresh) == 2
    assert not fresh.exists()
    assert len(calls) == 1


def test_overlapping_writer_cannot_use_different_receipt(tmp_path, monkeypatch):
    m, work, calls, invoke = _build_fixture(tmp_path, monkeypatch)
    workspace = work / '.toolkitprobe'
    workspace.mkdir(parents=True)
    with m.exclusive(workspace / 'build.lock', wait=0):
        receipt = tmp_path / 'another-receipt.json'
        assert invoke(receipt) == 2
        assert not receipt.exists()
        assert not calls


def test_abandoned_build_is_not_reused(tmp_path, monkeypatch):
    _, _, calls, invoke = _build_fixture(tmp_path, monkeypatch)
    assert invoke(tmp_path / 'build-receipt.json') == 0
    old = Path(calls[-1][2])
    (old / '.in-progress').touch()
    assert invoke(tmp_path / 'recovered.json') == 0
    assert Path(calls[-1][2]) != old
    assert (old / '.in-progress').is_file()


def test_a_prebuilt_commonlib_build_is_refused(tmp_path):
    import pytest
    m = module()
    root, *_ = fixture(tmp_path)
    m.verify_cache(root, _cache(tmp_path, root))               # the control: a source build is accepted
    with pytest.raises(ValueError, match='PREBUILT'):
        m.verify_cache(root, _cache(tmp_path, root, COMMONLIB_PREBUILT='ON'))


def test_a_build_missing_a_runtime_is_refused(tmp_path):
    import pytest
    m = module()
    root, *_ = fixture(tmp_path)
    with pytest.raises(ValueError, match='SE, AE and VR'):
        m.verify_cache(root, _cache(tmp_path, root, ENABLE_SKYRIM_AE='OFF'))


def test_uncommitted_source_inputs_are_refused_before_building(tmp_path):
    import pytest
    m = module()
    root, *_ = fixture(tmp_path)
    (root / 'tools/toolkit-probe/README.md').write_text('edited, not committed')
    with pytest.raises(ValueError, match='uncommitted'):
        m.source_snapshot(root)


def test_the_receipt_names_the_vcpkg_checkout_actually_used(tmp_path, monkeypatch):
    _, work, _, invoke = _build_fixture(tmp_path, monkeypatch)
    receipt = tmp_path / 'build-receipt.json'
    assert invoke(receipt) == 0
    stage = work / '.toolkitprobe/inputs/vcpkg'
    record = json.loads(receipt.read_text(encoding='utf-8'))
    assert record['dependencies']['vcpkgCommit'] == git(stage, 'rev-parse', 'HEAD')
    assert record['dependencies']['vcpkgBaseline'] == git(stage, 'rev-parse', 'HEAD')
    assert record['dependencies']['vcpkgExeSha256'] == hashlib.sha256(b'fixture vcpkg').hexdigest()
    (stage / ('vcpkg.exe' if sys.platform == 'win32' else 'vcpkg')).write_bytes(b'changed vcpkg')
    next_receipt = tmp_path / 'second-receipt.json'
    assert invoke(next_receipt) == 2
    assert not next_receipt.exists()


def test_tag_object_cannot_be_used_as_a_vcpkg_baseline(tmp_path, monkeypatch, capsys):
    _, _, calls, invoke = _build_fixture(tmp_path, monkeypatch, tag_baseline=True)
    receipt = tmp_path / 'build-receipt.json'
    assert invoke(receipt) == 2
    assert 'the vcpkg baseline must identify a Git commit' in capsys.readouterr().err
    assert not calls and not receipt.exists()
