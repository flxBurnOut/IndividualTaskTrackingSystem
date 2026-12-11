"""Real Store/Publisher with a synthetic desktop owner; no model or user data."""
import json
import threading
import time
import uuid

import pytest

from management import native_desktop as native
from management import session_coordinator
from management.core import Core
from management.ai import AIError
from test_conversation_progress_v12 import claimed, command

THREAD = '00000000-0000-4000-8000-000000000010'
TURN = '00000000-0000-4000-8000-000000000020'


@pytest.mark.parametrize('stage', [0, 1])
def test_native_text_input_is_safe_for_desktop_message_projection(tmp_path, stage):
    # Unlike app-server deserialization, the desktop's optimistic message and
    # bookmark projections read input.text_elements.length without a default.
    image = tmp_path / 'fixture.png'
    image.write_bytes(b'fixture')
    value = {'prompt': 'Original request', 'context_operation_id': 'original-context',
             'local_images': [str(image)]}
    job = {'epoch': 'fixture-epoch', 'id': 'fixture-job'}
    payload = native._payload(THREAD, value, tmp_path, None, job, stage)
    request = payload['turnStart']['request']
    text, attachment = request['input']
    assert text['type'] == 'text' and text['text_elements'] == []
    assert attachment == {'type': 'localImage', 'path': str(image)}
    assert (text['text'] == value['prompt']) is (stage == 0)
    if stage:
        assert value['context_operation_id'] in text['text']
    assert request['clientUserMessageId'] == native._payload(
        THREAD, value, tmp_path, None, job, stage)['turnStart']['request']['clientUserMessageId']


class Reader:
    status = 'completed'
    def __init__(self, *args, **kwargs): self.closed = False
    def __enter__(self): return self
    def request(self, method, params):
        assert method in {'thread/turns/list', 'thread/read'}
        return {'data': [{'id': TURN, 'status': self.status, 'completedAt': 1}], 'nextCursor': None}
    def close(self): self.closed = True


class Gateway:
    def __init__(self):
        self.calls = []
        self.state = {'threadRuntimeStatus': {'type': 'idle'}}
        self.effect = None
    def status(self, **kwargs): return {'ready': True}
    def connect(self): raise AssertionError('Already open; should not launch')
    def owner(self, thread, **kwargs):
        assert thread == THREAD
        return 'owner'
    def subscribe(self, thread): assert thread == THREAD
    def snapshot(self, thread, timeout=1): return self.state
    def request_owner(self, thread, method, params, **kwargs):
        self.calls.append((method, params))
        if self.effect: return self.effect(method, params)
        return {'resultType': 'success', 'result': {'result': {'turn': {'id': TURN}}}}


class DesktopQueue(Reader):
    def __init__(self):
        self.sent = []
        self.match = self.on_send = None
        self.removed = False
        self.opens = 0

    def __enter__(self): return self
    def __exit__(self, *exc): pass
    def open_thread(self): self.opens += 1

    def enqueue(self, client_id, content):
        self.sent.append((client_id, content))
        if self.on_send:
            self.on_send()

    def find_turn(self, client_id, reader=None):
        return self.match if self.sent and client_id == self.sent[0][0] else None

    def withdraw(self, client_id):
        self.removed = bool(self.sent and client_id == self.sent[0][0] and not self.match)
        return self.removed


def queue_connection(setup, monkeypatch, *, consent=True):
    core, job, progress, gateway, seeds, run, value = setup
    queue = DesktopQueue()
    monkeypatch.setattr(native.desktop_queue, 'QueueSession', lambda *args, **opts: queue)
    gateway.status = lambda **opts: {'ready': True, 'transport': native.desktop_queue.TRANSPORT}
    gateway.owner = lambda *a, **kw: pytest.fail('Queue must not claim ownership')
    if consent:
        value['use_codex_session_permissions'] = True
    return queue


def test_public_queue_binds_only_its_receipt_and_never_resends_after_disconnect(setup, monkeypatch):
    from management.schemas import BusinessError
    core, job, progress, gateway, seeds, run, value = setup
    queue = queue_connection(setup, monkeypatch)
    def disconnect():
        with pytest.raises(BusinessError, match='核对'):
            session_coordinator.handle_native(core, 'begin', {'provider_thread_id': THREAD,
                'provider_turn_id': str(uuid.uuid4()), 'text': value['prompt'], 'request_id': 'other-user-turn'})
        progress.stop.set()
        raise ConnectionError('lost acknowledgement')
    queue.on_send = disconnect
    with pytest.raises(native.ServiceDetached):
        run()
    assert native._record(core, job, 'model-stage-0')['state'] == 'uncertain'
    queue.match = {'id': TURN}
    progress.stop.clear()
    original = Reader.request
    def read(reader, method, params):
        submit(core, job)
        return original(reader, method, params)
    monkeypatch.setattr(Reader, 'request', read)
    result = run()
    assert result['provider']['transport'] == 'app_server_queue'
    assert result['provider']['turn_id'] == TURN and result['_candidate_validated']
    assert len(queue.sent) == len(seeds) == 1 and not gateway.calls


def test_public_queue_never_inherits_permissions_without_explicit_input(setup, monkeypatch):
    _, _, _, _, seeds, run, _ = setup
    queue = queue_connection(setup, monkeypatch, consent=False)
    with pytest.raises(AIError) as error:
        run()
    assert error.value.code == 'AI_DESKTOP_PERMISSIONS'
    assert not seeds and not queue.sent


@pytest.mark.parametrize('lost_reply', [False, True])
def test_fast_queue_callback_can_begin_and_submit_before_enqueue_returns(setup, monkeypatch, lost_reply):
    core, job, progress, gateway, seeds, run, value = setup
    queue = queue_connection(setup, monkeypatch)
    queue.match = {'id': TURN}
    recorded = []
    def on_send():
        start = time.monotonic()
        submit(core, job)
        with core.store.connect() as c:
            binding = c.execute('SELECT provider_turn_id,provider_generation FROM conversation_operations WHERE job_id=?',
                                (job['id'],)).fetchone()
            assert tuple(binding) == (TURN,job['generation'])
        recorded.append(time.monotonic()-start)
        if lost_reply:
            raise ConnectionError('Lost enqueue reply after the callback')
    queue.on_send = on_send
    result = run()
    assert result['_candidate_validated'] and len(queue.sent) == 1 and recorded[0] < 1


def test_slow_queue_lookup_releases_request_slot_and_keeps_turn_unbound(setup, monkeypatch):
    from management.schemas import BusinessError
    core, job, progress, gateway, seeds, run, value = setup
    queue = queue_connection(setup, monkeypatch)
    release = threading.Event()
    finished = threading.Event()
    def slow(*args, **kwargs):
        release.wait(5)
        finished.set()
        return {'id':TURN}
    queue.find_turn = slow
    durations = []
    def on_send():
        before = time.monotonic()
        try:
            with pytest.raises(BusinessError, match='核对'):
                submit(core, job)
            durations.append(time.monotonic()-before)
        finally:
            release.set()
            progress.stop.set()
    queue.on_send = on_send
    with pytest.raises(native.ServiceDetached):
        run()
    assert finished.wait(2) and durations[0] < 1
    assert not native._record(core, job, 'model-stage-0')['provider_turn_id']


@pytest.mark.parametrize('step', ['seed','send'])
@pytest.mark.parametrize('code', ['seed_disconnected','seed_request_rejected'])
def test_confirmed_non_delivery_allows_follow_up_in_same_discussion(setup,monkeypatch,step,code):
    from management import conversations
    from management.desktop_seed import DesktopSeedError
    core, job, progress, gateway, seeds, run, value = setup
    def rejected(*args, **kwargs):
        raise DesktopSeedError(code, 'synthetic refusal', outcome_unknown=False)
    if step == 'seed':
        with pytest.raises(DesktopSeedError):
            native.generate(core, job, value, core.query('settings')['settings'],
                            progress.cancel,progress.stop,progress,seed=rejected)
    else:
        queue = queue_connection(setup, monkeypatch)
        queue.on_send = rejected
        with pytest.raises(AIError, match='未接收'):
            run()
    with core.store.connect() as c:
        operation = session_coordinator.previous(c, value['conversation_id'],job['epoch'])
        assert operation['phase']=='rejected'
        c.execute("UPDATE jobs SET status='failed' WHERE id=?", (job['id'],))
        conversations.update_job(core,c,job,'failed')
    next_job = command(core, 'send_message', {'scope':{'kind':'general'},'text':'New question'})['job']
    assert next_job['input']['conversation_id'] == value['conversation_id']
    assert next_job['input']['previous_operation']['phase'] == 'rejected'


def test_dispatch_and_cache_cleanup_use_the_shared_writer_lock(setup,monkeypatch):
    from management import context_driver
    from contextlib import contextmanager
    core, job, *_ = setup
    held = threading.Event()
    released = threading.Event()
    def competing_writer():
        with core.store.lock:
            held.set()
            released.wait(5)
    writer = threading.Thread(target=competing_writer)
    writer.start()
    assert held.wait(2)
    original = core.store.connect
    entered = threading.Event()
    @contextmanager
    def checked():
        entered.set()
        assert core.store.lock._is_owned()
        with original() as c:
            yield c
    monkeypatch.setattr(core.store,'connect',checked)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(context_driver.prune_caches, core)
        b = pool.submit(native._journal, core, lambda c: True)
        try:
            assert not entered.wait(.1)
        finally:
            released.set()
            writer.join(2)
        a.result(2)
        assert b.result(2)


def test_unconsumed_queue_is_withdrawn_at_timeout_and_cannot_be_replayed(setup, monkeypatch):
    core, job, progress, gateway, seeds, run, value = setup
    queue = queue_connection(setup, monkeypatch)
    with pytest.raises(AIError) as error:
        run()
    assert error.value.code == 'AI_DESKTOP_QUEUE_TIMEOUT'
    assert queue.removed and native._record(core, job, 'model-stage-0')['reason_code'] == 'queue_withdrawn'
    with pytest.raises(AIError, match='已撤回'):
        run()
    assert len(queue.sent) == 1


def test_cancel_only_marks_local_queue_job_after_confirmed_withdrawal(setup, monkeypatch):
    from management.schemas import BusinessError
    core, job, progress, gateway, seeds, run, value = setup
    queue = queue_connection(setup, monkeypatch)
    queue.on_send = progress.stop.set
    with pytest.raises(native.ServiceDetached):
        run()
    queue.match = {'id': TURN}
    with pytest.raises(BusinessError, match='原对话'):
        command(core, 'cancel_job', {'id': job['id']})
    assert core.query('job', id=job['id'])['job']['status'] == 'running'
    queue.match = None
    command(core, 'cancel_job', {'id': job['id']})
    assert queue.removed and core.query('job', id=job['id'])['job']['status'] == 'cancelled'
    following = command(core,'send_message',{'scope':{'kind':'general'},'text':'Continue'})['job']
    assert following['input']['previous_operation']['phase'] == 'reconciled'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    core = Core(tmp_path / 'data')
    command(core, 'settings', {'settings': {'ai': {'enabled': True, 'execution_mode': 'desktop_shared'}}})
    job, progress = claimed(core)
    value = json.loads(job['input'])
    gateway = core._desktop_gateway = Gateway()
    workspace = core.root / 'Codex事务助手'
    workspace.mkdir()
    monkeypatch.setattr('management.codex_project.project_binding', lambda path: {'project_id': 'project', 'instructions_verified': True})
    monkeypatch.setattr('management.codex_project.ensure_project', lambda *args: pytest.fail('Project already ready'))
    clock = [0.0]
    seeds = []
    def seed(workspace, **kwargs):
        seeds.append(kwargs)
        kwargs['on_created'](THREAD)
        return {'thread_id': THREAD, 'handoff_ready': True}
    def wait(seconds): clock[0] += seconds
    def run():
        return native.generate(core, job, value, core.query('settings')['settings'],
            progress.cancel, progress.stop, progress, seed=seed, reader_factory=Reader,
            clock=lambda: clock[0], wait=wait)
    return core, job, progress, gateway, seeds, run, value


def submit(core, job):
    value = json.loads(job['input'])
    handle = session_coordinator.handle_native(core, 'begin', {'provider_thread_id': THREAD, 'provider_turn_id': TURN,
        'text': value['prompt'], 'request_id': 'native-fixture-first'})
    return session_coordinator.handle_native(core, 'submit', {'provider_thread_id': THREAD, 'provider_turn_id': TURN,
        'job_id': handle['job_id'], 'generation': handle['generation'],
        'proposal': {'summary': '已返回同一事项', 'unknowns': [], 'sources': [], 'actions': []}})


def test_native_send_routes_candidate_to_same_business_job(setup):
    core, job, progress, gateway, seeds, run, value = setup
    def effect(method, params):
        submit(core, job)
        return {'resultType': 'success', 'result': {'result': {'turn': {'id': TURN}}}}
    gateway.effect = effect
    result = run()
    assert result['summary'] == '已返回同一事项'
    assert result['provider']['thread_id'] == THREAD
    assert result['_candidate_validated'] is True
    assert len(seeds) == 1 and len(gateway.calls) == 1
    request = gateway.calls[0][1]['turnStart']['request']
    assert request['input'][0]['text'] == value['prompt']
    assert request['approvalPolicy'] == 'never' and request['sandboxPolicy']['type'] == 'readOnly'
    with core.store.connect() as c:
        intents = c.execute('SELECT * FROM desktop_dispatches').fetchall()
        assert len(intents) == 2 and all(r['state'] == 'acknowledged' for r in intents)
        assert c.execute('SELECT count(*) FROM jobs').fetchone()[0] == 1
    assert session_coordinator.native_binding(core, THREAD)['conversation_id'] == value['conversation_id']


def test_stop_after_dispatch_detaches_then_reconciles_without_resend(setup):
    core, job, progress, gateway, seeds, run, value = setup
    def lost(method, params):
        gateway.state = {'turns': [{'turnId': TURN, 'status': 'inProgress',
            'params': {'clientUserMessageId': params['turnStart']['request']['clientUserMessageId']}}]}
        progress.stop.set()
        raise ConnectionError('ack lost')
    gateway.effect = lost
    with pytest.raises(native.ServiceDetached): run()
    assert len(gateway.calls) == 1
    progress.stop.clear()
    old_snapshot = gateway.snapshot
    counter = [0]
    def observed(*args, **kwargs):
        counter[0] += 1
        if counter[0] == 1: submit(core, job)
        return old_snapshot(*args, **kwargs)
    gateway.snapshot = observed
    result = run()
    assert result['provider']['turn_id'] == TURN
    assert len(seeds) == 1 and len(gateway.calls) == 1
    assert native._record(core, job, 'model-stage-0')['state'] == 'acknowledged'


def test_timeout_unknown_is_never_permission_to_repeat(setup):
    core, job, progress, gateway, seeds, run, value = setup
    gateway.effect = lambda *args: {'resultType': 'error', 'error': 'timeout'}
    with pytest.raises(AIError, match='未重复发送') as first: run()
    assert first.value.code == 'AI_DELIVERY_UNKNOWN'
    with pytest.raises(AIError): run()
    assert len(gateway.calls) == 1 and len(seeds) == 1


def test_cancel_interrupts_only_the_owned_exact_turn(setup):
    core, job, progress, gateway, seeds, run, value = setup
    def cancel_after_ack(method, params):
        if method == native.START:
            progress.cancel.set()
            return {'resultType': 'success', 'result': {'result': {'turn': {'id': TURN}}}}
        assert params['expectedTurnId'] == TURN and params['conversationId'] == THREAD
        return {'resultType': 'success'}
    gateway.effect = cancel_after_ack
    with pytest.raises(AIError) as exc: run()
    assert exc.value.code == 'AI_CANCELLED'
    assert [call[0] for call in gateway.calls] == [native.START, 'thread-follower-interrupt-turn']


def test_native_job_survives_service_restart_with_same_generation(setup):
    core, job, progress, gateway, seeds, run, value = setup
    native._mark_native(core, job)
    with core.store.connect() as c:
        native.recover(core, c)
        current = core._job(c, job['id'])
    assert current['status'] == 'queued' and current['generation'] == job['generation']


def test_historical_thread_cannot_fall_back_to_unrestricted_mcp(setup):
    core, job, progress, gateway, seeds, run, value = setup
    progress({'phase': 'thread_ready', 'provider_thread_id': THREAD, 'provider_contract': native.CONTRACT})
    with core.store.connect() as c:
        c.execute("UPDATE conversation_bindings SET state='historical'")
    with pytest.raises(Exception) as exc: session_coordinator.native_binding(core, THREAD)
    assert exc.value.code == 'conversation_binding_stale'


def test_real_metadata_routing_does_not_accept_forged_business_scope(setup):
    core, job, progress, gateway, seeds, run, value = setup
    progress({'phase': 'thread_ready', 'provider_thread_id': THREAD, 'provider_contract': native.CONTRACT})
    result = session_coordinator.handle_native(core, 'begin', {'provider_thread_id': THREAD, 'provider_turn_id': TURN,
        'conversation_id': 'wrong', 'epoch': 'wrong', 'text': value['prompt'], 'request_id': 'native-fixture-2'})
    assert result['job_id'] == job['id'] and result['epoch'] == job['epoch']
    capability = session_coordinator.handle_native(core, 'query', {'provider_thread_id': THREAD, 'name': 'capabilities'})
    assert capability['direct_business_writes'] is False


def test_unrelated_turn_cannot_reconcile_unknown_dispatch():
    state = {'turns': [{'turnId': TURN, 'params': {'clientUserMessageId': 'other'}}]}
    assert native._correlated_turn(state, str(uuid.uuid4())) is None


def test_idle_or_empty_desktop_state_never_proves_completion():
    assert native.state_turns({'threadRuntimeStatus': {'type': 'idle'}}) == []
    assert native._status(None) is None


def test_partial_rollout_failed_without_completion_receipt_is_not_terminal():
    assert not native.terminal_receipt({'id': TURN, 'status': 'failed', 'completedAt': None})
    assert not native.terminal_receipt({'id': TURN, 'status': 'completed'})
    assert native.terminal_receipt({'id': TURN, 'status': 'completed', 'completedAt': 100})


def test_existing_desktop_turn_blocks_a_second_dispatch(setup):
    core, job, progress, gateway, seeds, run, value = setup
    gateway.state = {'turns': [], 'threadRuntimeStatus': {'type': 'active'}}
    with pytest.raises(AIError) as exc: run()
    assert exc.value.code == 'AI_CONVERSATION_BUSY'
    assert gateway.calls == []
    assert native._record(core, job, 'model-stage-0')['state'] == 'prepared'


def test_cancel_between_idle_check_and_send_is_proven_not_sent(setup):
    core, job, progress, gateway, seeds, run, value = setup
    def snapshot(*args, **kwargs):
        progress.cancel.set()
        return {'threadRuntimeStatus': {'type': 'idle'}}
    gateway.snapshot = snapshot
    with pytest.raises(AIError): run()
    assert gateway.calls == []
    assert native._record(core, job, 'model-stage-0')['state'] == 'prepared'


def test_partial_failed_history_waits_for_actual_mcp_and_terminal(setup, monkeypatch):
    core, job, progress, gateway, seeds, run, value = setup
    reads = []
    def read(reader, method, params):
        reads.append(method)
        if len(reads) == 1:
            return {'data': [{'id': TURN, 'status': 'failed', 'completedAt': None}]}
        submit(core, job)
        return {'data': [{'id': TURN, 'status': 'completed', 'completedAt': 100}]}
    monkeypatch.setattr(Reader, 'request', read)
    result = run()
    assert result['summary'] == '已返回同一事项'
    assert len(reads) == 2 and len(gateway.calls) == 1
    with core.store.connect() as c:
        assert c.execute('SELECT count(*) FROM jobs').fetchone()[0] == 1
