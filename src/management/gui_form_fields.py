"""Labels, field controls and entity pickers shared by forms."""
from __future__ import annotations

import json
from .gui_calendar import install_calendar
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSpinBox,
    QTextEdit, QVBoxLayout, QWidget
)


TYPE_LABELS = {
    "domain": "分类", "project": "项目", "course": "课程", "activity": "活动",
    "topic": "知识点", "phase": "项目阶段", "file_reference": "本地文件",
    "task": "任务", "checklist": "清单项", "milestone": "交付 / 检查点", "note": "笔记",
    "event": "日程", "plan": "每日计划", "feedback": "执行反馈", "review": "复盘",
    "asset": "资料", "artifact": "成果", "rule": "规则", "goal": "目标",
    "notification": "通知", "checkin": "完成度复核", "inbox": "收件箱",
    "research_run": "研究运行", "experiment": "实验", "collection_case": "采集 Case",
    "knowledge": "知识主题", "error": "错题", "workflow": "流程",
    "assessment": "评分项目",
}
STATUS_LABELS = {
    "active": "进行中", "pending": "待处理", "todo": "待开始", "done": "已完成",
    "completed": "已完成", "cancelled": "已取消", "blocked": "受阻", "draft": "草稿",
    "partial": "部分完成", "incomplete": "未完成", "not_started": "未开始", "planned": "已安排",
    "open": "进行中", "paused": "暂停", "unknown": "待确认", "scheduled": "已安排",
    "queued": "等待中", "running": "执行中", "succeeded": "已完成", "failed": "失败",
    "normal": "普通", "high": "高", "low": "低", "standard": "常规", "low_state": "低精力",
    "no_precise_time": "只排先后", "rest": "休息", "exact": "准确时间", "date_only": "仅日期",
    "approximate": "大致时间", "none": "不重复", "daily": "每天", "weekly": "每周", "monthly": "每月",
    "capacity": "可用容量", "protected_time": "保护时段", "warning": "警戒", "behavior": "行为规则",
    "temporary": "临时规则", "checkin": "完成情况询问", "warnings": "警戒检查", "weekly_review": "每周回顾",
    "latest": "最新一次", "best": "最好一次", "mean": "平均", "passed": "通过", "uploaded": "已上传",
    "accepted": "已验收", "rejected": "未通过", "awaiting_review": "待核对采用",
    "ready": "待采用", "applied": "已采用", "needs_input": "待补充", "needs_review": "待核对",
}
FIELD_LABELS = {
    "description": "说明", "body": "正文", "text": "内容", "priority": "优先级",
    "due_date": "截止日期", "deadline": "截止", "estimated_minutes": "预计用时（分钟）",
    "completion_gate": "完成标准", "date": "日期", "start": "开始时间", "end": "结束时间",
    "start_at": "开始时间", "end_at": "结束时间", "timezone": "时区", "location": "地点",
    "hard": "固定安排", "url": "链接", "source": "来源", "source_text": "原始说明",
    "business_date": "归属日期", "mode": "计划模式", "actual_minutes": "实际用时（分钟）",
    "completion": "完成情况", "attendance": "到场情况", "viewing": "观看情况",
    "submission": "提交情况", "mastery": "掌握情况", "path": "位置", "sha256": "内容指纹",
    "mime_type": "文件类型", "size": "字节数", "content": "内容", "unit": "计量单位",
    "target": "目标值", "value": "记录值", "acceptance": "验收情况", "version": "版本",
    "effective_from": "生效日期", "effective_until": "失效日期", "scope": "适用范围",
    "metrics": "已确认统计", "items": "逐项明细", "unknowns": "仍待确认", "coverage": "覆盖范围",
    "total": "总数", "returned": "本页数量", "metrics_complete": "统计是否完整", "as_of": "截至日期",
    "notes": "说明", "facts": "明确反馈", "batches": "批次", "tracks": "工作轨道", "title": "名称",
    "scan_complete": "是否完成扫描", "returned_complete": "当前是否显示全部", "counts": "分类统计",
    "warnings": "警戒", "status": "状态", "reason": "依据", "level": "级别", "type": "类型",
    "owner_id": "关联项目或课程", "kind": "种类", "target_id": "关联对象", "minutes": "分钟", "enabled": "启用",
}


def label_type(value):
    return TYPE_LABELS.get(value, value or "事项")


def label_status(value):
    return STATUS_LABELS.get(value, value or "待确认")


def location_label(entity):
    """Distinguish names by both their type and structural ancestors."""
    path = entity.get('location_path')
    if path:
        prefix = '资料库' if entity.get('location_path_complete', True) else '上层位置未完整读取'
        return prefix + ' › ' + ' › '.join(label_type(node['type']) + ' · ' + node['title'] for node in path)
    return label_type(entity.get('type')) + ' · ' + entity.get('title', '')


def readable(value):
    if value is None:
        return "待确认"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, list):
        return "\n".join(readable(item) for item in value) if value else "无"
    if isinstance(value, dict):
        return "\n".join(f"{FIELD_LABELS.get(k, k)}：{readable(v)}" for k, v in value.items())
    return str(value)


class FormDialog(QDialog):
    def __init__(self, title, parent=None, width=620):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(width, 600)
        self.outer = QVBoxLayout(self)
        self.heading = QLabel(title)
        self.heading.setObjectName("DialogHeading")
        self.outer.addWidget(self.heading)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self.body)
        self.outer.addWidget(scroll, 1)
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setObjectName("Error")
        self.error_label.hide()
        self.outer.addWidget(self.error_label)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.rejected.connect(self.reject)
        self.outer.addWidget(self.buttons)

    def error(self, error):
        message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        if isinstance(error, dict) and error.get("code") in ("conflict", "version_conflict", "entity_conflict", "revision_conflict", "stale_revision", "epoch_mismatch"):
            message = "这项内容已在另一端更新。你的输入仍保留，请关闭后重新读取当前内容再保存。\n" + message
        uncertain = isinstance(error, dict) and error.get("code") == "connection_lost"
        if uncertain:
            message += "\n保留当前输入；再次点击会使用原请求核对这次保存，避免重复创建。"
        self.body.setEnabled(not uncertain)
        save = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText("核对并重试" if uncertain else getattr(self, "_save_label", save.text()))
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))
        save.setEnabled(True)

    def busy(self):
        save = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        if not hasattr(self, "_save_label"):
            self._save_label = save.text()
        self.body.setEnabled(False)
        self.error_label.setText("正在保存…")
        self.error_label.show()
        save.setEnabled(False)


class DeleteTaskDialog(FormDialog):
    """A narrow confirmation with an immediate, version-fenced undo action."""
    def __init__(self, bridge, entity, parent=None, on_saved=None):
        super().__init__("删除任务", parent, 510)
        self.bridge, self.entity, self.on_saved = bridge, entity, on_saved
        self.epoch = bridge.epoch
        self.saving = False
        self.resize(510, 280)
        title = QLabel(entity["title"])
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        self.body_layout.addWidget(title)
        self.explanation = QLabel("这项任务将从任务列表和待办候选中移除。已有计划、反馈和关联记录保留；删除后可以在此窗口撤销。")
        self.explanation.setWordWrap(True)
        self.body_layout.addWidget(self.explanation)
        self.body_layout.addStretch()
        self.action_button = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        self.action_button.setText("删除任务")
        self.buttons.accepted.connect(self.apply)
        self._render()

    def _render(self):
        deleted = bool(self.entity.get("archived"))
        self.heading.setText("任务已删除" if deleted else "删除任务")
        self.action_button.setText("撤销删除" if deleted else "删除任务")
        self.action_button.setObjectName("QuietButton" if deleted else "DeleteTask")
        self._save_label = self.action_button.text()
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭" if deleted else "取消")
        if deleted:
            self.explanation.setText("已从任务列表和待办候选中移除。原计划中的这一项会标记为已删除，已保存的反馈仍然保留。")
        self.body.setEnabled(True)
        self.error_label.hide()
        self.action_button.setEnabled(True)

    def apply(self):
        if self.saving:
            return
        self.saving = True
        restoring = bool(self.entity.get("archived"))
        self.busy()
        def saved(receipt):
            self.saving = False
            self.entity = receipt.get("result", receipt)["entity"]
            self._render()
            if self.on_saved:
                self.on_saved(receipt)
            if restoring:
                self.accept()
        def failed(error):
            self.saving = False
            self.error(error)
        self.bridge.command("restore_task" if restoring else "delete_task",
                            {"id": self.entity["id"], "version": self.entity["version"]},
                            saved, failed, epoch=self.epoch)

    def reject(self):
        if not self.saving:
            super().reject()

    def closeEvent(self, event):
        if self.saving:
            event.ignore()
        else:
            super().closeEvent(event)


class EntityPicker(FormDialog):
    """Paged search; choosing a parent does not load the entire object forest."""
    def __init__(self, bridge, parent=None, allowed_types=None, exclude=None, term_scope=None):
        super().__init__("选择事项", parent, 590)
        self.bridge = bridge
        self.epoch = bridge.epoch
        self.allowed_types = allowed_types
        self.term_scope = term_scope
        self.exclude = set(exclude or [])
        self.selected = None
        self.generation = 0
        self.offset = 0
        self.next_offset = None
        self._picker_closed = False
        self.finished.connect(lambda *_: setattr(self, '_picker_closed', True))
        self.destroyed.connect(lambda *_: setattr(self, '_picker_closed', True))
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入名称搜索…")
        self.body_layout.addWidget(self.search)
        self.items = QListWidget()
        self.items.setWordWrap(True)
        self.items.setMinimumHeight(280)
        self.body_layout.addWidget(self.items)
        self.count = QLabel()
        self.body_layout.addWidget(self.count)
        self.more = QPushButton("载入下一页")
        self.more.clicked.connect(self.load_more)
        self.body_layout.addWidget(self.more)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.reload)
        self.search.textChanged.connect(lambda: self.timer.start())
        self.items.itemDoubleClicked.connect(lambda _: self.choose())
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("选择")
        self.buttons.accepted.connect(self.choose)
        self.reload()

    def reload(self):
        if self._picker_closed: return
        self.offset = 0
        self.items.clear()
        self.load()

    def load_more(self):
        if not self._picker_closed and self.next_offset is not None:
            self.offset = self.next_offset
            self.load()

    def load(self):
        if self._picker_closed: return
        self.generation += 1
        generation = self.generation
        params = {"search": self.search.text().strip(), "limit": 50, "offset": self.offset, 'include_path': True}
        if self.term_scope:
            params['term_scope']=self.term_scope
        if self.allowed_types:
            params["types"] = self.allowed_types
        def loaded(result):
            if self._picker_closed or generation != self.generation:
                return
            for entity in result.get("items", []):
                if entity["id"] in self.exclude:
                    continue
                item = QListWidgetItem(f"{label_type(entity['type'])} · {entity['title']}\n{location_label(entity)}")
                item.setToolTip(item.text() + '\n状态：' + label_status(entity.get('status')))
                item.setData(Qt.ItemDataRole.UserRole, entity)
                self.items.addItem(item)
            self.next_offset = result.get("next_offset")
            self.more.setEnabled(self.next_offset is not None)
            self.count.setText(f"找到 {result.get('total', self.items.count())} 项 · 已显示 {self.items.count()} 项")
        self.bridge.query("list", loaded, lambda error: self.error(error) if not self._picker_closed and generation == self.generation else None, **params)

    def choose(self):
        item = self.items.currentItem()
        if item is None:
            self.error("请先选择一项。")
            return
        self.selected = item.data(Qt.ItemDataRole.UserRole)
        self.accept()


class FieldEditor(QWidget):
    """Optional typed value. Unchecked means omitted, not false or zero."""
    def __init__(self, name, definition, value=None, parent=None):
        super().__init__(parent)
        self.name = name
        self.definition = definition if isinstance(definition, dict) else {"type": definition}
        self.kind = self.definition.get("type", "string")
        self.kind = {"int": "integer", "float": "number", "str": "string", "bool": "boolean", "multiline": "text"}.get(self.kind, self.kind)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enabled = QCheckBox()
        self.enabled.setToolTip("勾选后填写；留空保持待确认")
        self.enabled.setChecked(value is not None or self.definition.get("required", False))
        layout.addWidget(self.enabled)
        options = self.definition.get("enum") or self.definition.get("choices") or self.definition.get("options")
        self.options = options
        if options:
            self.editor = QComboBox()
            for entry in options:
                if isinstance(entry, dict):
                    self.editor.addItem(entry.get("label", str(entry.get("value"))), entry.get("value"))
                else:
                    self.editor.addItem(label_status(str(entry)), entry)
            if value is not None:
                i = self.editor.findData(value)
                if i < 0:
                    self.editor.addItem(str(value), value)
                    i = self.editor.count() - 1
                self.editor.setCurrentIndex(i)
        elif self.kind == "selection":
            initial = "，".join(str(item) for item in value) if isinstance(value, list) else (str(value) if value is not None else "")
            self.editor = QLineEdit(initial)
            self.editor.setPlaceholderText("多个类别用逗号分隔")
        elif self.kind in ("integer", "number"):
            self.editor = QSpinBox() if self.kind == "integer" else QDoubleSpinBox()
            self.editor.setRange(self.definition.get("minimum", -100000000), self.definition.get("maximum", 100000000))
            if value is not None:
                self.editor.setValue(float(value) if self.kind == "number" else int(value))
        elif self.kind == "boolean":
            self.editor = QCheckBox("是")
            self.editor.setChecked(bool(value))
        elif self.kind == "date" or self.definition.get("format") == "date":
            self.editor = QDateEdit()
            install_calendar(self.editor)
            self.editor.setDisplayFormat("yyyy-MM-dd")
            if value:
                self.editor.setDate(QDate.fromString(str(value), "yyyy-MM-dd"))
            elif self.definition.get('required'):
                self.editor.setDate(QDate.currentDate())
            else:
                self.editor.setSpecialValueText('未填写')
                self.editor.setDate(self.editor.minimumDate())
                self.enabled.setToolTip('日期已明确后再勾选；未勾选时不保存日期。')
        elif self.kind in ("object", "array") or self.definition.get("type") == "multiline" or name in ("description", "body", "text", "completion_gate", "content", "source_text"):
            self.editor = QTextEdit()
            self.editor.setMaximumHeight(120)
            if self.kind in ("object", "array"):
                self.editor.setPlaceholderText("此扩展字段为结构化内容，按模块格式填写")
                self.editor.setPlainText(json.dumps(value, ensure_ascii=False, indent=2) if value is not None else "")
            else:
                self.editor.setPlainText(str(value) if value is not None else "")
        else:
            self.editor = QLineEdit(str(value) if value is not None else "")
            if self.definition.get("format") == "date-time" or self.kind == "datetime":
                self.editor.setPlaceholderText("2026-09-22T09:00:00+08:00")
            elif name in ("due_date", "date", "effective_from", "effective_until"):
                self.editor.setPlaceholderText("YYYY-MM-DD")
        self.editor.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.editor.setEnabled)
        if isinstance(self.editor, QDateEdit):
            self.editor.setSpecialValueText('未填写')
            self._date_draft = self.editor.date() if value is not None else None
            def date_enabled(active):
                if active:
                    self.editor.setDate(self._date_draft or QDate.currentDate())
                else:
                    if self.editor.date() != self.editor.minimumDate():
                        self._date_draft = self.editor.date()
                    self.editor.setDate(self.editor.minimumDate())
            self.enabled.toggled.connect(date_enabled)
        layout.addWidget(self.editor, 1)

    def value(self):
        if not self.enabled.isChecked():
            if self.definition.get("required"):
                raise ValueError(f"请填写{self.definition.get('label', FIELD_LABELS.get(self.name, self.name))}。")
            return None
        if isinstance(self.editor, QComboBox):
            return self.editor.currentData()
        if isinstance(self.editor, (QSpinBox, QDoubleSpinBox)):
            return self.editor.value()
        if isinstance(self.editor, QCheckBox):
            return self.editor.isChecked()
        if isinstance(self.editor, QDateEdit):
            return self.editor.date().toString("yyyy-MM-dd")
        text = self.editor.toPlainText() if isinstance(self.editor, QTextEdit) else self.editor.text()
        if self.kind == "selection":
            values = [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]
            values = list(dict.fromkeys(values))
            if len(values) > 30:
                raise ValueError("一次最多填写 30 个类别。")
            return values or None
        if self.kind in ("object", "array"):
            return json.loads(text)
        if self.definition.get("required") and not text.strip():
            raise ValueError(f"请填写{self.definition.get('label', FIELD_LABELS.get(self.name, self.name))}。")
        return text.strip()
