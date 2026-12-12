"""Assistant provider controls for the settings dialog."""
from __future__ import annotations

import uuid
from PySide6.QtCore import Qt, QTimer


def codex_mcp_config(data_dir):
    """Compatibility entry point for the managed dialogue workspace configuration."""
    from .codex_workspace import mcp_config
    return mcp_config(data_dir)


class CodexSettingsControls:
    def _replace_model_choices(self, models, selected):
        self._model_items = list(models)
        self.model.blockSignals(True)
        self.model.clear()
        self.model.addItem('跟随本机 Codex 设置（自动选择）', '')
        for item in models:
            label = item['display_name'] + (' · 目录推荐' if item.get('is_default') else '')
            self.model.addItem(label, item['model'])
            self.model.setItemData(self.model.count() - 1,
                item['model'] + ('\n' + item['description'] if item.get('description') else ''), Qt.ItemDataRole.ToolTipRole)
        index = self.model.findData(selected)
        if selected and index < 0:
            self.model.addItem(selected + '（原选择，未验证）', selected)
            index = self.model.count() - 1
        self.model.setCurrentIndex(max(0, index))
        self.model.blockSignals(False)

    def _model_dialog_finished(self, *_):
        if self._owns_codex_connection:
            self.codex_connection.request_stop()
        self._models_closed = True
        self._models_generation += 1
        self._model_debounce.stop()

    def _model_tab_changed(self, index):
        if index == self._provider_tab and self._ai_settings_ready and self._models_for_path != self.executable.text().strip():
            self.refresh_models()

    def _model_path_changed(self, *_):
        self._models_generation += 1
        self._models_for_path = None
        selected = self.model.currentData() or ''
        self._replace_model_choices([], selected)
        self.model_note.setText('Codex 程序位置已改变，需重新读取模型；当前选择保留。')
        if self._ai_settings_ready and self.tabs.currentIndex() == self._provider_tab:
            self._model_debounce.start()

    def refresh_models(self):
        if not self._ai_settings_ready or self._models_closed or self._ai_configuring or self._ai_uncertain:
            return
        self._model_debounce.stop()
        if self._models_loading:
            self._models_pending_refresh = True
            return
        self._models_generation += 1
        generation = self._models_generation
        path = self.executable.text().strip()
        self._models_loading = True
        self._models_pending_refresh = False
        self.model_refresh.setEnabled(False)
        self.model_note.setText('正在从本机 Codex 读取可选模型…原选择保留，不会自动切换。')

        def current_response():
            self._models_loading = False
            if self._models_closed or self._ai_configuring or self._ai_uncertain:
                return False
            self.model_refresh.setEnabled(True)
            stale = generation != self._models_generation or path != self.executable.text().strip()
            pending = self._models_pending_refresh
            self._models_pending_refresh = False
            if stale:
                # One request per dialog: finish the old process before reading
                # the new path, and never render the old path's late response.
                if pending or self._ai_settings_ready:
                    self.refresh_models()
                return False
            return True

        def loaded(result):
            if not current_response():
                return
            selected = self.model.currentData() or ''
            models = result.get('models', [])
            self._replace_model_choices(models, selected)
            self._models_for_path = path
            missing = selected and not any(item['model'] == selected for item in models)
            if missing:
                self.model_note.setText('已读取模型列表；原选择不在当前列表中，仍然保留。请自行选择是否更换。')
            elif not models:
                self.model_note.setText('Codex 当前没有返回可选模型；原选择保留，可稍后刷新。')
            else:
                self.model_note.setText('已读取 %d 个可选模型。自动选择跟随本机 Codex 设置；目录推荐不会覆盖你的选择。' % len(models))

        def failed(error):
            if not current_response():
                return
            self.model_note.setText('暂时无法读取模型，原选择保留，未切换模型。' + error.get('message', '请检查本机 Codex 后刷新。'))

        self.bridge.query('codex_models', loaded, failed, executable=path)

    def show_codex_mode(self):
        desktop = (self.tabs.currentIndex() == self._provider_tab
                   and self.ai_mode.currentData() == 'desktop_shared')
        self.codex_bridge_note.setVisible(desktop)
        self.codex_bridge_start.setVisible(desktop)

    def launch_codex_desktop(self):
        config = self.current_settings.get('ai', {})
        if config.get('execution_mode') != 'desktop_shared' or not config.get('enabled'):
            self.codex_bridge_note.setText('请先启用 Codex 协助并保存设置，再点击“连接 Codex”。')
            return
        if self.codex_connection is not None:
            self.codex_connection.request_connect()
        else:
            self.codex_bridge_note.setText('请从管理软件主窗口连接 Codex。')

    def show_connection_state(self, value):
        if self._models_closed:
            return
        from .gui_codex_connection import connection_summary
        state = value.get('state') or ('ready' if value.get('ready') else 'checking')
        message = (value.get('message') if self.codex_connection is not None else None) or connection_summary(value)
        self.codex_bridge_note.setText('Codex 连接：' + message)
        self.codex_bridge_start.setText('检查连接' if value.get('ready') else '连接 Codex')
        self.codex_bridge_start.setEnabled(not value.get('connect_pending') and state != 'disabled')

    def refresh_codex_connection(self, attempts=0):
        if self._models_closed:
            return
        if self.codex_connection is not None:
            self.show_connection_state(self.codex_connection.snapshot())
            return
        def loaded(value):
            if self._models_closed:
                return
            self.show_connection_state(value)
            if not value.get('ready') and attempts:
                QTimer.singleShot(1500, lambda: self.refresh_codex_connection(attempts-1))
        self.bridge.query('codex_connection', loaded, lambda error: self.show_connection_state({'state': 'error', 'message': error.get('message', '连接状态读取失败。')}))

    def open_codex_project(self):
        project = self.current_settings.get('codex_project') or {}
        try:
            from .codex_links import open_workspace
            open_workspace(project.get('workspace') or project.get('project_path') or '')
        except (OSError, ValueError) as exc:
            self.error({'message': str(exc)})

    def show_codex_project(self, project, *, enabled):
        self.codex_open_project.setEnabled(bool(project and project.get('status') == 'ready'))
        if project and project.get('status') == 'ready':
            path = project.get('workspace') or project.get('project_path') or ''
            self.codex_project_note.setText('已保存的项目：' + project.get('name', 'Codex事务助手') + '\n' + path + '\n连接时会检查项目与业务接口；当前 Codex 状态见下方。' + ('' if enabled else '\nCodex 协助已关闭；此对话项目仍可独立使用。'))
        elif enabled:
            self.codex_project_note.setText('首次连接或发送时会准备固定项目与业务接口；无需反复保存设置。')
        else:
            self.codex_project_note.setText('Codex 协助已关闭。启用并保存设置后，可点击“连接 Codex”或在讨论中发送，准备固定项目与业务接口。')

    def _ai_fields_enabled(self, enabled):
        for widget in (self.ai_enabled, self.executable, self.model, self.timeout, self.ai_mode):
            widget.setEnabled(enabled)
        self.model_refresh.setEnabled(enabled and not self._models_loading)
        self.ai_save.setEnabled(enabled)

    def save_ai(self):
        if not self._ai_settings_ready or not self.ai_save.isEnabled() or self._models_closed:
            return
        config = {"enabled": self.ai_enabled.isChecked(), "timeout_seconds": self.timeout.value(),
                  "executable": self.executable.text().strip(), "model": self.model.currentData() or ''}
        if self.ai_mode.currentData() == 'desktop_shared' or 'execution_mode' in self.current_settings.get('ai', {}):
            config['execution_mode'] = self.ai_mode.currentData()
        if self._ai_submission is None:
            self._ai_submission = (dict(config), {'request_id': str(uuid.uuid4()), 'epoch': self.bridge.epoch, 'expected_revision': self.bridge.revision})
        config, options = self._ai_submission
        self._ai_configuring = True
        self._models_generation += 1
        self._model_debounce.stop()
        self._ai_fields_enabled(False)
        self.message.setObjectName('Hint')
        self.message.setText('正在保存 Codex 协助设置…')
        def saved(result):
            if self._models_closed:
                return
            self._ai_configuring = False
            self._ai_submission = None
            self._settings_generation += 1
            self._ai_uncertain = False
            self._other_save_uncertain = self._visibility_uncertain
            self._ai_baseline = (config['enabled'], config.get('execution_mode', 'background'), config['executable'], config['model'], config['timeout_seconds'])
            self.ai_save.setText('保存 Codex 协助设置')
            self._ai_fields_enabled(True)
            if isinstance(self.chart_revision, int) and result.get('epoch') == self.chart_epoch and result.get('revision') == self.chart_revision + 1:
                self.chart_revision = result['revision']
            value = result.get('result', result)
            project = value.get('codex_project')
            self.current_settings['ai'] = dict(config)
            if isinstance(project, dict) and project.get('status') != 'disabled':
                self.current_settings['codex_project'] = project
            self.show_codex_project(self.current_settings.get('codex_project'), enabled=config['enabled'])
            self.saved(result)
            self.message.setObjectName('Hint')
            from .appearance import assistants_visible
            message = '设置已保存。连接状态见下方；可直接连接或发送。' if config['enabled'] else 'Codex 协助已关闭；已创建的对话项目和接口保留。'
            if config['enabled'] and not assistants_visible(self.current_settings):
                message = '设置已保存。各面板的助手入口仍隐藏；勾选上方“在各面板显示助手操作入口”并保存入口显示，即可从今天、项目或复盘发起讨论。'
            self.message.setText(message)
            if self.codex_connection is not None:
                self.codex_connection.configure(self.current_settings)
                self.show_connection_state(self.codex_connection.snapshot())
            elif config.get('execution_mode') == 'desktop_shared' and config['enabled']:
                self.show_connection_state({'state': 'unknown'})
        def failed(error):
            if self._models_closed:
                return
            self._ai_configuring = False
            code = error.get('code')
            self._ai_uncertain = code in {'connection_lost', 'timeout', 'request_timeout', 'protocol_error', 'connection_error', 'response_limit', 'internal_error'} or (self._ai_uncertain and code not in {'revision_conflict', 'entity_conflict', 'validation'})
            self._other_save_uncertain = self._visibility_uncertain or self._ai_uncertain
            if not self._ai_uncertain: self._ai_submission = None
            self._ai_fields_enabled(not self._ai_uncertain)
            self.ai_save.setEnabled(True)
            self.ai_save.setText('核对上次保存结果' if self._ai_uncertain else '保存 Codex 协助设置')
            if config['enabled']:
                self.codex_project_note.setText('本次设置尚未确认保存。当前填写内容已保留，请检查提示后重试。')
            self.error(error)
        self.bridge.command("configure_codex", {"ai": config}, saved, failed, **options)
