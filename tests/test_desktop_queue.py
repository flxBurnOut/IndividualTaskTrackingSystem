from types import SimpleNamespace

import pytest

from management import desktop_queue as queue
from management import codex_workspace
from management.desktop_gateway import DesktopGateway
from management.codex_ipc import DesktopPipeMissing, IpcIdentityError
from management.desktop_seed import DesktopSeedError, PlainAppServer


THREAD = '00000000-0000-4000-8000-000000000010'


def test_missing_old_endpoint_selects_verified_queue_without_activation(tmp_path, monkeypatch):
    core = SimpleNamespace(root=tmp_path, query=lambda name: {'ai': {'enabled': True, 'execution_mode': 'desktop_shared'}})
    gateway = DesktopGateway(core, project_ready=lambda: True)
    monkeypatch.setattr(gateway, '_start_worker', lambda: None)
    missing = DesktopPipeMissing('ipc_disconnected', 'missing')
    missing.installation = SimpleNamespace(version='future')
    def absent(**kwargs): raise missing
    monkeypatch.setattr(gateway, '_attach', absent)
    monkeypatch.setattr('management.codex_project.project_binding', lambda w: {'project_id': 'same'})
    calls = []
    monkeypatch.setattr(queue, 'probe', lambda inst, w, binding: calls.append(binding['project_id']))
    monkeypatch.setattr('management.desktop_gateway.activate_codex', lambda: pytest.fail('passive status launched app'))
    status = gateway.status()
    assert status['ready'] and status['queue_ready'] and not status['desktop_ready']
    assert gateway.status()['transport'] == queue.TRANSPORT and calls == ['same']
    assert gateway.connect()['ready'] and calls == ['same', 'same']
    def mismatch(**kwargs): raise IpcIdentityError('bad_peer', 'different app')
    monkeypatch.setattr(gateway, '_attach', mismatch)
    assert gateway.status(force=True)['code'] == 'bad_peer' and len(calls) == 2
    assert not gateway.status()['ready']
    gateway.close()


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
