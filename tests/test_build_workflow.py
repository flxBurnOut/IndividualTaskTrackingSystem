"""Generated outputs must remain bounded and must never reach business data."""
from pathlib import Path
import json
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packaging'))
import workflow
import maintenance
import check


def test_cleanup_cannot_delete_parent_or_escape_it(tmp_path):
    work = tmp_path / 'generated'
    work.mkdir()
    other = tmp_path / 'business.txt'
    other.write_text('keep')
    for target in (work, other, work / '..' / 'business.txt'):
        with pytest.raises(ValueError):
            workflow.remove_generated(target, work)
    assert other.read_text() == 'keep' and work.is_dir()


def test_owned_fixture_is_reclaimed_even_when_test_fails(tmp_path):
    with pytest.raises(RuntimeError, match='test failed'):
        with workflow.TestRun('synthetic', root=tmp_path) as run:
            run.prepare()
            (run.work / 'database.sqlite3').write_bytes(b'synthetic database')
            raise RuntimeError('test failed')
    assert not run.work.exists()
    assert (run.folder / 'run.lock').exists()


def test_test_run_reclaims_detached_child_only_in_its_workspace(tmp_path):
    with workflow.TestRun('child', root=tmp_path) as run:
        run.prepare()
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', str(run.work)],
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
    assert child.wait(timeout=5) is not None
    assert not run.work.exists()


def test_unknown_existing_workspace_is_preserved(tmp_path):
    run = workflow.TestRun('existing', root=tmp_path)
    run.work.mkdir(parents=True)
    sentinel = run.work / 'personal.txt'
    sentinel.write_text('keep')
    with pytest.raises(FileNotFoundError):
        with run:
            run.prepare()
    assert sentinel.read_text() == 'keep'


def test_active_process_blocks_generated_cleanup(tmp_path, monkeypatch):
    path = tmp_path / 'work'
    path.mkdir()
    monkeypatch.setattr(workflow, 'scoped_processes', lambda *a, **kw: [{'pid': 123}])
    with pytest.raises(RuntimeError, match='123'):
        workflow.remove_generated(path, tmp_path)
    assert path.exists()


def test_identical_pass_is_reused_but_changed_inputs_and_failures_rerun(tmp_path, monkeypatch):
    tests = tmp_path / 'tests'
    tests.mkdir()
    (tests / 'test_example.py').write_text('')
    monkeypatch.setattr(check, 'ROOT', tmp_path)
    signature = ['one']
    monkeypatch.setattr(check, 'fingerprint', lambda *args: signature[0])
    calls = []
    codes = [0, 1, 0]
    def execute(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=codes[len(calls) - 1])
    monkeypatch.setattr(check.subprocess, 'run', execute)
    args = ['focused', 'tests/test_example.py']
    assert check.main(args) == check.main(args) == 0
    assert len(calls) == 1
    signature[0] = 'changed'
    assert check.main(args) == 1
    assert check.main(args) == 0 and len(calls) == 3
    folder = tmp_path / '.build/checks/focused'
    assert not (folder / 'work').exists()
    assert json.loads((folder / 'failure.json').read_text())['passed'] is False
    assert json.loads((folder / 'latest.json').read_text())['passed'] is True



def test_parallel_pytest_isolates_each_group_and_reports_failure(tmp_path):
    import io, os
    from parallel_checks import allocate, evidence, execute
    tests=tmp_path/'tests'
    tests.mkdir()
    selections=[]
    for index in range(3):
        path=tests/f'test_sample_{index}.py'
        path.write_text("import os, tempfile\nfrom pathlib import Path\ndef test_space(tmp_path,request):\n"
                        "    folder=Path(os.environ['PERSONAL_MANAGEMENT_CHECK_REPORT_DIR'])\n"
                        "    (folder/'seen').write_text(str(tmp_path)+'\\n'+tempfile.gettempdir()+'\\n'+str(request.config.cache._cachedir))\n"
                        f"    assert {index} != 2\n")
        selections.append(path.relative_to(tmp_path).as_posix())
    groups=allocate(selections,2,{})
    assert sorted(sum(groups,[]))==selections
    with workflow.TestRun('parallel',root=tmp_path) as run:
        run.prepare()
        output=io.StringIO()
        codes, records=execute(tmp_path,run,[],2,dict(os.environ),output,{})
        assert sorted(codes)==[0,0,1] and len(records)==3, output.getvalue()
        outputs=[path.read_text().splitlines() for path in run.folder.glob('parallel-reports/worker-*/seen')]
        for column in zip(*outputs,strict=True):
            assert len(set(column))==3 and all(Path(item).is_relative_to(run.work) for item in column)
        assert check.test_counts(run.folder)=={'tests':3,'failures':1,'errors':0,'skipped':0}
        assert evidence(run.folder)[0]['cases']==3
    assert not run.work.exists()


def test_stdlib_and_child_tempfiles_are_owned_and_reclaimed(tmp_path, monkeypatch):
    (tmp_path / 'tests').mkdir()
    (tmp_path / 'tests/test_example.py').write_text('')
    monkeypatch.setattr(check, 'ROOT', tmp_path)
    monkeypatch.setattr(check, 'fingerprint', lambda *a: 'synthetic-temp-environment')
    script = ('from pathlib import Path; import sys,tempfile; '
              'root=Path(sys.argv[1]); '
              'assert Path(tempfile.gettempdir()).is_relative_to(root); '
              'space=tempfile.TemporaryDirectory(); '
              'assert Path(space.name).is_relative_to(root); '
              'Path(space.name,"synthetic.txt").write_text("fixture"); space.cleanup()')
    monkeypatch.setattr(check, 'commands', lambda profile, paths, run: [
        [sys.executable, '-X', 'utf8', '-c', script, str(run.work)]])
    assert check.main(['focused', 'tests/test_example.py', '--force']) == 0
    assert not (tmp_path / '.build/checks/focused/work').exists()


def test_prune_preserves_business_data_and_upgrade_backups(tmp_path):
    fixture = tmp_path / '.build/old-pytest/test_example0'
    fixture.mkdir(parents=True)
    (fixture / 'synthetic.bin').write_bytes(b'123')
    backup = tmp_path / '.build/pre-v110-update-keep'
    backup.mkdir()
    (backup / 'database.sqlite3').write_bytes(b'backup')
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'database.sqlite3').write_bytes(b'personal')
    preview = maintenance.prune(False, tmp_path)
    plan = tmp_path / '.build/reports/maintenance/preview.json'
    workflow.write_json(plan, preview)
    result = maintenance.prune(True, tmp_path, plan=plan)
    assert result['freed_bytes'] == 3 and not fixture.parent.exists()
    assert (backup / 'database.sqlite3').read_bytes() == b'backup'
    assert (data / 'database.sqlite3').read_bytes() == b'personal'


def test_bulk_cleanup_requires_plan_and_rejects_protected_paths(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    sentinel = data / 'record.txt'
    sentinel.write_text('personal')
    with pytest.raises(ValueError, match='reviewed'):
        maintenance.prune(True, tmp_path)
    plan = tmp_path / '.build/reports/maintenance/unsafe.json'
    workflow.write_json(plan, {'directories': ['data']})
    with pytest.raises(ValueError, match='protected'):
        maintenance.prune(True, tmp_path, plan=plan)
    assert sentinel.read_text() == 'personal'


def test_p0_history_preserves_rollback_and_checks_preview_contents(tmp_path):
    keep=tmp_path/'release'/'PersonalManagement-1.4.2';keep.mkdir(parents=True)
    old=tmp_path/'release'/'PersonalManagement-1.4.1';old.mkdir()
    item=old/'fixture.txt';item.write_text('one','utf-8')
    protected=tmp_path/'data-previous-20260923';protected.mkdir()
    plan=tmp_path/'.build'/'reports'/'maintenance'/'history.json'
    preview=maintenance.prune(False,tmp_path,scope='p0-history')
    assert preview['directories']==[str(old.relative_to(tmp_path))]
    workflow.write_json(plan,preview)
    item.write_text('changed','utf-8')
    with pytest.raises(ValueError,match='changed'):
        maintenance.prune(True,tmp_path,scope='p0-history',plan=plan)
    assert item.exists() and keep.exists() and protected.exists()


@pytest.mark.parametrize('active', [False, True])
def test_organize_groups_assets_and_preserves_active_runtime_path(tmp_path, monkeypatch, active):
    folder = workflow.version_directory('1.2.3', tmp_path)
    folder.mkdir(parents=True)
    runtime = folder / 'PersonalManagement.exe'
    runtime.write_bytes(b'program')
    installer = folder.parent / 'PersonalManagement-1.2.3-Setup-x64.exe'
    installer.write_bytes(b'installer')
    receipt = tmp_path / '.build/installer-1.2.3.json'
    workflow.write_json(receipt, {'version': '1.2.3', 'installer_sha256': workflow.digest(installer),
        'files': [{'path': runtime.name, 'sha256': workflow.digest(runtime)}]})
    monkeypatch.setattr(maintenance, 'scoped_processes', lambda path: [{'pid': 1}] if active else [])
    result = maintenance.organize(True, tmp_path)
    assert result['versions'][0]['active_runtime_kept'] is active
    expected = runtime if active else folder / 'app' / runtime.name
    assert expected.read_bytes() == b'program'
    assert (folder / installer.name).read_bytes() == b'installer'
    assert not installer.exists() and (folder / 'SHA256SUMS.txt').is_file()
    assert workflow.runtime_directory('1.2.3', tmp_path) == expected.parent


def test_running_job_prevents_legacy_service_stop(tmp_path):
    with sqlite3.connect(tmp_path / 'database.sqlite3') as db:
        db.execute('create table jobs (status text)')
        db.execute('create table io_operations (status text)')
        db.execute("insert into jobs values ('running')")
    with pytest.raises(RuntimeError, match='still active'):
        maintenance.assert_idle(tmp_path)



def test_upgrade_profile_selects_and_fingerprints_current_release(tmp_path, monkeypatch):
    package = tmp_path / 'release' / 'app'
    package.mkdir(parents=True)
    (package / 'PersonalManagementService.exe').write_bytes(b'synthetic executable')
    (tmp_path / 'pyproject.toml').write_text('[project]\nname="synthetic"\n')
    monkeypatch.setattr(check, 'ROOT', tmp_path)
    monkeypatch.setattr(check, 'runtime_directory', lambda version: package)
    run = SimpleNamespace(work=tmp_path / 'work', folder=tmp_path / 'report')
    old = check.commands('upgrade', [], run, '1.0.2')[0]
    current = check.commands('upgrade', [], run, '1.3.4')[0]
    assert current[current.index('--old-version')+1] == '1.3.4'
    assert old[old.index('--old-version')+1] == '1.0.2'
    assert check.fingerprint('upgrade', [], '1.0.2') != check.fingerprint('upgrade', [], '1.3.4')


@pytest.mark.parametrize('args', [['focused', '--from-version', '1.3.4'],
                                  ['upgrade', '--from-version', '../data']])
def test_upgrade_baseline_option_rejects_wrong_scope(args):
    with pytest.raises(SystemExit):
        check.main(args)


def test_upgrade_seed_requests_identify_the_selected_old_release(monkeypatch):
    import upgrade_smoke
    from management.runtime_contract import VERSION_HEADER, CHANNEL_HEADER
    from io import BytesIO
    owner = upgrade_smoke.OwnedService.__new__(upgrade_smoke.OwnedService)
    owner.request_version = '1.3.4'
    owner.runtime = lambda: {'port': 12345, 'token': 'synthetic'}
    requests = []
    class Opener:
        def open(self, request, timeout):
            requests.append({key.lower():value for key,value in request.header_items()})
            return BytesIO(b'{}')
    monkeypatch.setattr(upgrade_smoke.urllib.request, 'build_opener', lambda *a: Opener())
    owner.request('query', 'settings')
    assert requests[-1][VERSION_HEADER.lower()] == '1.3.4'
    assert requests[-1][CHANNEL_HEADER.lower()] == 'stable'
    owner.request('query', 'state', current=True)
    assert requests[-1][VERSION_HEADER.lower()] == upgrade_smoke.__version__
