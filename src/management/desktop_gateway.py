"""Passive desktop queue capability checks for the selected business service."""
from datetime import datetime, timezone
from pathlib import Path
import threading
import time
import tomllib

from .codex_installation import cached_registration, desktop_running, CodexInstallationError


class DesktopGateway:
    def __init__(self, core, *, project_ready=None):
        self.core = core
        self._project_check = project_ready
        self._executable = None
        self._closing = False
        self._queue_cache = None
        self._probe_lock = threading.Lock()

    def _settings_enabled(self):
        value = self.core.query('settings')
        settings = value.get('settings', value)
        ai = settings.get('ai', {})
        self._executable = ai.get('executable')
        enabled = bool(ai.get('enabled')) and ai.get('execution_mode','background') == 'desktop_shared'
        if not enabled:
            self.invalidate()
        return enabled and not self._closing

    def _project_status(self):
        if self._project_check is not None:
            result = self._project_check()
            if isinstance(result, dict):
                return bool(result.get('project_ready')), bool(result.get('mcp_config_ready'))
            return bool(result), bool(result)
        from .codex_project import project_binding
        workspace = Path(self.core.root) / 'Codex事务助手'
        try:
            path = workspace / '.codex/config.toml'
            if path.stat().st_size > 2 * 1024 * 1024:
                return False, False
            config = tomllib.loads(path.read_text('utf-8-sig'))['mcp_servers']['personal_management']
            from .codex_workspace import mcp_config
            expected = tomllib.loads(mcp_config(self.core.root))['mcp_servers']['personal_management']
            configured = (config.get('enabled', True) is True
                          and config.get('command') == expected['command'] and config.get('args') == expected['args'])
            return bool(configured and project_binding(workspace)), bool(configured)
        except (OSError, ValueError, KeyError, TypeError):
            return False, False

    def _queue_status(self, installation, base, force):
        from . import desktop_queue
        from .codex_project import project_binding
        workspace = (Path(self.core.root) / 'Codex事务助手').resolve()
        binding = project_binding(workspace) if base['project_ready'] else None
        key = (installation, str(workspace), (binding or {}).get('project_id'), self._executable)
        with self._probe_lock:
            cache = self._queue_cache
            if not force and cache and cache[0] == key and time.monotonic() < cache[1]:
                return {**base, **cache[2]}
            result = {'transport': desktop_queue.TRANSPORT, 'desktop_version': getattr(installation, 'version', None),
                      'desktop_ready': False, 'queue_ready': False, 'ready': False}
            try:
                options = {"executable": self._executable} if self._executable else {}
                abilities = desktop_queue.probe(installation, workspace, binding, **options)
                ready = abilities['send_message']
                result.update(state='ready' if ready else 'unsupported', queue_ready=ready, ready=ready,
                              capabilities=abilities, code='' if ready else 'desktop_queue_unsupported',
                              message='Codex 会话队列已就绪。' if ready else '当前队列缺少发送所需的接口。')
            except Exception as exc:
                code = getattr(exc, 'code', 'desktop_queue_probe_failed')
                result.update(state='unsupported' if code == 'desktop_queue_unsupported' else 'error',
                              code=code, message=getattr(exc, 'message', '无法核实 Codex 会话队列，请重新检查连接。'))
            # Preserve the actual probe time on timer cache hits.
            result['checked_at'] = datetime.now(timezone.utc).isoformat()
            self._queue_cache = key, time.monotonic() + (30 if result['ready'] else 5), result
            return {**base, **result}

    def status(self, force=False):
        checked = datetime.now(timezone.utc).isoformat(timespec='seconds')
        try:
            enabled = self._settings_enabled()
            project_ready, configured = self._project_status()
        except Exception as exc:
            from management.diagnostic_errors import log_failure
            log_failure(recovered=True)
            return {'state': 'error', 'ready': False, 'message': '暂时无法读取 Codex 连接设置。',
                    'code': getattr(exc, 'code', 'desktop_settings_unavailable'), 'checked_at': checked,
                    'project_ready': False, 'mcp_ready': None, 'mcp_config_ready': False}
        observation = getattr(self.core, 'last_mcp_observation', None)
        recent = bool(observation and time.monotonic() - observation[0] <= 300)
        base = {'checked_at': checked, 'project_ready': project_ready, 'mcp_ready': True if recent else None,
                'mcp_checked_at': observation[1] if observation else None, 'desktop_open': None,
                'capabilities': dict.fromkeys(('read_progress', 'send_message', 'withdraw_queued', 'stop_started'), False),
                'mcp_config_ready': configured, 'mcp_status': ('verified' if recent else 'configured_not_verified' if configured else 'not_configured'),
                'desktop_version': None}
        if not enabled or self._closing:
            return {**base, 'state': 'disabled', 'ready': False, 'message': 'Codex 桌面连接未启用。', 'code': ''}
        try:
            installation = cached_registration(force=force)
        except CodexInstallationError:
            installation = None
        base['desktop_open'] = desktop_running(installation)
        return self._queue_status(installation, base, force)

    def invalidate(self):
        with self._probe_lock:
            self._queue_cache = None

    def connect(self):
        return self.status(force=True)

    def close(self):
        self._closing = True
        self.invalidate()
