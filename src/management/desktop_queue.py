"""Deliver input to a desktop-owned thread using the installed Codex App Server.

The helper never resumes the thread. Its receipt for queue/add identifies a
queued submission; the user-message clientId in history identifies the real turn.
"""
from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import uuid

from .desktop_seed import PlainAppServer, DesktopSeedError, resolve_codex_cli, configured_cli_options


TRANSPORT = 'app_server_queue'
ADD = 'thread/queue/add'


@lru_cache(maxsize=4)
def _queue_schema(executable, binary_identity):
    """Check the installed protocol once per binary, without launching a turn."""
    required = {
        'ThreadQueueAddParams': {'threadId', 'input', 'clientUserMessageId'},
        'ThreadQueueListParams': {'threadId', 'limit', 'cursor'},
        'ThreadQueueDeleteParams': {'threadId', 'queuedSubmissionId'},
        'ThreadTurnsListParams': {'threadId', 'limit', 'cursor', 'sortDirection', 'itemsView'},
    }
    with tempfile.TemporaryDirectory(prefix='pm-codex-schema-') as folder:
        subprocess.run([executable, 'app-server', 'generate-json-schema', '--experimental',
                        '--out', folder], check=True, timeout=20,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        directory = Path(folder) / 'v2'
        for name, fields in required.items():
            schema = json.loads((directory / (name + '.json')).read_bytes())
            if not fields.issubset(schema.get('properties', {})) or not set(schema.get('required', ())) <= fields:
                raise ValueError(f'Incompatible {name}')
        for name, field in (('ThreadQueueAddResponse', 'queuedSubmission'), ('ThreadQueueListResponse', 'data'),
                            ('ThreadQueueDeleteResponse', 'deleted'), ('ThreadTurnsListResponse', 'data')):
            if field not in json.loads((directory / (name + '.json')).read_bytes()).get('properties', {}):
                raise ValueError(f'Incompatible {name}')
        return True


def probe(installation, workspace, binding, *, executable=None):
    """Verify the same registered project with a live RPC, without creating a thread."""
    if not binding or not binding.get('project_id'):
        raise DesktopSeedError('codex_project_incomplete', '请点击“连接 Codex”准备事务助手项目。')
    executable = resolve_codex_cli(installation, executable) if executable else resolve_codex_cli(installation)
    try:
        stat = os.stat(executable)
        _queue_schema(executable, (stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise DesktopSeedError('desktop_queue_unsupported',
            '当前 Codex 未通过会话队列的接口检查。事务助手的 MCP 仍可单独检测。') from exc
    with PlainAppServer(workspace, executable=executable, timeout=8) as rpc:
        from .codex_project import _project
        project = rpc.request('project/read', {'projectId': binding['project_id']})
        if _project(project.get('project'), workspace)['id'] != binding['project_id']:
            raise DesktopSeedError('codex_project_incomplete', 'Codex 返回了另一个项目，请重新核对事务助手。')
        result = rpc.request('thread/list', {'cwd': str(workspace), 'limit': 1})
        rows = result.get('data')
        if not isinstance(rows, list):
            raise DesktopSeedError('desktop_queue_unsupported', 'Codex 未返回可识别的会话列表。')
        # A new project can legitimately have no conversations yet.
        if rows and os.path.normcase(rows[0].get('cwd', '')) == os.path.normcase(str(workspace)):
            reply = rpc._exchange('thread/queue/list', {'threadId': rows[0]['id'], 'limit': 1})
            if not isinstance(reply.get('data'), list):
                raise DesktopSeedError('desktop_queue_unsupported', 'Codex 未返回可识别的会话队列。')
    return executable


class QueueSession(PlainAppServer):
    """A single job's connection, scoped to its durably bound project and thread."""

    def __init__(self, workspace, thread_id, **options):
        super().__init__(workspace, **options)
        self.thread_id = str(uuid.UUID(thread_id))

    def __enter__(self):
        super().__enter__()
        try:
            thread = self.read_thread(self.thread_id, include_turns=False).get('thread') or {}
            if thread.get('id') != self.thread_id or not thread.get('cwd') or Path(thread['cwd']).resolve() != self.workspace:
                raise DesktopSeedError('desktop_queue_wrong_thread', 'Codex 会话与当前事务助手目录不匹配。')
            response = self._exchange('thread/queue/list', {'threadId': self.thread_id, 'limit': 1})
            if not isinstance(response.get('data'), list):
                raise DesktopSeedError('desktop_queue_unsupported', 'Codex 未返回目标会话的队列。')
            return self
        except BaseException:
            self.close()
            raise

    def open_thread(self):
        from .codex_links import open_thread
        open_thread(self.thread_id)

    def enqueue(self, client_id, content):
        item = self._exchange(ADD, {'threadId': self.thread_id, 'clientUserMessageId': client_id,
                                    'input': content}).get('queuedSubmission')
        if (not isinstance(item, dict) or item.get('clientUserMessageId') != client_id
                or not isinstance(item.get('id'), str) or not item['id']):
            raise DesktopSeedError('desktop_queue_ack_unknown', 'Codex 的队列回执无法对应这条消息。',
                                   method=ADD, outcome_unknown=True)

    @staticmethod
    def _pages(exchange, method, thread_id, extra):
        cursor, seen = None, set()
        for _ in range(40):
            params = {'threadId': thread_id, **extra}
            if cursor:
                params['cursor'] = cursor
            result = exchange(method, params)
            data = result.get('data')
            if not isinstance(data, list):
                break
            yield from data
            cursor = result.get('nextCursor')
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                break
            seen.add(cursor)
        raise DesktopSeedError('desktop_queue_history_limit', '未能完整核对这条消息的记录。')

    def find_turn(self, client_id, reader=None):
        exchange = reader.request if reader else self.request
        params = {'limit': 8, 'sortDirection': 'desc', 'itemsView': 'full'}
        for turn in self._pages(exchange, 'thread/turns/list', self.thread_id, params):
            if any(isinstance(item, dict) and item.get('type') == 'userMessage' and item.get('clientId') == client_id
                   for item in turn.get('items', [])):
                return turn
        return None

    def withdraw(self, client_id):
        """Delete only the exact, still pending submission; consumption can race deletion."""
        matches = [row for row in self._pages(self._exchange, 'thread/queue/list', self.thread_id, {'limit': 40})
                   if row.get('clientUserMessageId') == client_id]
        if len(matches) != 1 or not matches[0].get('id'):
            return False
        result = self._exchange('thread/queue/delete', {'threadId': self.thread_id,
                                'queuedSubmissionId': matches[0]['id']})
        return result.get('deleted') is True


def active_dispatch(c, job):
    return c.execute("""SELECT d.*,o.provider_thread_id AS bound_thread
        FROM desktop_dispatches d LEFT JOIN conversation_operations o ON o.job_id=d.job_id AND o.epoch=d.epoch
        WHERE d.epoch=? AND d.job_id=? AND d.method=? AND d.state!='prepared'
        ORDER BY d.created_at DESC,d.rowid DESC LIMIT 1""", (job['epoch'], job['id'], ADD)).fetchone()


def confirm_callback(core, thread, turn, epoch):
    """A fast desktop can call MCP before the observer polls the message."""
    from .desktop_dispatch import acknowledge
    from .desktop_reconcile import _client_message_id
    with core.store.connect() as c:
        row = c.execute("""SELECT d.*,j.generation FROM conversation_operations o JOIN jobs j ON j.id=o.job_id
            JOIN desktop_dispatches d ON d.job_id=j.id AND d.epoch=j.epoch
            WHERE j.status='running' AND j.epoch=o.epoch AND o.epoch=? AND o.provider_thread_id=?
            AND d.method=? AND d.state!='prepared' AND o.provider_turn_id IS NULL
            AND (d.provider_turn_id IS NULL OR d.provider_turn_id=?)
            AND coalesce(d.reason_code,'')!='queue_withdrawn' ORDER BY d.rowid DESC LIMIT 1""",
            (epoch, thread, ADD, turn)).fetchone()
    if not row:
        return
    if row['provider_turn_id'] is None:
        # A slow history read must not occupy the HTTP slot for the lifetime of
        # a subprocess. On timeout the normal queue observer continues polling.
        if not core.callback_lookups.acquire(blocking=False):
            return
        ready = threading.Event()
        matched = False
        def lookup():
            nonlocal matched
            try:
                options = configured_cli_options(core.query('settings')['settings']['ai'])
                with QueueSession(core.root / 'Codex事务助手', thread, timeout=1, close_timeout=1, **options) as client:
                    match = client.find_turn(_client_message_id(row))
                    matched = bool(match and match.get('id') == turn)
                    ready.set()
            except (OSError, DesktopSeedError):
                pass
            finally:
                ready.set()
                core.callback_lookups.release()
        try:
            threading.Thread(target=lookup, name='management-queue-lookup', daemon=False).start()
        except RuntimeError:
            core.callback_lookups.release()
            raise
        if not ready.wait(.5) or not matched:
            return
    with core.store.lock, core.store.connect() as c:
        acknowledge(c, epoch=epoch, operation_id=row['operation_id'], claim_id=row['claim_id'],
                    provider_thread_id=thread, provider_turn_id=turn, callback_generation=row['generation'])


def prepare_cancel(core, job_id):
    """Withdraw a still queued message before allowing local cancellation."""
    from .desktop_dispatch import withdrawn
    from .desktop_reconcile import _client_message_id
    from .schemas import BusinessError
    with core.store.connect() as c:
        job = core._job(c, job_id)
        row = active_dispatch(c, job) if job['status'] == 'running' else None
    if row is None or row['reason_code'] == 'queue_withdrawn':
        return
    thread = row['provider_thread_id'] or row['bound_thread']
    if thread and not row['provider_turn_id']:
        try:
            options = configured_cli_options(core.query('settings')['settings']['ai'])
            with QueueSession(core.root / 'Codex事务助手', thread, timeout=5, **options) as client:
                if client.withdraw(_client_message_id(row)):
                    with core.store.lock, core.store.connect() as c:
                        withdrawn(c, epoch=row['epoch'], operation_id=row['operation_id'], claim_id=row['claim_id'])
                    return
        except (OSError, DesktopSeedError):
            pass
    raise BusinessError('desktop_stop_in_codex', '消息已由 Codex 接管或撤回结果尚未确认。请在 Codex 原对话中停止。')
