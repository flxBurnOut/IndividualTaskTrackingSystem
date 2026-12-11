"""Read-only provider reconciliation of another job's uncertain native dispatch.

Only the local operational dispatch journal changes. No provider database,
business job, conversation binding, candidate or model request is modified.
Finding a turn preserves its identity in uncertain state; ACK follows proof of
that exact turn's completion, so an active turn cannot disappear from this check.
"""
from __future__ import annotations

import re
import time
import uuid

from .ai import AIError
from . import desktop_dispatch as journal


_STAGE = re.compile(r'model-stage-(0|[1-9][0-9]{0,8})\Z')
_clock = time.monotonic
_MAX_PENDING = 32
_BUDGET = 25.0


def _unknown():
    return AIError('AI_DELIVERY_UNKNOWN', '原事项还有未核实的发送记录；已保留原任务，未重复发送。')


def _busy():
    return AIError('AI_CONVERSATION_BUSY', '原事项上一轮仍在处理，尚未确认结束；未再发送一轮。')


def _client_message_id(record):
    matched = _STAGE.fullmatch(record['step'])
    if not matched:
        raise _unknown()
    stage = matched.group(1)
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
        'personal-management/' + record['epoch'] + '/' + record['job_id'] + '/stage/' + stage))


class _DeadlineReader:
    def __init__(self, reader, deadline):
        self.reader, self.deadline = reader, deadline

    def request(self, method, params):
        if method not in {'thread/read', 'thread/turns/list'} or _clock() >= self.deadline:
            raise _unknown()
        result = self.reader.request(method, params)
        if _clock() > self.deadline:
            raise _unknown()
        return result


def reconcile_pending(core, job, thread, queue):
    """Reconcile only same-epoch/thread native intents belonging to other jobs.

    Returns None when every selected request has an exact terminal proof.
    Missing/ambiguous history remains unknown; a known active turn remains busy.
    This is called before a new explicitly requested dispatch, never as a resend.
    """
    # Avoid a cycle when native_desktop calls this adapter.
    from .native_desktop import START, _status, _stored_turn, _uuid, terminal_receipt

    try:
        thread = _uuid(thread)
    except AIError:
        raise _unknown() from None
    with core.store.connect() as c:
        if core.store.meta(c, 'epoch') != job['epoch']:
            raise _unknown()
        records = [dict(row) for row in c.execute('''SELECT d.* FROM desktop_dispatches d
            JOIN conversation_operations o ON o.job_id=d.job_id
            WHERE d.epoch=? AND d.job_id!=? AND o.provider_thread_id=?
            AND ((d.method=? AND d.state IN ('sending','uncertain'))
              OR (d.method='thread/queue/add' AND d.state!='prepared'
                  AND coalesce(d.reason_code,'')!='queue_withdrawn'
                  AND (d.state!='acknowledged' OR d.provider_turn_id IS NULL)))
            ORDER BY d.created_at,d.operation_id LIMIT ?''',
            (job['epoch'], job['id'], thread, START, _MAX_PENDING + 1))]
    if not records:
        return None
    if len(records) > _MAX_PENDING:
        raise _unknown()

    deadline = _clock() + _BUDGET
    reader = _DeadlineReader(queue, deadline)
    for record in records:
        if _clock() >= deadline:
            raise _unknown()
        client_id = _client_message_id(record)
        turn_id = record.get('provider_turn_id')
        if not turn_id:
            matched = queue.find_turn(client_id, reader)
            if not matched:
                raise _unknown()
            turn_id = matched['id']
        try:
            turn_id = _uuid(turn_id)
        except AIError:
            raise _unknown() from None
        try:
            if record['state'] != 'acknowledged':
                with core.store.lock, core.store.connect() as c:
                    record = journal.mark_uncertain(c, epoch=job['epoch'], operation_id=record['operation_id'],
                        claim_id=record['claim_id'], reason='unknown', provider_thread_id=thread, provider_turn_id=turn_id)
        except Exception:
            raise _unknown() from None

        try:
            stored = _stored_turn(reader, thread, turn_id)
        except Exception:
            raise _unknown() from None
        if not terminal_receipt(stored):
            if _status(stored) in {'inProgress','active','running'}:
                raise _busy()
            raise _unknown()
        try:
            with core.store.lock, core.store.connect() as c:
                journal.acknowledge(c, epoch=job['epoch'], operation_id=record['operation_id'],
                    claim_id=record['claim_id'], provider_thread_id=thread, provider_turn_id=turn_id)
        except Exception:
            raise _unknown() from None
    return None
