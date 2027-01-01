"""Settings dialog for appearance, business rules and storage."""
from __future__ import annotations

import uuid
import json
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from .appearance import normalize_appearance
from .chart_preferences import CHART_OPTIONS, normalize_chart_preferences
from .gui_theme import available_font_families, apply_appearance, resolved_font_family
from .gui_layout import ActionRow
from .gui_settings_controls import AccentPicker, AppearancePreview, SettingsGroup, SelectableText
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QScrollArea, QFrame,
    QAbstractSpinBox, QLayout, QMessageBox, QPushButton, QSpinBox, QTextBrowser, QVBoxLayout,
    QWidget
)
from .gui_forms import EntityForm, label_status, readable
from .gui_codex_settings import CodexSettingsControls, codex_mcp_config


def fit_input_fields(container):
    """Keep native editors readable when application fonts change."""
    for widget in container.findChildren(QWidget):
        if not isinstance(widget, (QComboBox, QLineEdit, QAbstractSpinBox, QPushButton)):
            continue
        if isinstance(widget, QLineEdit) and isinstance(widget.parentWidget(), (QComboBox, QAbstractSpinBox)):
            continue
        widget.ensurePolished()
        widget.setMinimumHeight(max(widget.sizeHint().height(), widget.fontMetrics().height() + 18))


class SettingsDialog(CodexSettingsControls, QDialog):
    def __init__(self, bridge, capabilities, data_dir, parent=None, on_changed=None):
        super().__init__(parent)
        self.bridge, self.capabilities, self.data_dir, self.on_changed = bridge, capabilities, Path(data_dir), on_changed
        self.codex_connection = getattr(parent, 'codex_connection', None)
        self._owns_codex_connection = self.codex_connection is None
        if self._owns_codex_connection:
            from .gui_codex_connection import CodexConnectionController
            self.codex_connection = CodexConnectionController(data_dir, self, bridge=bridge)
        self.current_settings = {}
        self.display_dirty = False
        self._display_loading = False
        self._display_edit_version = 0
        self._display_snapshot = normalize_appearance()
        self._chart_snapshot = normalize_chart_preferences()
        self._display_saving = False
        self._display_request = None
        self.preferences_epoch = self.preferences_revision = None
        self._models_generation = 0
        self._models_loading = self._models_pending_refresh = self._models_closed = False
        self._models_for_path = None
        self._model_items = []
        self._ai_settings_ready = False
        self._ai_configuring = False
        self._ai_baseline = None
        self._other_save_uncertain = False
        self._ai_uncertain = self._visibility_uncertain = False
        self._settings_generation = 0
        self._visibility_baseline = None
        self._ai_submission = self._visibility_request = None
        self._visibility_pending = False
        self._discard_close = False
        self._visibility_dirty = False
        self.after_close = None
        self.setWindowTitle("设置")
        self.resize(900, 760)
        outer = QVBoxLayout(self)
        heading = QLabel("设置")
        heading.setObjectName("DialogHeading")
        header = QHBoxLayout()
        header.addWidget(heading, 1)
        if callable(getattr(parent, 'open_update', None)):
            self.update_button = QPushButton("版本与更新")
            self.update_button.setAutoDefault(False)
            self.update_button.clicked.connect(lambda: self.leave_for(parent.open_update))
            header.addWidget(self.update_button)
        outer.addLayout(header)
        from .gui_materials import AnimatedTabWidget, TabTransition
        tabs = AnimatedTabWidget()
        outer.addWidget(tabs, 1)
        self.tabs = tabs
        def add_page(widget,title):
            if isinstance(widget,QScrollArea):
                return tabs.addTab(widget,title)
            scroll=QScrollArea();scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setMinimumSize(0,0)
            if widget.layout():widget.layout().setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            scroll.setWidget(widget)
            return tabs.addTab(scroll,title)
        display=QWidget()
        display_layout=QVBoxLayout(display)
        display_layout.setSpacing(8)
        appearance_group=SettingsGroup('外观','明暗与强调色可以分别选择。下方预览不改变已保存的设置。')
        display_layout.addWidget(appearance_group)
        appearance_form=QFormLayout()
        self.theme_picker=QComboBox()
        self.theme_picker.addItem('浅色','light')
        self.theme_picker.addItem('深色','dark')
        appearance_form.addRow('明暗模式',self.theme_picker)
        appearance_group.layout().addLayout(appearance_form)
        accent_title=QLabel('强调色');accent_title.setObjectName('SectionHeading')
        appearance_group.layout().addWidget(accent_title)
        self.accent_picker=AccentPicker()
        appearance_group.layout().addWidget(self.accent_picker)
        self.appearance_preview=AppearancePreview()
        appearance_group.layout().addWidget(self.appearance_preview)
        text_group=SettingsGroup('文字','调整字体和大小；未安装的字体会自动使用本机字体显示。')
        display_layout.addWidget(text_group)
        font_form=QFormLayout()
        self.font_picker=QComboBox()
        self.font_picker.setEditable(False)
        self.font_picker.setMinimumContentsLength(16)
        self.font_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.font_picker.addItem('系统推荐字体','')
        self._installed_font_families=available_font_families()
        for family in self._installed_font_families:
            self.font_picker.addItem(family,family)
        self.font_size=QSpinBox()
        self.font_size.setRange(11,20)
        self.font_size.setValue(13)
        font_form.addRow('字体样式',self.font_picker)
        font_form.addRow('字号',self.font_size)
        text_group.layout().addLayout(font_form)
        self.font_preview=QLabel('字体预览：安排、记录与回顾 · Notes 123')
        self.font_preview.setObjectName('FontPreview')
        self.font_preview.setWordWrap(True)
        text_group.layout().addWidget(self.font_preview)
        self.appearance_note=QLabel('保存后，已经打开的窗口会立即应用。')
        self.appearance_note.setObjectName('Hint')
        self.appearance_note.setWordWrap(True)
        display_layout.addWidget(self.appearance_note)
        self.chart_options_box = SettingsGroup('图表样式','按使用位置选择合适的图表。保存后应用到对应页面。')
        chart_layout = self.chart_options_box.layout()
        chart_form = QFormLayout()
        chart_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        chart_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        self.chart_pickers = {}
        self.chart_labels = {
            'dashboard_today_style': '进度 · 当日计划',
            'dashboard_tasks_style': '进度 · 全部有效任务',
            'review_daily_style': '复盘 · 当日反馈',
            'review_weekly_style': '复盘 · 本周汇总',
            'weekly_style': '复盘 · 每天的情况',
        }
        for key, title in self.chart_labels.items():
            picker = QComboBox()
            picker.setAccessibleName(title + '图表样式')
            for label, value in CHART_OPTIONS[key]:
                picker.addItem(label, value)
            self.chart_pickers[key] = picker
            chart_form.addRow(title, picker)
            picker.currentIndexChanged.connect(lambda _, k=key: self.preview_chart(k))
            picker.currentIndexChanged.connect(self.display_edited)
        self.weekly_chart_style = self.chart_pickers['weekly_style']
        chart_layout.addLayout(chart_form)
        self.chart_preview_button = QPushButton('查看当前样式预览')
        self.chart_preview_button.clicked.connect(self.show_chart_preview)
        chart_actions=ActionRow();chart_actions.addWidget(self.chart_preview_button);chart_layout.addWidget(chart_actions)
        chart_help=QLabel('每处可以单独选择。只改变外观，不改变计划、反馈或统计口径；未反馈不算作失败。')
        chart_help.setWordWrap(True)
        chart_layout.addWidget(chart_help)
        self.chart_preview_note = QLabel()
        self.chart_preview_note.setWordWrap(True)
        chart_layout.addWidget(self.chart_preview_note)
        from .gui_charts import CoverageChart, WeekDaysChart
        self.chart_preview = CoverageChart()
        self.weekly_preview = WeekDaysChart()
        chart_layout.addWidget(self.chart_preview)
        chart_layout.addWidget(self.weekly_preview)
        self.preview_chart('dashboard_today_style')
        display_layout.addWidget(self.chart_options_box)
        self.chart_save=QPushButton('保存显示与图表')
        self.chart_save.setObjectName('Primary');self.chart_save.setEnabled(False)
        self.chart_save.clicked.connect(self.save_chart_style)
        self.display_reload=QPushButton('放弃本页修改并重新读取')
        self.display_reload.clicked.connect(self.reload_display_preferences)
        self.display_actions = ActionRow()
        self.display_actions.addWidget(self.chart_save)
        self.display_actions.addWidget(self.display_reload)
        outer.addWidget(self.display_actions)
        for combo in (self.theme_picker,self.accent_picker,self.font_picker):
            combo.currentIndexChanged.connect(self.display_edited)
        self.font_size.valueChanged.connect(self.display_edited)
        display_layout.addStretch()
        add_page(display,'显示')
        tabs.currentChanged.connect(lambda index: self.display_actions.setVisible(tabs.tabText(index) == '显示'))
        from .gui_timetable_settings import TimetableSettingsPage
        self.timetable_settings = TimetableSettingsPage(bridge, self, on_changed=on_changed)
        tabs.addTab(self.timetable_settings, '课表')

        provider = QWidget()
        provider_root = QVBoxLayout(provider)
        visibility_group=SettingsGroup('助手入口','选择是否在今天、项目和复盘中显示助手操作。手动记录与安排始终可用。')
        provider_root.addWidget(visibility_group)
        provider_layout=visibility_group.layout()
        self.show_assistants = QCheckBox('在各面板显示助手操作入口')
        self.show_assistants.setToolTip('只控制入口显示；不会启用或调用 Codex，也不会取消已有工作。')
        self.show_assistants.toggled.connect(lambda _: setattr(self, '_visibility_dirty', True))
        provider_layout.addWidget(self.show_assistants)
        self.assistant_visibility_save = QPushButton('保存入口显示')
        self.assistant_visibility_save.setEnabled(False)
        self.assistant_visibility_save.clicked.connect(self.save_assistant_visibility)
        visibility_actions=ActionRow();visibility_actions.addWidget(self.assistant_visibility_save);provider_layout.addWidget(visibility_actions)
        visibility_help = QLabel('入口显示与使用授权分别保存。即使隐藏面板中的助手操作，仍可从“更多”打开本页；已有处理记录仍可查看。')
        visibility_help.setWordWrap(True)
        visibility_help.setObjectName('Hint')
        provider_layout.addWidget(visibility_help)
        authorization_group=SettingsGroup('使用授权','先在本机 Codex 登录，再允许协助并保存。')
        provider_root.addWidget(authorization_group)
        provider_layout=authorization_group.layout()
        form = QFormLayout()
        self.ai_enabled = QCheckBox("允许软件使用本机 Codex 辅助处理")
        self.executable = QLineEdit()
        self.executable.setPlaceholderText("留空自动寻找本机 Codex")
        self.model = QComboBox()
        self.model.setEditable(False)
        self.model.addItem('跟随本机 Codex 设置（自动选择）', '')
        self.model.setMinimumContentsLength(16)
        self.model_refresh = QPushButton('刷新可选模型')
        self.model_refresh.clicked.connect(self.refresh_models)
        self.model_refresh.setEnabled(False)
        self.model_note = QLabel('正在读取已保存的选择…')
        self.model_note.setWordWrap(True)
        self.model_note.setObjectName('Hint')
        self._model_debounce = QTimer(self)
        self._model_debounce.setSingleShot(True)
        self._model_debounce.setInterval(600)
        self._model_debounce.timeout.connect(self.refresh_models)
        self.executable.textChanged.connect(self._model_path_changed)
        self.finished.connect(self._model_dialog_finished)
        self.timeout = QSpinBox()
        self.timeout.setRange(10, 900)
        self.timeout.setValue(180)
        self.timeout.setSuffix(" 秒")
        form.addRow(self.ai_enabled)
        self.ai_mode = QComboBox()
        self.ai_mode.addItem('在 Codex 桌面同步显示', 'desktop_shared')
        self.ai_mode.addItem('仅在管理软件中处理', 'background')
        self.ai_mode.setCurrentIndex(1)
        form.addRow('处理方式', self.ai_mode)
        model_row = ActionRow()
        model_row.addWidget(self.model)
        model_row.addWidget(self.model_refresh)
        form.addRow("模型", model_row)
        provider_layout.addLayout(form)
        provider_layout.addWidget(self.model_note)
        self.ai_advanced_toggle = QPushButton('高级连接选项')
        self.ai_advanced_toggle.setCheckable(True)
        self.ai_advanced_toggle.setProperty('disclosure', True)
        advanced_actions=ActionRow();advanced_actions.addWidget(self.ai_advanced_toggle);provider_layout.addWidget(advanced_actions)
        self.ai_advanced = QWidget()
        advanced_form = QFormLayout(self.ai_advanced)
        advanced_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        advanced_form.addRow('Codex 程序位置', self.executable)
        advanced_form.addRow('单次等待上限', self.timeout)
        self.ai_advanced.hide()
        self.ai_advanced_toggle.toggled.connect(self.ai_advanced.setVisible)
        provider_layout.addWidget(self.ai_advanced)
        save = self.ai_save = QPushButton("保存 Codex 协助设置")
        save.setEnabled(False)
        save.setObjectName("Primary")
        save.clicked.connect(self.save_ai)
        authorization_actions=ActionRow();authorization_actions.addWidget(save);provider_layout.addWidget(authorization_actions)
        connection_group=SettingsGroup('连接与对话','查看连接状态，或打开已准备好的对话项目。')
        provider_root.addWidget(connection_group)
        provider_layout=connection_group.layout()
        self.codex_project_note = SelectableText('首次连接或发送时会准备对话项目与业务接口；当前连接状态见下方。')
        self.codex_project_note.setObjectName('Hint')
        provider_layout.addWidget(self.codex_project_note)
        self.codex_open_project = QPushButton('打开 Codex 事务助手')
        self.codex_open_project.setEnabled(False)
        self.codex_open_project.clicked.connect(self.open_codex_project)
        connection_actions=ActionRow();connection_actions.addWidget(self.codex_open_project);provider_layout.addWidget(connection_actions)
        connection_help = QLabel('新对话会通过同一业务服务读取与更新数据，保存结果以业务回执为准。关闭上方开关只停止软件内的后台协助，已创建的 Codex 项目与接口仍然保留。')
        connection_help.setWordWrap(True)
        connection_help.setObjectName('Hint')
        provider_layout.addWidget(connection_help)
        advanced_connection = QPushButton('高级：查看接口配置')
        advanced_connection.setCheckable(True)
        advanced_connection.setProperty('disclosure', True)
        advanced_connection_actions=ActionRow();advanced_connection_actions.addWidget(advanced_connection);provider_layout.addWidget(advanced_connection_actions)
        copy_config = QPushButton('复制当前数据空间的 MCP 配置')
        copy_config.clicked.connect(self.copy_codex_config)
        copy_config.hide()
        advanced_connection.toggled.connect(copy_config.setVisible)
        config_actions=ActionRow();config_actions.addWidget(copy_config);provider_layout.addWidget(config_actions)
        provider_root.addStretch()
        self._provider_tab = add_page(provider, "Codex 协助")
        tabs.currentChanged.connect(self._model_tab_changed)

        rules = QWidget()
        rules_layout = QVBoxLayout(rules)
        note = QLabel("规则决定容量、保护时间和警戒方式。定时任务由独立业务服务运行，关闭界面不影响服务中已配置的任务；计算机关闭期间不执行。")
        note.setWordWrap(True)
        rules_layout.addWidget(note)
        self.rules = QListWidget()
        rules_layout.addWidget(self.rules, 1)
        row = ActionRow()
        for label, kind in (("新建规则", "rule"), ("新建定时任务", "schedule")):
            button = QPushButton(label)
            button.clicked.connect(lambda _, k=kind: self.edit_rule(kind=k))
            row.addWidget(button)
        edit = QPushButton("编辑选中项")
        edit.clicked.connect(lambda: self.edit_rule())
        row.addWidget(edit)
        rules_layout.addWidget(row)
        # Advanced maintenance stays available without becoming daily navigation.

        modules = QWidget()
        modules_layout = QVBoxLayout(modules)
        module_note = QLabel("扩展字段、规则、流程和业务类型在已有入口内呈现。停用后历史数据仍可读取。模块文件只能声明已支持的能力。")
        module_note.setWordWrap(True)
        modules_layout.addWidget(module_note)
        self.modules = QListWidget()
        modules_layout.addWidget(self.modules, 1)
        row = ActionRow()
        install = QPushButton("从文件安装模块")
        install.clicked.connect(self.install_module)
        disable = QPushButton("停用选中模块")
        disable.clicked.connect(self.disable_module)
        row.addWidget(install)
        row.addWidget(disable)
        modules_layout.addWidget(row)
        # Module definitions are not a list of everyday user actions.

        data = QWidget()
        data_root = QVBoxLayout(data)
        self._storage_generation = 0
        backup_group = SettingsGroup('完整增量备份', '每次保存数据库和资料清单，相同内容在备份目录中只存一份。建议另选磁盘。')
        data_root.addWidget(backup_group)
        data_layout = backup_group.layout()
        self.backup_button = QPushButton("创建增量备份")
        self.backup_button.setObjectName('Primary')
        self.backup_button.clicked.connect(self.backup)
        refresh = QPushButton('刷新备份状态')
        refresh.clicked.connect(self.refresh_storage_overview)
        backup_actions = ActionRow()
        backup_actions.addWidget(self.backup_button)
        backup_actions.addWidget(refresh)
        data_layout.addWidget(backup_actions)
        self.backup_cache = QCheckBox('包含可重建解析缓存')
        self.backup_references = QCheckBox('复制外部路径引用的文件')
        data_layout.addWidget(self.backup_cache)
        data_layout.addWidget(self.backup_references)
        self.storage_note = SelectableText('备份状态待核验')
        data_layout.addWidget(self.storage_note)
        self.data_result = QTextBrowser()
        data_layout.addWidget(self.data_result)
        self.data_result.hide()
        self.data_result.setMaximumHeight(150)

        verify = SettingsGroup('核验与恢复', '抽查只检查部分内容。恢复演练会验证完整快照，正式恢复请使用新目录。')
        data_root.addWidget(verify)
        audit_actions = ActionRow()
        for label, mode in [('抽查备份', 'sample'), ('全量核验备份', 'full'), ('恢复演练并重新关联','rehearse')]:
            button = QPushButton(label)
            button.clicked.connect(lambda _, selected=mode: self.audit_backup(selected))
            audit_actions.addWidget(button)
        restore = QPushButton("恢复备份到新目录")
        restore.clicked.connect(self.restore)
        audit_actions.addWidget(restore)
        verify.layout().addWidget(audit_actions)

        location_group = SettingsGroup('资料位置')
        data_root.addWidget(location_group)
        location_group.layout().addWidget(SelectableText(f"当前数据位置\n{self.data_dir}"))
        from .gui_library import open_library
        originals = QPushButton('打开原文件目录')
        originals.clicked.connect(lambda:open_library(self.bridge,self,originals,None,self.error))
        review_originals = QPushButton('核对未登记原文件')
        review_originals.clicked.connect(self.review_originals)
        original_actions = ActionRow()
        original_actions.addWidget(originals)
        original_actions.addWidget(review_originals)
        location_group.layout().addWidget(original_actions)

        cleanup = SettingsGroup('存储与清理', '移入回收站后可还原。仅清理本地文件会保留记录。永久删除前请逐件核对关联和已验证备份。')
        data_root.addWidget(cleanup)
        storage_button = QPushButton('存储与清理')
        storage_button.clicked.connect(self.open_storage)
        prune = QPushButton('清理备份快照')
        prune.setObjectName('Danger')
        prune.clicked.connect(lambda: self.audit_backup('prune'))
        cleanup_actions = ActionRow()
        cleanup_actions.addWidget(storage_button)
        cleanup_actions.addWidget(prune)
        cleanup.layout().addWidget(cleanup_actions)
        maintenance_group=SettingsGroup('高级维护','规则和扩展适合需要进一步定制时使用。')
        data_root.addWidget(maintenance_group)
        data_layout=maintenance_group.layout()
        advanced = QPushButton('高级规则与扩展')
        advanced.setCheckable(True)
        advanced.setProperty('disclosure', True)
        maintenance_actions=ActionRow();maintenance_actions.addWidget(advanced);data_layout.addWidget(maintenance_actions)
        advanced_tabs = AnimatedTabWidget()
        advanced_tabs.addTab(rules, '规则')
        advanced_tabs.addTab(modules, '扩展')
        self.advanced_tabs = advanced_tabs
        advanced_tabs.setVisible(False)
        advanced.toggled.connect(advanced_tabs.setVisible)
        data_layout.addWidget(advanced_tabs)
        data_root.addStretch()
        self._data_tab = add_page(data, '数据与高级')
        tabs.currentChanged.connect(lambda index: self.refresh_storage_overview() if index == self._data_tab else None)
        from .gui_agent_connections import AgentConnectionsPage
        self.agent_connections = AgentConnectionsPage(data_dir, self)
        add_page(self.agent_connections, "助手连接")
        self.tab_transition = TabTransition(tabs)
        self.advanced_tab_transition = TabTransition(advanced_tabs)

        # Connection progress and the next action must remain visible even when
        # large fonts make the provider settings taller than the scroll page.
        # Keep this separate from save errors in the other settings tabs.
        self.codex_bridge_note = QLabel('Codex 连接：启用并保存设置后可查看状态或连接。')
        self.codex_bridge_note.setTextFormat(Qt.TextFormat.PlainText)
        self.codex_bridge_note.setWordWrap(True)
        self.codex_bridge_note.setObjectName('Notice')
        self.codex_bridge_note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.codex_bridge_note)
        self.message = QLabel()
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        actions = QHBoxLayout()
        self.codex_bridge_start = QPushButton('连接 Codex')
        self.codex_bridge_start.clicked.connect(self.launch_codex_desktop)
        actions.addWidget(self.codex_bridge_start)
        actions.addStretch()
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        close.rejected.connect(self.reject)
        actions.addWidget(close)
        outer.addLayout(actions)
        self.ai_mode.currentIndexChanged.connect(self.show_codex_mode)
        tabs.currentChanged.connect(self.show_codex_mode)
        self.show_codex_mode()
        if self.codex_connection is not None:
            self.codex_connection.changed.connect(self.show_connection_state)
            self.show_connection_state(self.codex_connection.snapshot())
        for editor_form in (appearance_form,font_form,chart_form,form,advanced_form):
            editor_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            editor_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        from .gui_theme import bind_theme
        bind_theme(self,self.fit_settings_fields)
        self.fit_settings_fields()
        self.load()

        from .gui_tutorials import install_dialog_tutorial
        install_dialog_tutorial(self, 'settings')

    def _ai_values(self):
        return (self.ai_enabled.isChecked(), self.ai_mode.currentData(),
                self.executable.text().strip(), self.model.currentData() or '', self.timeout.value())

    def unsaved_sections(self):
        sections = []
        selection = self._display_selection()
        if self.display_dirty and (any(value != self._display_snapshot.get(key) for key, value in selection['appearance'].items())
                                   or selection['charts'] != self._chart_snapshot):
            sections.append('显示与图表')
        if self._visibility_dirty and self.show_assistants.isChecked() != self._visibility_baseline: sections.append('助手入口显示')
        if self._ai_baseline is not None and self._ai_values() != self._ai_baseline:
            sections.append('Codex 协助授权与连接设置')
        return sections

    def _allow_settings_close(self):
        if self._display_saving or self._ai_configuring or self._visibility_pending or self._display_request is not None or self._ai_submission is not None or self._visibility_request is not None:
            self.message.setText('请先等待保存结束或核对上次保存结果，再关闭设置。')
            return False
        sections = self.unsaved_sections()
        if not sections or self._discard_close: return True
        box = QMessageBox(self); box.setWindowTitle('设置尚未保存')
        box.setText('这些分区有未保存的修改：\n' + '、'.join(sections))
        box.addButton('返回保存', QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton('放弃未保存修改', QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton('继续编辑', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep); box.exec()
        return box.clickedButton() == discard

    def leave_for(self, action):
        # A pending save or an unsaved edit must guard every exit. The main
        # window opens the requested page after the modal event loop returns.
        if self._allow_settings_close():
            self.after_close = action
            super().reject()

    def reject(self):
        if self._allow_settings_close(): super().reject()

    def closeEvent(self, event):
        event.ignore(); self.reject()

    def fit_settings_fields(self):
        # Scroll pages keep the content's natural height; font changes must
        # never squeeze edit fields below their text and padding.
        fit_input_fields(self)
        scale=max(1,self.fontMetrics().height()/18)
        self.appearance_preview.setMaximumWidth(round(440*scale))
        self.font_preview.setMaximumWidth(round(540*scale))
        self.font_picker.setMaximumWidth(round(320*scale))
        self.model.setMaximumWidth(round(360*scale))
        self.executable.setMinimumWidth(0)
        self.executable.setMaximumWidth(round(420*scale))
        if hasattr(self,'accent_picker'):
            self.display_edited(update_dirty=False)
        for index in range(self.tabs.count()):
            page=self.tabs.widget(index)
            if isinstance(page,QScrollArea) and page.widget():
                page.widget().updateGeometry()

    def error(self, error):
        self.message.setObjectName("Error")
        self.message.setText(error.get("message", str(error)))

    def load(self):
        self._settings_generation += 1
        generation = self._settings_generation
        def loaded(result):
            if self._models_closed or generation != self._settings_generation:
                return
            self.current_settings = result.get("settings", {})
            if not self.display_dirty and not self._display_saving and self._display_request is None:
                self.set_display_preferences(result)
            if not self._visibility_dirty and self._visibility_request is None:
                from .appearance import assistants_visible
                self.show_assistants.blockSignals(True)
                self.show_assistants.setChecked(assistants_visible(self.current_settings))
                self.show_assistants.blockSignals(False)
                self._visibility_baseline = self.show_assistants.isChecked()
            config = self.current_settings.get("ai", {})
            if self.codex_connection is not None:
                self.codex_connection.configure(self.current_settings)
            self.show_codex_project(self.current_settings.get("codex_project"), enabled=config.get("enabled", False))
            preserve_ai = self._ai_submission is not None or (self._ai_baseline is not None and self._ai_values() != self._ai_baseline)
            if not preserve_ai:
                self.ai_enabled.setChecked(config.get("enabled", False))
                self.ai_mode.setCurrentIndex(max(0, self.ai_mode.findData(config.get("execution_mode", "background"))))
                self.executable.blockSignals(True)
                self.executable.setText(config.get("executable") or "")
                self.executable.blockSignals(False)
                self._replace_model_choices([], config.get("model") or "")
                self.timeout.setValue(config.get("timeout_seconds", 180))
                self._ai_baseline = self._ai_values()
            self._ai_settings_ready = True
            self.ai_save.setEnabled(not self._ai_configuring)
            self.assistant_visibility_save.setEnabled(not self._visibility_pending)
            self.model_refresh.setEnabled(not self._ai_configuring and not self._ai_uncertain and not self._models_loading)
            self.model_note.setText('进入 Codex 协助后读取可选模型；原选择会保留。')
            self._model_tab_changed(self.tabs.currentIndex())
            self.modules.clear()
            modules = result.get("modules", [])
            if isinstance(modules, dict):
                modules = list(modules.values())
            for module in modules:
                manifest = module.get("manifest", module)
                item = QListWidgetItem(f"{manifest.get('label', manifest.get('name', manifest.get('id', '扩展')))} · 版本 {manifest.get('version', 1)}\n{'已启用' if module.get('enabled', True) else '已停用'}")
                item.setData(Qt.ItemDataRole.UserRole, module)
                self.modules.addItem(item)
        self.bridge.query("settings", loaded, self.error)
        self.load_rules()

    def load_rules(self):
        def loaded(result):
            self.rules.clear()
            for entity in result.get("items", []):
                item = QListWidgetItem(f"{entity['title']}\n{'定时任务' if entity['type'] == 'schedule' else '规则'} · {label_status(entity.get('status'))}")
                item.setData(Qt.ItemDataRole.UserRole, entity)
                self.rules.addItem(item)
            if result.get("next_offset") is not None:
                self.message.setText("当前展示前 100 条规则；更多内容可通过全局搜索定位。")
        self.bridge.query("list", loaded, self.error, types=["rule", "schedule"], limit=100)

    def copy_codex_config(self):
        try:
            text = codex_mcp_config(self.data_dir)
        except (OSError, ValueError) as exc:
            self.error({"message": str(exc)})
            return
        QApplication.clipboard().setText(text)
        self.message.setText("当前数据空间的接口配置已复制，不包含连接令牌。添加后，新对话先调用 begin_context。")

    def focus_chart(self, key):
        picker = self.chart_pickers.get(key, self.weekly_chart_style)
        for index in range(self.tabs.count()):
            if self.tabs.tabText(index) == '显示':
                self.tabs.setCurrentIndex(index)
                page = self.tabs.widget(index)
                QTimer.singleShot(0, lambda: page.ensureWidgetVisible(picker, 0, 60))
                break
        self.preview_chart(key if key in self.chart_pickers else 'weekly_style')
        picker.setFocus()

    def preview_chart(self, key):
        if not hasattr(self, 'chart_preview'):
            return
        self._chart_preview_key = key
        style = self.chart_pickers[key].currentData()
        self.chart_preview_note.setText(self.chart_labels[key] + ' · 虚构示例预览（保存后应用）')
        weekly = key == 'weekly_style'
        self.chart_preview.setVisible(not weekly)
        self.weekly_preview.setVisible(weekly)
        if weekly:
            self.weekly_preview.set_style(style)
            self.weekly_preview.set_days([
                {'date': '2030-01-07', 'has_plan': True, 'summary': {'total': 4, 'done': 2, 'incomplete': 1, 'unreported': 1}},
                {'date': '2030-01-08', 'has_plan': True, 'summary': {'total': 3, 'done': 1, 'unreported': 2}},
                {'date': '2030-01-09', 'has_plan': False, 'summary': {}},
            ])
        else:
            self.chart_preview.set_style(style)
            self.chart_preview.set_summary({'total': 8, 'done': 4, 'incomplete': 1, 'unreported': 3}, denominator='示例事项')

    def show_chart_preview(self):
        page = self.tabs.currentWidget()
        if isinstance(page, QScrollArea):
            page.ensureWidgetVisible(self.chart_preview_note, 0, 20)

    def save_assistant_visibility(self):
        if not self.assistant_visibility_save.isEnabled():
            return
        selected = self.show_assistants.isChecked()
        if self._visibility_request is None:
            self._visibility_request = (selected, {'request_id': str(uuid.uuid4()), 'epoch': self.bridge.epoch, 'expected_revision': self.bridge.revision})
        selected, options = self._visibility_request
        self._visibility_pending = True
        self.assistant_visibility_save.setEnabled(False)
        self.show_assistants.setEnabled(False)
        def saved(result):
            if self._models_closed:
                return
            self._visibility_request = None
            self._settings_generation += 1
            self._visibility_pending = self._visibility_uncertain = False
            self._other_save_uncertain = self._ai_uncertain
            self.assistant_visibility_save.setEnabled(True)
            self.show_assistants.setEnabled(True)
            self.current_settings.setdefault('appearance', {})['show_assistants'] = selected
            self._display_snapshot['show_assistants'] = selected
            self._visibility_baseline = selected
            self._visibility_dirty = self.show_assistants.isChecked() != selected
            self.assistant_visibility_save.setText('保存入口显示')
            # An unrelated preference saved by this window can safely advance
            # its snapshot only if no other revision intervened.
            if isinstance(self.chart_revision, int) and result.get('epoch') == self.chart_epoch and result.get('revision') == self.chart_revision + 1:
                self.chart_revision = result['revision']
            self.saved(result)
            self.message.setText('助手入口显示已保存。使用授权请在下方单独设置。')
        def failed(error):
            if self._models_closed:
                return
            self._visibility_pending = False
            code = error.get('code')
            self._visibility_uncertain = code in {'connection_lost', 'timeout', 'request_timeout', 'protocol_error', 'connection_error', 'response_limit', 'internal_error'} or (self._visibility_uncertain and code not in {'revision_conflict', 'entity_conflict', 'validation'})
            self._other_save_uncertain = self._visibility_uncertain or self._ai_uncertain
            if not self._visibility_uncertain: self._visibility_request = None
            self.assistant_visibility_save.setEnabled(True)
            self.show_assistants.setEnabled(not self._visibility_uncertain)
            self.assistant_visibility_save.setText('核对上次保存结果' if self._visibility_uncertain else '保存入口显示')
            self.error(error)
        self.bridge.command('settings', {'settings': {'appearance': {'show_assistants': selected}}}, saved, failed, **options)

    def set_display_preferences(self, result):
        settings=result.get('settings',{})
        value=normalize_appearance(settings.get('appearance'))
        self._display_loading=True
        self._display_snapshot=value
        self.chart_epoch,self.chart_revision=result.get('epoch'),result.get('revision')
        self.theme_picker.setCurrentIndex(max(0,self.theme_picker.findData(value['theme'])))
        self.accent_picker.setCurrentIndex(max(0,self.accent_picker.findData(value['accent'])))
        index=self.font_picker.findData(value['font_family'])
        if index<0:
            self.font_picker.addItem(value['font_family']+'（本机未安装，保留选择）',value['font_family'])
            index=self.font_picker.count()-1
        self.font_picker.setCurrentIndex(index)
        self.font_size.setValue(value['font_size'])
        charts = normalize_chart_preferences(settings.get('charts'))
        self._chart_snapshot = dict(charts)
        for key, picker in self.chart_pickers.items():
            picker.blockSignals(True)
            picker.setCurrentIndex(picker.findData(charts[key]))
            picker.blockSignals(False)
        self.preview_chart(self._chart_preview_key)
        self.display_dirty=False
        self._display_loading=False
        self._display_edit_version+=1
        self.chart_save.setEnabled(True)
        self.display_edited(update_dirty=False)

    def display_edited(self, *_args, update_dirty=True):
        if self._display_loading:
            return
        if update_dirty:
            self.display_dirty=True
            self._display_edit_version+=1
        value=normalize_appearance({'theme':self.theme_picker.currentData() or 'light',
            'accent':self.accent_picker.currentData(),
            'font_family':self.font_picker.currentData() or '', 'font_size':self.font_size.value()})
        self.accent_picker.set_theme(value['theme'])
        self.appearance_preview.set_appearance(value)
        family=resolved_font_family(value)
        escaped=family.replace('\\','\\\\').replace('"','\\"')
        self.font_preview.setStyleSheet('QLabel#FontPreview {font-family: "'+escaped+'"; font-size: '+str(value['font_size'])+'px;}')
        missing=value['font_family'] and value['font_family'] not in self._installed_font_families
        note='本机未安装原字体，显示时使用系统字体；原选择仍会保留。' if missing else '保存后，已经打开的窗口会立即应用。'
        self.appearance_note.setText(note+(' 本页有尚未保存的修改。' if self.display_dirty else ''))

    def reload_display_preferences(self):
        if self._display_saving or self._display_request is not None:
            return
        def loaded(result):
            if self._models_closed:
                return
            self.current_settings=result.get('settings',{})
            self.set_display_preferences(result)
        self.bridge.query('settings',loaded,self.error)

    def _display_selection(self):
        return {'appearance': {'theme': self.theme_picker.currentData(),
                               'accent': self.accent_picker.currentData(),
                               'font_family': self.font_picker.currentData() or '',
                               'font_size': self.font_size.value()},
                'charts': {key: picker.currentData() for key, picker in self.chart_pickers.items()}}

    def _display_save_controls(self, busy, *, uncertain=False):
        self._display_saving = busy
        self.chart_save.setEnabled(not busy)
        self.chart_save.setText('核对并重试原保存' if uncertain else '保存显示与图表')
        self.display_reload.setEnabled(not busy and not uncertain)
        for widget in (self.theme_picker, self.accent_picker, self.font_picker, self.font_size, *self.chart_pickers.values()):
            widget.setEnabled(not uncertain)

    def _display_saved(self, result, request):
        if self._models_closed:
            return
        # Preserve edits made while the read/save was in flight, but refresh
        # untouched controls so a later save cannot undo another window's work.
        current = self._display_selection()
        edited = {group: {key: value for key, value in values.items()
                          if value != request['selection'][group][key]}
                  for group, values in current.items()}
        confirmed = result.get('result', {}).get('settings')
        if confirmed is None:
            confirmed = {group: {**values, **request['payload']['settings'].get(group, {})}
                         for group, values in request['latest'].items()}
        self._display_request = None
        self._display_save_controls(False)
        self.set_display_preferences({'settings': confirmed, 'epoch': result['epoch'], 'revision': result['revision']})
        self._display_loading = True
        for key, value in edited['appearance'].items():
            widget = {'theme': self.theme_picker, 'accent': self.accent_picker, 'font_family': self.font_picker, 'font_size': self.font_size}[key]
            if key == 'font_size':
                widget.setValue(value)
            else:
                widget.setCurrentIndex(widget.findData(value))
        for key, value in edited['charts'].items():
            self.chart_pickers[key].setCurrentIndex(self.chart_pickers[key].findData(value))
        self._display_loading = False
        selection = self._display_selection()
        self.display_dirty = (any(value != self._display_snapshot[key] for key, value in selection['appearance'].items())
                              or selection['charts'] != self._chart_snapshot)
        self.display_edited(update_dirty=False)
        apply_appearance(QApplication.instance(), self._display_snapshot)
        self.saved(result)

    def _send_display_request(self):
        request = self._display_request
        self._display_save_controls(True, uncertain=request.get('uncertain', False))
        def failed(error):
            if self._models_closed:
                return
            uncertain = request.get('uncertain', False) or error.get('code') in {
                'connection_lost', 'protocol_error', 'response_limit', 'storage_error'}
            if uncertain:
                request['uncertain'] = True
            else:
                self._display_request = None
            self._display_save_controls(False, uncertain=uncertain)
            self.error(error)
            self.appearance_note.setText(
                '保存结果待确认。原选择和请求已保留；请点击“核对并重试原保存”，确认前不能修改或重新读取。'
                if uncertain else '本次未保存，选择已保留。再次保存会重新核对最新设置；同一字段有冲突时不会覆盖。')
        self.bridge.command('settings', request['payload'],
                            lambda result: self._display_saved(result, request), failed,
                            request_id=request['request_id'], epoch=request['epoch'],
                            expected_revision=request['revision'])

    def save_chart_style(self):
        if self._models_closed or self._display_saving or not self.chart_save.isEnabled():
            return
        if self._display_request is not None:
            self._send_display_request()
            return
        selection = self._display_selection()
        baseline = {'appearance': dict(self._display_snapshot), 'charts': dict(self._chart_snapshot)}
        expected_epoch = self.chart_epoch
        changed = {group: {key: value for key, value in values.items() if value != baseline[group][key]}
                   for group, values in selection.items()}
        self._display_save_controls(True)
        self.message.setText('正在核对最新显示设置…')
        def failed(error):
            if self._models_closed:
                return
            self._display_save_controls(False)
            self.error(error)
            self.appearance_note.setText('本页选择已保留；尚未发送保存请求。')
        def loaded(result):
            if self._models_closed:
                return
            if result.get('epoch') != expected_epoch:
                failed({'message': '数据空间已经切换，未保存显示设置。请重新打开设置后核对；当前选择保留。'})
                return
            settings = result.get('settings', {})
            latest = {'appearance': normalize_appearance(settings.get('appearance')),
                      'charts': normalize_chart_preferences(settings.get('charts'))}
            labels = {'theme': '明暗模式', 'accent': '强调色', 'font_family': '字体样式', 'font_size': '字号', **self.chart_labels}
            conflicts = [labels[key] for group, values in changed.items() for key, value in values.items()
                         if latest[group][key] not in (baseline[group][key], value)]
            if conflicts:
                failed({'message': '这些显示设置已在其他入口修改：' + '、'.join(conflicts)
                                   + '。你的选择已保留，未覆盖；请核对后决定是否放弃本页修改并重新读取。'})
                return
            patch = {group: {key: value for key, value in values.items() if value != latest[group][key]}
                     for group, values in changed.items()}
            request = {'selection': selection, 'latest': latest,
                       'payload': {'settings': {group: values for group, values in patch.items() if values}},
                       'epoch': expected_epoch, 'revision': result['revision'], 'request_id': str(uuid.uuid4())}
            if not request['payload']['settings']:
                self._display_saved({'epoch': expected_epoch, 'revision': result['revision'],
                                     'result': {'settings': settings}}, request)
                self.message.setText('本次无需重复写入；读取期间的新选择仍未保存。' if self.display_dirty
                                     else '所选显示设置已经保存，无需重复写入。')
                return
            self._display_request = request
            self._send_display_request()
        self.bridge.query('settings', loaded, failed)

    def saved(self, result):
        self.message.setText("已保存。")
        if self.on_changed:
            self.on_changed()

    def edit_rule(self, kind=None):
        entity = None
        if kind is None:
            item = self.rules.currentItem()
            if item is None:
                self.message.setText("请先选择一条规则或定时任务。")
                return
            entity = item.data(Qt.ItemDataRole.UserRole)
            kind = entity["type"]
        dialog = EntityForm(self.bridge, self.capabilities, self, entity=entity, default_type=kind, on_saved=lambda _: self.load_rules())
        dialog.exec()

    def install_module(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择扩展模块定义", "", "模块定义 (*.json)")
        if not path:
            return
        try:
            if Path(path).stat().st_size > 262144:
                raise ValueError("模块定义超过 256 KB，请先检查文件。")
            manifest = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            summary = f"{manifest.get('label', manifest.get('id', '模块'))} · 版本 {manifest.get('version', '?')}\n新增类型 {len(manifest.get('types', []))}，字段 {len(manifest.get('fields', []))}，规则 {len(manifest.get('rules', []))}，流程 {len(manifest.get('workflows', []))}"
            if QMessageBox.question(self, "安装模块", summary + "\n\n安装此模块？") != QMessageBox.StandardButton.Yes:
                return
            self.bridge.command("install_module", {"manifest": manifest}, lambda _: self.module_changed(), self.error)
        except (OSError, ValueError, TypeError) as exc:
            self.error({"message": str(exc)})

    def disable_module(self):
        item = self.modules.currentItem()
        if item is None:
            self.message.setText("请先选择一个模块。")
            return
        module = item.data(Qt.ItemDataRole.UserRole)
        identifier = module.get("id") or module.get("manifest", {}).get("id")
        self.bridge.command("disable_module", {"id": identifier}, lambda _: self.module_changed(), self.error)

    def module_changed(self):
        self.load()
        self.saved({})

    def refresh_storage_overview(self):
        if self._models_closed:
            return
        from .gui_storage import overview_text
        self._storage_generation += 1
        generation = self._storage_generation
        self.storage_note.setText('正在读取备份与演练记录…')
        def display(result):
            if not self._models_closed and generation == self._storage_generation:
                self.storage_note.setText(overview_text(result))
        self.bridge.query('storage_overview', display, lambda error: display(None))

    def open_storage(self):
        from .gui_storage import StorageDialog
        StorageDialog(self.bridge,self).exec()
        self.refresh_storage_overview()

    def _storage_result(self, message):
        if self._models_closed:
            return
        self.data_result.setPlainText(message)
        self.data_result.show()
        self.tabs.widget(self._data_tab).ensureWidgetVisible(self.data_result)
        self.refresh_storage_overview()

    def review_originals(self):
        from .gui_academic import OriginalsDialog
        OriginalsDialog(self.bridge,self).exec()

    def backup(self):
        target = QFileDialog.getExistingDirectory(self, "选择备份内容池目录（建议另一块磁盘）")
        if not target:
            return
        import os
        if os.stat(target).st_dev == self.data_dir.stat().st_dev and QMessageBox.question(
                self, '确认同盘备份', '备份与正式数据在同一卷。该磁盘故障可能同时损坏两份数据。继续使用所选目录？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.data_result.show()
        self.backup_button.setEnabled(False)
        self.data_result.setPlainText("正在建立一致快照并核验资料…")
        def finished(message):
            if not self._models_closed:
                self.backup_button.setEnabled(True)
                self._storage_result(message)
        self.bridge.command("backup", {"target_dir":target,"include_cache":self.backup_cache.isChecked(),
            "include_references":self.backup_references.isChecked()}, lambda r: finished("备份结果\n" + readable(r.get("result", r))),
            lambda e: finished(e.get('message','备份结果待核验')))

    def audit_backup(self, mode):
        path = QFileDialog.getExistingDirectory(self, '选择备份快照目录')
        if not path:
            return
        show = lambda result: self._storage_result(readable(result.get('result', result)))
        if mode=='rehearse':
            parent=QFileDialog.getExistingDirectory(self,'选择临时恢复演练目录，演练结束后回收副本')
            if parent:
                self.data_result.show()
                self.data_result.setPlainText('正在隔离恢复并核对本库快照，成功后更新关联…')
                self.bridge.command('rehearse_backup',{'path':path,'work_parent':parent},
                    lambda r:self._storage_result('恢复演练通过，已关联所选快照。'),
                    lambda e:self._storage_result(e.get('message','请刷新核对演练回执。')))
            return
        if mode != 'prune':
            self.bridge.query('verify_backup', show, self.error, path=path, sample=20 if mode == 'sample' else None)
            return
        params = {'target_dir': str(Path(path).parent.parent), 'snapshots': [Path(path).name]}
        def preview(result):
            if QMessageBox.question(self, '删除所选备份快照',
                    f"删除此快照并回收 {result['objects']} 个无引用对象（{result['object_bytes']:,} 字节）？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                self.bridge.command('prune_backup', {**params, 'confirm': True}, show, self.error)
        self.bridge.query('preview_backup_prune', preview, self.error, **params)

    def restore(self):
        path = QFileDialog.getExistingDirectory(self, "选择已有备份目录")
        if not path:
            return
        target = QFileDialog.getExistingDirectory(self, "选择存放恢复数据的上级目录")
        if not target:
            return
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "恢复到新目录", "新数据目录名称", text="恢复的数据")
        if not ok or not name.strip():
            return
        if Path(name).name != name or name in (".", ".."):
            self.error({"message": "请只填写新目录名称。"})
            return
        target_dir = str(Path(target) / name)
        self.data_result.show()
        self.data_result.setPlainText("正在核验备份并恢复到新目录…")
        self.bridge.command("restore_backup", {"path": path, "target_dir": target_dir,"summary_only":True}, lambda r: self._storage_result("恢复结果\n" + readable(r.get("result", r)) + f"\n\n恢复的数据位置：{target_dir}\n关闭当前窗口后，可用启动器选择这个数据位置。"),
            lambda e: self._storage_result(e.get("message", "恢复结果待核验")))
