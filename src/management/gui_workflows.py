"""Job, artifact and habit dialogs and workflow launchers."""
from __future__ import annotations

import csv
import io
import uuid
import html
import json
from PySide6.QtCore import QTime, QDate, Qt, QTimer
from .gui_layout import ActionRow
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QTimeEdit, QSplitter,
    QTextBrowser, QTextEdit, QVBoxLayout, QWidget
)
from .gui_forms import EntityForm, EntityPicker, FormDialog, label_status, readable
from .gui_settings import SettingsDialog, fit_input_fields
from .gui_codex_settings import codex_mcp_config
from .gui_plan_dialog import PlanDialog
from .gui_assistant import AssistanceDialog


class JobsDialog(QDialog):
    def __init__(self, bridge, parent=None, on_changed=None):
        super().__init__(parent)
        self.bridge, self.on_changed = bridge, on_changed
        self.detail_generation = 0
        self.full_job = {}
        self.offset, self.next_offset, self.loading = 0, None, False
        self.setWindowTitle("后台事项与结果")
        self.resize(970, 630)
        layout = QVBoxLayout(self)
        heading = QLabel("后台事项与结果")
        heading.setObjectName("DialogHeading")
        layout.addWidget(heading)
        explanation = QLabel("这里保留处理进度、失败原因和未采用的候选。取消后，迟到结果不会被采用。")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        split = QSplitter()
        self.list = QListWidget()
        self.list.setMinimumWidth(260)
        self.list.currentItemChanged.connect(self.show_job)
        split.addWidget(self.list)
        self.detail = QTextBrowser()
        split.addWidget(self.detail)
        split.setStretchFactor(1, 1)
        layout.addWidget(split, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setObjectName("Error")
        layout.addWidget(self.message)
        actions = ActionRow()
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        self.cancel = QPushButton("取消此处理")
        self.cancel.clicked.connect(self.cancel_job)
        self.apply = QPushButton("采用候选变更")
        self.apply.setObjectName("Primary")
        self.apply.clicked.connect(self.apply_job)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        for widget in (refresh, self.cancel, self.apply):
            actions.addWidget(widget)
        actions.addStretch()
        self.previous = QPushButton("上一页")
        self.previous.clicked.connect(self.previous_page)
        self.next = QPushButton("下一页")
        self.next.clicked.connect(self.next_page)
        actions.addWidget(self.previous)
        actions.addWidget(self.next)
        actions.addWidget(close)
        layout.addWidget(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self):
        if self.loading:
            return
        self.loading = True
        selected = self.current().get("id")
        def loaded(result):
            self.loading = False
            self.next_offset = result.get("next_offset")
            self.previous.setEnabled(self.offset > 0)
            self.next.setEnabled(self.next_offset is not None)
            self.list.blockSignals(True)
            self.list.clear()
            index = 0
            for i, job in enumerate(result.get("items", [])):
                description = job.get("input", {}).get("prompt") or job.get("title") or job.get("kind", "后台处理")
                item = QListWidgetItem(f"{str(description)[:55]}\n{label_status(job.get('status'))} · {job.get('created_at', '')[:16]}")
                item.setData(Qt.ItemDataRole.UserRole, job)
                self.list.addItem(item)
                if job.get("id") == selected:
                    index = i
            if self.list.count():
                self.list.setCurrentRow(index)
            self.list.blockSignals(False)
            if self.list.count():
                self.show_job()
            else:
                self.detail.setPlainText("还没有后台事项。\n\n从“让 Codex 协助”开始，结果会保留在这里。")
                self.apply.setEnabled(False)
                self.cancel.setEnabled(False)
        self.bridge.query("jobs", loaded, self.error, limit=50, offset=self.offset)

    def previous_page(self):
        self.offset = max(0, self.offset - 50)
        self.refresh()

    def next_page(self):
        if self.next_offset is not None:
            self.offset = self.next_offset
            self.refresh()

    def current(self):
        item = self.list.currentItem()
        summary = item.data(Qt.ItemDataRole.UserRole) if item else {}
        if self.full_job.get("id") == summary.get("id") and self.full_job.get("status") == summary.get("status"):
            return self.full_job
        return summary

    def show_job(self, *_):
        job = self.current()
        if not job:
            return
        if not job.get("detail_required"):
            if self.full_job.get("id") == job.get("id") and self.full_job.get("status") == job.get("status"):
                return
            self.full_job = job
            self.render_job(job)
            return
        self.detail_generation += 1
        generation = self.detail_generation
        self.apply.setEnabled(False)
        self.cancel.setEnabled(False)
        self.detail.setPlainText("正在读取完整处理结果…")
        def loaded(result):
            if generation != self.detail_generation:
                return
            detail = result["job"]
            selected = self.list.currentItem()
            if selected is None or selected.data(Qt.ItemDataRole.UserRole).get("id") != detail["id"]:
                return
            self.full_job = detail
            self.render_job(detail)
        self.bridge.query("job", loaded, self.error, id=job["id"])

    def render_job(self, job):
        result = job.get("result") or job.get("proposal") or {}
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                result = {"summary": result}
        if isinstance(result.get("proposal"), dict):
            result = result["proposal"]
        lines = [f"<h2>{html.escape(label_status(job.get('status')))}</h2>"]
        if job.get("input", {}).get("prompt"):
            lines.append(f"<p>{html.escape(job['input']['prompt'])}</p>")
        if job.get("error"):
            lines.append(f"<h3>需要处理</h3><p>{html.escape(readable(job['error']))}</p>")
        if result.get("metadata"):
            lines.append("<h3>已生成并核验</h3><p>" + html.escape(readable(result["metadata"])).replace("\n", "<br>") + "</p>")
            lines.append("<p>可在“资料”中查看成果版本，再选择采用或导出。</p>")
        if result.get("summary"):
            lines.append(f"<h3>处理结果</h3><p>{html.escape(result['summary'])}</p>")
        for index, action in enumerate(result.get("actions", []), 1):
            payload = action.get("payload") or {}
            if not payload and action.get("payload_json"):
                try:
                    payload = json.loads(action["payload_json"])
                except ValueError:
                    payload = {}
            verb = {"create": "创建", "update": "更新", "record_feedback": "记录反馈", "create_plan": "保存计划", "save_review": "保存复盘"}.get(action.get("command"), action.get("command"))
            lines.append(f"<h3>{index}. {html.escape(str(verb))} {html.escape(payload.get('title', ''))}</h3>")
            lines.append("<p>" + html.escape(action.get("reason", "")) + "</p>")
            lines.append("<p>" + html.escape(readable(payload)).replace("\n", "<br>") + "</p>")
        if result.get("unknowns"):
            lines.append("<h3>仍待确认</h3><p>" + html.escape(readable(result["unknowns"])).replace("\n", "<br>") + "</p>")
        if result.get("sources"):
            lines.append("<h3>依据</h3><p>" + html.escape(readable(result["sources"])).replace("\n", "<br>") + "</p>")
        self.detail.setHtml("".join(lines))
        status = job.get("status")
        self.cancel.setText('保留原值' if status=='awaiting_review' else '取消此处理')
        partial=result.get('actions_total',0)>len(result.get('actions',[])) or any(
            item.get('large_candidate') for item in result.get('actions',[]))
        if partial:
            self.detail.append('此处仅显示部分候选，请回到原讨论逐页核对完整内容后再采用。')
        self.cancel.setEnabled(status in ("queued", "running", "awaiting_review"))
        self.apply.setEnabled(not partial and status in ("succeeded", "ready", "needs_review", "awaiting_review") and bool(result.get("actions")) and not job.get("applied"))

    def error(self, error):
        self.loading = False
        self.message.setText(error.get("message", str(error)))

    def cancel_job(self):
        job = self.current()
        if job:
            self.bridge.command("cancel_job", {"id": job["id"]}, lambda _: self.changed(), self.error)

    def apply_job(self):
        job = self.current()
        if job:
            if job.get('has_change_review'):
                from .gui_changes import ChangeDialog
                dialog=ChangeDialog(self.bridge,job['id'],self,on_saved=lambda _:self.changed())
                dialog.exec()
                dialog.deleteLater()
                return
            self.apply.setEnabled(False)
            self.bridge.command("apply_proposal", {"id": job["id"]}, lambda _: self.changed(), self.error)

    def changed(self):
        self.message.setText("")
        self.refresh()
        if self.on_changed:
            self.on_changed()

    def done(self, result):
        self.timer.stop()
        super().done(result)


class ArtifactDialog(FormDialog):
    def __init__(self, bridge, parent=None, on_saved=None):
        super().__init__("创建成果文件", parent, 760)
        self.bridge, self.on_saved = bridge, on_saved
        self.epoch = bridge.epoch
        form = QFormLayout()
        self.body_layout.addLayout(form)
        self.title = QLineEdit()
        self.kind = QComboBox()
        for label, value in (("说明文档（Markdown）", "markdown"), ("纯文本", "text"), ("数据表（CSV）", "csv"), ("练习 Notebook", "notebook"), ("Word 文档", "docx"), ("PDF 文档", "pdf")):
            self.kind.addItem(label, value)
        self.path = QLineEdit("成果.md")
        form.addRow("成果名称", self.title)
        form.addRow("文件类型", self.kind)
        form.addRow("文件名", self.path)
        self.content = QTextEdit()
        self.content.setPlaceholderText("编写内容后创建独立成果版本。程序会先登记作业，再生成和核验文件。")
        self.body_layout.addWidget(self.content, 1)
        self.kind.currentIndexChanged.connect(lambda: self.path.setText({"markdown": "成果.md", "text": "成果.txt", "csv": "数据.csv", "notebook": "练习.ipynb", "docx": "文档.docx", "pdf": "文档.pdf"}[self.kind.currentData()]))
        self.buttons.accepted.connect(self.save)

    def save(self):
        if not self.title.text().strip() or not self.content.toPlainText().strip():
            self.error("请填写成果名称和内容。")
            return
        kind = self.kind.currentData()
        content = self.content.toPlainText()
        if kind == "csv":
            content = list(csv.reader(io.StringIO(content)))
        elif kind == "notebook":
            content = {"nbformat": 4, "nbformat_minor": 5, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}}, "cells": [
                {"id": uuid.uuid4().hex[:8], "cell_type": "markdown", "metadata": {}, "source": content.splitlines(keepends=True)},
                {"id": uuid.uuid4().hex[:8], "cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": []},
            ]}
        self.busy()
        def saved(result):
            if self.on_saved:
                self.on_saved(result)
            self.accept()
        self.bridge.command("create_artifact_job", {"title": self.title.text().strip(), "kind": kind, "relative_path": self.path.text().strip(), "content": content}, saved, self.error, epoch=self.epoch)


class HabitsDialog(QDialog):
    """Daily preferences have their own entrance, separate from application settings."""
    def __init__(self, bridge, capabilities, parent=None, on_saved=None):
        super().__init__(parent)
        self.bridge, self.capabilities, self.on_saved = bridge, capabilities, on_saved
        self.data_dir = getattr(parent, 'data_dir', getattr(bridge, 'data_dir', getattr(getattr(bridge, 'core', None), 'root', None)))
        self.codex_connection = getattr(parent, 'codex_connection', None)
        self.preferences_epoch = self.preferences_revision = None
        self._closed = False
        self.finished.connect(self._finished)
        self.destroyed.connect(lambda *_: setattr(self, '_closed', True))
        self.setWindowTitle('日常习惯')
        self.resize(940, 710)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 18)
        outer.setSpacing(14)
        heading = QLabel('日常习惯')
        heading.setObjectName('DialogHeading')
        outer.addWidget(heading)
        reminder = QWidget()
        reminder_layout = QVBoxLayout(reminder)
        reminder_layout.setContentsMargins(0, 12, 0, 0)
        reminder_layout.setSpacing(14)
        intro = QLabel('直接设置你希望什么时候复盘。开启后，本机服务在约定时间提示；保存时间不会重复增加提醒。')
        intro.setWordWrap(True)
        reminder_layout.addWidget(intro)
        reminder_form = self.reminder_form = QFormLayout()
        reminder_form.setVerticalSpacing(14)
        self.daily_enabled = QCheckBox('每天提醒我复盘')
        self.daily_time = QTimeEdit(QTime(21,30))
        self.daily_time.setDisplayFormat('HH:mm')
        self.weekly_enabled = QCheckBox('每周提醒我回顾')
        self.weekly_day = QComboBox()
        for day in ['周一','周二','周三','周四','周五','周六','周日']:
            self.weekly_day.addItem(day)
        self.weekly_time = QTimeEdit(QTime(19,30))
        self.weekly_time.setDisplayFormat('HH:mm')
        self.review_timezone = QLineEdit('Asia/Shanghai')
        reminder_form.addRow(self.daily_enabled)
        reminder_form.addRow('每日复盘时间', self.daily_time)
        reminder_form.addRow(self.weekly_enabled)
        weekly_row = ActionRow()
        weekly_row.addWidget(self.weekly_day)
        weekly_row.addWidget(self.weekly_time)
        reminder_form.addRow('每周回顾时间', weekly_row)
        reminder_form.addRow('时区', self.review_timezone)
        reminder_layout.addLayout(reminder_form)
        self.daily_enabled.toggled.connect(self.daily_time.setEnabled)
        self.weekly_enabled.toggled.connect(self.weekly_time.setEnabled)
        self.weekly_enabled.toggled.connect(self.weekly_day.setEnabled)
        self.preference_note = QLabel('正在读取已设置的时间…')
        self.preference_note.setWordWrap(True)
        reminder_layout.addWidget(self.preference_note)
        self.preferences_ready = False
        self.preferences_saving = False
        self.preferences_generation = 0
        save_reminders = self.save_reminders = QPushButton('保存复盘时间')
        save_reminders.setEnabled(False)
        save_reminders.setObjectName('Primary')
        save_reminders.clicked.connect(self.save_review_times)
        read_reminders = self.read_reminders = QPushButton('重新读取已保存的时间')
        read_reminders.clicked.connect(self.load_review_times)
        reminder_actions = ActionRow()
        reminder_actions.addWidget(save_reminders)
        reminder_actions.addWidget(read_reminders)
        reminder_layout.addWidget(reminder_actions)
        hint = QLabel('到复盘页记录实际结果；没有每日计划也可选择事项反馈或写下小结。电脑关闭期间不会执行提醒。')
        hint.setWordWrap(True)
        hint.setObjectName('Hint')
        reminder_layout.addWidget(hint)
        reminder_layout.addStretch()
        from .gui_habits import HabitsPanel
        self.habits=HabitsPanel(bridge,reminder,self,on_changed=self.saved)
        outer.addWidget(self.habits, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText('关闭')
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        reminder_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        reminder_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        from .gui_theme import bind_theme
        bind_theme(self, self.fit_fields)
        self.habits.set_assistants_visible(False)
        def loaded(result):
            if self._closed:
                return
            from .appearance import assistants_visible
            self.habits.set_assistants_visible(assistants_visible(result.get('settings', {})))
        self.bridge.query('settings', loaded, self.error)
        self.load_review_times()
        from .gui_tutorials import install_dialog_tutorial
        install_dialog_tutorial(self, 'habits')

    def fit_fields(self):
        fit_input_fields(self)
        scale = max(1, self.fontMetrics().height() / 18)
        for field in (self.daily_time, self.weekly_time, self.weekly_day):
            field.setMaximumWidth(max(round(120 * scale), field.sizeHint().width()))
        self.review_timezone.setMaximumWidth(round(280 * scale))
        self.reminder_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        self.habits.widget().updateGeometry()

    def _finished(self, *_):
        self._closed = True
        self.preferences_generation += 1

    def error(self, error):
        if self._closed:
            return
        self.message.setObjectName('Error')
        self.message.setText(error.get('message', str(error)))

    def saved(self, result):
        if self._closed:
            return
        if isinstance(result, dict) and isinstance(self.preferences_revision, int) and result.get('epoch') == self.preferences_epoch and result.get('revision') == self.preferences_revision + 1:
            self.preferences_revision = result['revision']
        self.message.setText('已保存。')
        self.habits.refresh()
        if self.on_saved:
            self.on_saved(result)

    def review_fields_enabled(self, enabled):
        for widget in (self.daily_enabled, self.weekly_enabled, self.review_timezone):
            widget.setEnabled(enabled)
        self.daily_time.setEnabled(enabled and self.daily_enabled.isChecked())
        self.weekly_time.setEnabled(enabled and self.weekly_enabled.isChecked())
        self.weekly_day.setEnabled(enabled and self.weekly_enabled.isChecked())

    def load_review_times(self):
        if self.preferences_saving:
            return
        self.review_fields_enabled(False)
        self.preferences_ready = False
        self.save_reminders.setEnabled(False)
        self.preferences_generation += 1
        generation = self.preferences_generation
        def loaded(result):
            if self._closed or generation != self.preferences_generation:
                return
            self.preferences_ready = True
            self.save_reminders.setEnabled(True)
            self.preferences_epoch, self.preferences_revision = result.get("epoch"), result.get("revision")
            self.daily_enabled.setChecked(result["daily"]["enabled"])
            self.daily_time.setTime(QTime.fromString(result["daily"]["time"], "HH:mm"))
            self.daily_time.setEnabled(result["daily"]["enabled"])
            self.weekly_enabled.setChecked(result["weekly"]["enabled"])
            self.weekly_time.setTime(QTime.fromString(result["weekly"]["time"], "HH:mm"))
            self.weekly_day.setCurrentIndex(result["weekly"]["weekday"])
            self.weekly_time.setEnabled(result["weekly"]["enabled"])
            self.weekly_day.setEnabled(result["weekly"]["enabled"])
            self.review_timezone.setText(result["timezone"])
            self.review_fields_enabled(True)
            self.preference_note.setText("检测到多条旧的全局复盘提醒。保存后会统一到这里的时间，旧记录保留。" if result.get("duplicate_schedules") else "未启用的提醒不会运行。")
        self.bridge.query("review_preferences", loaded, self.error)

    def save_review_times(self):
        if not self.preferences_ready or not self.save_reminders.isEnabled():
            return
        self.preferences_saving = True
        self.preferences_generation += 1
        self.read_reminders.setEnabled(False)
        self.save_reminders.setEnabled(False)
        self.review_fields_enabled(False)
        payload = {"daily": {"enabled": self.daily_enabled.isChecked(), "time": self.daily_time.time().toString("HH:mm")}, "weekly": {"enabled": self.weekly_enabled.isChecked(), "weekday": self.weekly_day.currentIndex(), "time": self.weekly_time.time().toString("HH:mm")}, "timezone": self.review_timezone.text().strip()}
        def saved(result):
            if self._closed:
                return
            self.preferences_epoch, self.preferences_revision = result.get("epoch"), result.get("revision")
            self.save_reminders.setEnabled(True)
            self.review_fields_enabled(True)
            self.preferences_saving = False
            self.read_reminders.setEnabled(True)
            self.preference_note.setText("复盘时间已保存。")
            self.saved(result)
        def failed(error):
            if self._closed:
                return
            self.preferences_saving = False
            self.read_reminders.setEnabled(True)
            self.save_reminders.setEnabled(True)
            self.review_fields_enabled(True)
            self.error(error)
        self.bridge.command("set_review_preferences", payload, saved, failed, epoch=self.preferences_epoch, expected_revision=self.preferences_revision)


def launch_workflow(bridge, capabilities, workflow, parent, on_saved):
    """Render each supported workflow action with its normal typed user form."""
    from .gui_forms import FeedbackDialog
    defaults = workflow.get("defaults", {})
    action = workflow["action"]
    if action == "create":
        dialog = EntityForm(bridge, capabilities, parent, default_type=defaults.get("type", "task"), initial_payload=defaults, workflow=workflow, on_saved=on_saved)
        dialog.heading.setText(workflow.get("label", workflow["id"]))
        dialog.exec()
    elif action == "record_feedback":
        picker = EntityPicker(bridge, parent)
        if picker.exec() == QDialog.DialogCode.Accepted:
            FeedbackDialog(bridge, picker.selected, parent, on_saved, workflow=workflow).exec()
    elif action == "save_review":
        dialog = FormDialog(workflow.get("label", "扩展回顾"), parent)
        form = QFormLayout()
        start, end = QDateEdit(QDate.currentDate().addDays(-6)), QDateEdit(QDate.currentDate())
        for date in (start, end):
            date.setCalendarPopup(True)
            date.setDisplayFormat("yyyy-MM-dd")
        form.addRow("开始日期", start)
        form.addRow("结束日期", end)
        dialog.body_layout.addLayout(form)
        content = QTextEdit(defaults.get("text", ""))
        dialog.body_layout.addWidget(content, 1)
        epoch = bridge.epoch
        def save():
            if not content.toPlainText().strip():
                dialog.error("请先填写回顾内容。")
                return
            dialog.busy()
            payload = {"module_id": workflow["module_id"], "workflow_id": workflow["id"], "input": {"start": start.date().toString("yyyy-MM-dd"), "end": end.date().toString("yyyy-MM-dd"), "text": content.toPlainText().strip()}}
            bridge.command("run_workflow", payload, lambda r: (dialog.accept(), on_saved(r)), dialog.error, epoch=epoch)
        dialog.buttons.accepted.connect(save)
        dialog.exec()



class ReportPanel(QWidget):
    """Paged domain result, with scope and unknown coverage kept visible."""
    def __init__(self, bridge, parent=None):
        super().__init__(parent)
        self.bridge = bridge
        self.generation, self.offset, self.next_offset = 0, 0, None
        self.name, self.params = None, {}
        layout = QVBoxLayout(self)
        self.text = QTextBrowser()
        layout.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.count = QLabel()
        row.addWidget(self.count, 1)
        self.previous = QPushButton("上一页")
        self.previous.clicked.connect(self.previous_page)
        self.next = QPushButton("下一页")
        self.next.clicked.connect(self.next_page)
        row.addWidget(self.previous)
        row.addWidget(self.next)
        layout.addLayout(row)

    def set_query(self, name, **params):
        self.name, self.params, self.offset = name, params, 0
        self.load()

    def load(self):
        if not self.name:
            return
        self.generation += 1
        generation = self.generation
        def loaded(result):
            if generation != self.generation:
                return
            visible = {k: v for k, v in result.items() if k not in ("epoch", "revision", "scope_id", "project_id", "next_offset")}
            self.text.setPlainText(readable(visible))
            self.next_offset = result.get("next_offset")
            self.previous.setEnabled(self.offset > 0)
            self.next.setEnabled(self.next_offset is not None)
            coverage = result.get("coverage", {})
            total = result.get("total", coverage.get("total", len(result.get("items", []))))
            self.count.setText(f"共 {total} 项 · 第 {self.offset // 50 + 1} 页")
        self.bridge.query(self.name, loaded, lambda e: self.text.setPlainText(e.get("message", str(e))), **self.params, offset=self.offset, limit=50)

    def previous_page(self):
        self.offset = max(0, self.offset - 50)
        self.load()

    def next_page(self):
        if self.next_offset is not None:
            self.offset = self.next_offset
            self.load()
