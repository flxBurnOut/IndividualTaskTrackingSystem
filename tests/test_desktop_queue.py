from types import SimpleNamespace

import pytest

from management import desktop_queue as queue
from management import codex_workspace
from management.desktop_gateway import DesktopGateway
from management.desktop_seed import DesktopSeedError, PlainAppServer


THREAD = '00000000-0000-4000-8000-000000000010'


def test_default_queue_reports_individual_abilities_without_legacy_or_activation(tmp_path, monkeypatch):
    import time
    core = SimpleNamespace(root=tmp_path, query=lambda name: {'ai': {'enabled': True, 'execution_mode': 'desktop_shared'}})
    gateway = DesktopGateway(core, project_ready=lambda: True)
    registration = SimpleNamespace(version='future', executable='synthetic.exe')
    monkeypatch.setattr('management.desktop_gateway.cached_registration', lambda **kw: registration)
    monkeypatch.setattr('management.desktop_gateway.desktop_running', lambda inst: False)
    monkeypatch.setattr('management.codex_project.project_binding', lambda w: {'project_id': 'same'})
    calls = []
    abilities = {'read_progress': True, 'send_message': True, 'withdraw_queued': False, 'stop_started': False}
    def probe(inst, workspace, binding):
        calls.append(binding['project_id'])
        return dict(abilities)
    monkeypatch.setattr(queue, 'probe', probe)
    monkeypatch.setattr('management.codex_installation.activate_codex', lambda: pytest.fail('passive status launched app'))
    status = gateway.status()
    assert status['ready'] and status['queue_ready'] and status['desktop_open'] is False
    assert status['capabilities'] == abilities and status['mcp_ready'] is None
    core.last_mcp_observation = (time.monotonic(), 'now')
    cached = gateway.status()
    assert cached['mcp_ready'] and calls == ['same']
    assert cached['checked_at'] == status['checked_at']
    abilities['send_message'] = False
    status = gateway.status(force=True)
    assert not status['ready'] and status['capabilities']['read_progress']
    assert calls == ['same', 'same']
    gateway.close()


def test_waiting_history_only_scans_new_and_unseen_pages(tmp_path, monkeypatch):
    session = queue.QueueSession(tmp_path, THREAD)
    pages = {None: {'data':[{'id':'head','items':[]}],'nextCursor':'p2'},
             'p2': {'data':[{'id':'old','items':[]}],'nextCursor':None}}
    calls = []
    def lookup(method, params):
        calls.append(params.get('cursor'))
        return pages[params.get('cursor')]
    monkeypatch.setattr(session,'request',lookup)
    assert session.find_turn('mine') is None and calls == [None, 'p2']
    calls.clear()
    assert session.find_turn('mine') is None and calls == [None]
    pages[None]['data'].insert(0,{'id':'new','items':[{'type':'userMessage','clientId':'mine'}]})
    assert session.find_turn('mine')['id']=='new'


def test_installation_discovery_is_cached_for_idle_checks(monkeypatch):
    from management import codex_installation as installation
    calls = []
    package = object()
    monkeypatch.setattr(installation, '_registration_cache', None)
    monkeypatch.setattr(installation,'discover_codex',lambda: calls.append(True) or package)
    for _ in range(6):
        assert installation.cached_registration() is package
    assert calls == [True]
    assert installation.cached_registration(force=True) is package and len(calls)==2


def test_actual_queue_message_shapes_and_paginated_identity(tmp_path, monkeypatch):
    api = queue.QueueSession(tmp_path, THREAD)
    monkeypatch.setattr(api, 'read_thread', lambda *a, **kw: {'thread': {'id': THREAD, 'cwd': str(tmp_path)}})
    monkeypatch.setattr(PlainAppServer, '_ensure_started', lambda self: None)
    calls = []
    def exchange(method, params):
        calls.append((method, params.copy()))
        assert params['threadId'] == THREAD
        if method == 'thread/queue/list':
            return {'data': [{'id': 'first', 'clientUserMessageId': 'unrelated'},
                             {'id': 'owned', 'clientUserMessageId': 'ours'}]}
        if method == queue.ADD:
            return {'queuedSubmission': {'id': 'owned', 'clientUserMessageId': params['clientUserMessageId']}}
        if method == 'thread/queue/delete':
            assert params['queuedSubmissionId'] == 'owned'
            return {'deleted': True}
        assert method == 'thread/turns/list' and params['itemsView'] == 'full'
        if 'cursor' not in params:
            return {'data': [{'id': 'another', 'items': [{'type': 'userMessage', 'clientId': 'unrelated'}]}], 'nextCursor': 'next'}
        return {'data': [{'id': 'target', 'items': [{'type': 'userMessage', 'clientId': 'ours'}]}]}
    monkeypatch.setattr(api, '_exchange', exchange)
    with api:
        api.enqueue('ours', [{'type': 'text', 'text': 'test', 'text_elements': []}])
        assert api.find_turn('ours')['id'] == 'target'
        assert api.withdraw('ours')
    assert sum(m == queue.ADD for m, _ in calls) == 1


def test_queue_rejects_other_workspace_and_unverifiable_receipt(tmp_path, monkeypatch):
    api = queue.QueueSession(tmp_path, THREAD)
    monkeypatch.setattr(PlainAppServer, '_ensure_started', lambda self: None)
    monkeypatch.setattr(api, 'read_thread', lambda *a, **kw: {'thread': {'id': THREAD, 'cwd': str(tmp_path / 'other')}})
    with pytest.raises(DesktopSeedError) as error:
        with api: pass
    assert error.value.code == 'desktop_queue_wrong_thread'
    monkeypatch.setattr(api, '_exchange', lambda *a, **kw: {'queuedSubmission': {'id': 'abc', 'clientUserMessageId': 'other'}})
    with pytest.raises(DesktopSeedError) as error:
        api.enqueue('ours', [])
    assert error.value.outcome_unknown


def test_codex_added_root_keys_survive_a_managed_service_upgrade(tmp_path):
    connection = codex_workspace.mcp_config(tmp_path)
    original = codex_workspace._configuration('', connection)
    extra = 'model_reasoning_summary = "detailed"\n'
    modified = original.replace('[mcp_servers.personal_management]', extra + '[mcp_servers.personal_management]', 1)
    upgraded = connection.replace('tool_timeout_sec = 300', 'tool_timeout_sec = 301')
    result = codex_workspace._configuration(modified, upgraded)
    assert result.startswith(extra) and codex_workspace._configuration(result, upgraded) == result
    assert codex_workspace._parse_config(result)['mcp_servers']['personal_management']['tool_timeout_sec'] == 301
    with pytest.raises(codex_workspace.WorkspaceError, match='修改'):
        codex_workspace._configuration(modified.replace('tool_timeout_sec = 300', 'tool_timeout_sec = 5'), upgraded)

def test_legacy_and_current_job_ownership_match_sql_without_changing_delivery(tmp_path):
    import json
    from management.storage import Store, now
    from management.desktop_jobs import is_managed
    store=Store(tmp_path/'data')
    cases=[({},False),({'desktop_transport':'native_ipc_v1'},True),
           ({'desktop_managed':True,'desktop_delivery':'app_server_queue'},True),
           ({'desktop_managed':False,'desktop_transport':'native_ipc_v1'},False)]
    with store.connect() as c:
        for index,(value,expected) in enumerate(cases):
            identifier=str(index)
            c.execute("INSERT INTO jobs(id,kind,status,input,epoch,snapshot_revision,created_at,updated_at) VALUES (?,'ai','queued',?,'epoch',0,?,?)",
                      (identifier,json.dumps(value),now(),now()))
            assert is_managed(value) is expected
            assert bool(c.execute('SELECT 1 FROM desktop_managed_jobs WHERE id=?',(identifier,)).fetchone()) is expected
