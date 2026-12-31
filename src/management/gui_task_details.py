"""Task details and dependency dialogs."""
from __future__ import annotations

import copy
import uuid
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QScrollArea, QDateEdit, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget
)
from .gui_forms import label_type, label_status, DeleteTaskDialog, EntityPicker
from .gui_calendar import install_calendar
from .gui_write_state import write_result_unknown
from .gui_workspace_widgets import (
    NoteReader, make_button, plain_label, clear_layout, has_preparation_date, preparation_label
)


class TaskDependenciesDialog(QDialog):
    """Edit the same directed links used by the shared planning validator."""
    def __init__(self, bridge, entity, parent=None, on_saved=None):
        super().__init__(parent)
        self.bridge, self.entity, self.on_saved = bridge, entity, on_saved
        self.offset, self.history, self.next_offset = 0, [], None
        self.pending, self.closed, self.generation = False, False, 0
        self.finished.connect(lambda _: setattr(self, 'closed', True))
        self.destroyed.connect(lambda *_: setattr(self, 'closed', True))
        self.setWindowTitle('任务前后依赖'); self.resize(670, 500)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(entity['title'], 'DialogHeading'))
        layout.addWidget(plain_label('前置任务需要先完成；后续任务依赖当前任务。调整关系不会改变任何完成记录，也不会自动移动已有计划。', 'Quiet'))
        self.actions = QWidget(); actions = QHBoxLayout(self.actions); actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(make_button('添加前置任务', lambda: self.choose('before')))
        actions.addWidget(make_button('添加后续任务', lambda: self.choose('after')))
        layout.addWidget(self.actions)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        self.rows = QWidget(); self.rows_layout = QVBoxLayout(self.rows); scroll.setWidget(self.rows); layout.addWidget(scroll, 1)
        self.status = plain_label('', 'Quiet'); layout.addWidget(self.status)
        pages = QHBoxLayout(); self.previous = make_button('上一页', self.previous_page); self.following = make_button('下一页', self.next_page)
        pages.addWidget(self.previous); pages.addWidget(self.following); pages.addStretch()
        self.reload_button = make_button('重新读取', self.load); pages.addWidget(self.reload_button)
        pages.addWidget(make_button('关闭', self.accept)); layout.addLayout(pages)
        self.load()

    def set_busy(self, busy):
        self.pending = busy
        self.actions.setEnabled(not busy); self.rows.setEnabled(not busy)
        self.previous.setEnabled(not busy and bool(self.history))
        self.following.setEnabled(not busy and self.next_offset is not None)
        self.reload_button.setEnabled(not busy)

    def load(self):
        if self.closed or self.pending: return
        self.generation += 1; generation = self.generation
        self.set_busy(True); self.status.setText('正在读取依赖…')
        def loaded(result):
            if self.closed or generation != self.generation: return
            self.snapshot_epoch = result.get('epoch', self.bridge.epoch)
            self.snapshot_revision = result.get('revision', self.bridge.revision)
            data = result.get('dependencies') or {}; items = data.get('items', [])
            self.next_offset = data.get('next_offset'); clear_layout(self.rows_layout)
            for link in items:
                before = link['source_id'] == self.entity['id']
                row = QHBoxLayout()
                row.addWidget(plain_label(('先完成：' if before else '完成本项后：') + link['target_title' if before else 'source_title']), 1)
                row.addWidget(make_button('解除依赖', lambda _, item=link: self.remove(item)))
                self.rows_layout.addLayout(row)
            if not items: self.rows_layout.addWidget(plain_label('本页没有依赖。' if self.offset else '没有设置前置或后续任务。', 'Quiet'))
            self.rows_layout.addStretch()
            self.status.setText(f"本页 {len(items)} 项，共 {data.get('total', len(items))} 项依赖。")
            self.set_busy(False)
        self.bridge.query('object_workspace', loaded, self.failed, id=self.entity['id'], dependencies_offset=self.offset, dependencies_limit=30, limit=1, files_limit=1)

    def failed(self, error):
        if self.closed: return
        self.set_busy(False); self.status.setText(error.get('message', str(error)))

    def choose(self, direction):
        if self.pending: return
        picker = EntityPicker(self.bridge, self, allowed_types=['task'], exclude=[self.entity['id']])
        try:
            if picker.exec() == QDialog.DialogCode.Accepted:
                self.add(picker.selected, direction)
        finally: picker.deleteLater()

    def add(self, other, direction):
        if self.pending or not other or other.get('type') != 'task' or other['id'] == self.entity['id']: return
        source, target = (self.entity, other) if direction == 'before' else (other, self.entity)
        self.write('link', {'source_id': source['id'], 'target_id': target['id'], 'kind': 'depends_on'})

    def remove(self, link):
        if not self.pending: self.write('unlink', {'id': link['id']})

    def write(self, command, payload):
        self.set_busy(True); self.status.setText('正在保存依赖…')
        def saved(receipt):
            if self.on_saved: self.on_saved(receipt)
            if self.closed: return
            self.offset, self.history = 0, []
            self.set_busy(False); self.load()
        self.bridge.command(command, payload, saved, self.failed, epoch=self.snapshot_epoch, expected_revision=self.snapshot_revision)

    def next_page(self):
        if self.next_offset is not None and not self.pending:
            self.history.append(self.offset); self.offset = self.next_offset; self.load()

    def previous_page(self):
        if self.history and not self.pending:
            self.offset = self.history.pop(); self.load()


class TaskDetailDialog(QDialog):
    def __init__(self, bridge, entity, parent=None, on_edit=None, on_open=None, on_saved=None, business_date=None, on_codex=None, assistants_visible=True):
        super().__init__(parent)
        self.bridge, self.entity, self.on_saved = bridge, entity, on_saved
        self.on_edit, self.on_open = on_edit, on_open
        self.children_offset, self.children_history, self.children_next = 0, [], None
        self.children_generation = 0
        self.completion_saving = False
        self._completion_request = self._plan_request = None
        self._completion_uncertain = self._plan_uncertain = False
        self._completion_needs_reload = False
        self.completion_epoch, self.completion_revision = bridge.epoch, bridge.revision
        self.completion_date = business_date or QDate.currentDate().toString("yyyy-MM-dd")
        self.destroyed.connect(lambda *_: setattr(self, "closed", True))
        self.plan_snapshot = None
        self.plan_generation = 0
        self.plan_ready = False
        self.saving_plan = False
        self.closed = False
        self.dialogs = []
        self.finished.connect(lambda _: setattr(self, "closed", True))
        self.setWindowTitle(entity.get("title", "事项"))
        self.resize(760, 640) if entity["type"] == "note" else self.resize(610, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(15)
        layout.addWidget(plain_label("交付 / 检查点" if entity["type"] == "milestone" else label_type(entity["type"]), "Eyebrow"))
        layout.addWidget(plain_label(entity.get("display_title") or entity["title"], "DialogHeading"))
        if entity.get("owner_label"): layout.addWidget(plain_label(entity["owner_label"], "StatusPill"))
        data = entity.get("data", {})
        hints = [] if entity.get("type") in {"task", "note", "topic"} else [label_status(entity.get("status"))]
        if data.get("due_date"):
            hints.append("截止 " + data["due_date"] + (" " + data["due_time"] if data.get("due_time") else ""))
        if data.get("estimated_minutes") is not None:
            hints.append(f"预计 {data['estimated_minutes']} 分钟")
        if hints:
            layout.addWidget(plain_label(" · ".join(hints), "Quiet"))
        details = QWidget(); self.details_area = details; details_layout = QVBoxLayout(details); details_layout.setContentsMargins(0, 0, 6, 0); details_layout.setSpacing(12)
        detail_scroll = QScrollArea(); detail_scroll.setWidgetResizable(True); detail_scroll.setFrameShape(QFrame.Shape.NoFrame); detail_scroll.setWidget(details); layout.addWidget(detail_scroll, 1)
        for key, heading in [("completion_gate", "完成标准"), ("notes", "说明"), ("description", "说明"), ("content", "内容"), ("acceptance", "需要交付或达到的结果"), ("source_text", "来源与依据")]:
            if data.get(key):
                details_layout.addWidget(plain_label(heading, "SectionHeading"))
                if entity["type"] == "note" and key == "content":
                    content = NoteReader(); content.setMinimumHeight(260)
                    content.set_note_text(str(data[key]), data.get("content_format"))
                else:
                    content = plain_label(str(data[key])); content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                details_layout.addWidget(content)
        details_layout.addStretch()
        if entity['type'] == 'task' and not entity.get('archived'):
            child_section = QWidget(); child_layout = QVBoxLayout(child_section); child_layout.setContentsMargins(0, 0, 0, 0)
            self.children_note = plain_label('正在读取子任务…', 'Quiet'); child_layout.addWidget(self.children_note)
            self.child_tasks = QTreeWidget(); self.child_tasks.setRootIsDecorated(False)
            self.child_tasks.setHeaderLabels(['子任务', '完成标准']); self.child_tasks.setColumnWidth(0, 250)
            self.child_tasks.setMinimumHeight(130); self.child_tasks.setMaximumHeight(210)
            self.child_tasks.itemDoubleClicked.connect(self.open_child); child_layout.addWidget(self.child_tasks)
            child_actions = QHBoxLayout()
            self.children_previous = make_button('上一页子任务', self.previous_children); child_actions.addWidget(self.children_previous)
            self.children_more = make_button('下一页子任务', self.next_children); child_actions.addWidget(self.children_more)
            child_actions.addWidget(make_button('打开子任务', self.open_child)); child_actions.addStretch(); child_layout.addLayout(child_actions)
            details_layout.insertWidget(details_layout.count() - 1, child_section)
            self.children_section = child_section
            self.load_children()
        if entity["type"] == "task" and not entity.get("archived"):
            quick = QHBoxLayout()
            self.complete_button = make_button("标记未完成" if (entity.get("completion_state") == "done" if entity.get("completion_state") is not None else entity.get("status") == "done") else "标记完成", self.mark_complete, True)
            quick.addWidget(self.complete_button); quick.addStretch(); layout.addLayout(quick)
            self.completion_note = plain_label("完成记录与课程任务、补欠和当天复盘同步；不会自动确认到课、提交或掌握。", "Quiet")
            layout.addWidget(self.completion_note)
            layout.addWidget(plain_label("加入日计划后，也可在今天页直接记录完成情况。", "Quiet"))
            entry = QHBoxLayout()
            self.plan_date = QDateEdit(QDate.fromString(business_date, "yyyy-MM-dd") if business_date else QDate.currentDate())
            self.plan_date.setDisplayFormat("yyyy-MM-dd"); self.plan_date.setCalendarPopup(True); install_calendar(self.plan_date)
            entry.addWidget(self.plan_date)
            self.join_plan_button = make_button("加入这天计划", self.join_plan, True)
            self.join_plan_button.setEnabled(False); entry.addWidget(self.join_plan_button); entry.addStretch(); layout.addLayout(entry)
            self.plan_note = plain_label("正在读取当天安排…", "Quiet"); layout.addWidget(self.plan_note)
            self.plan_date.dateChanged.connect(self.load_plan); self.load_plan()
            details_layout.insertWidget(details_layout.count() - 1, make_button('查看与设置前后依赖', self.open_dependencies))
            from .gui_task_batch import can_split_task
            self.split_button = make_button('拆分为独立子任务…', self.split_task)
            self.split_button.setEnabled(can_split_task(entity))
            details_layout.insertWidget(details_layout.count() - 1, self.split_button)
        elif entity["type"] == "milestone":
            layout.addWidget(plain_label("这里记录交付或检查点，不直接算作每日任务。长期要求和学习建议应先核对来源，再决定怎样安排。", "Quiet"))
            if has_preparation_date(entity):
                layout.addWidget(make_button(preparation_label(entity), self.open_recurring), alignment=Qt.AlignmentFlag.AlignLeft)
                layout.addWidget(plain_label("提前准备只针对这个明确截止日期生成一次任务。", "Quiet"))
            else:
                layout.addWidget(plain_label("尚无可用于提前准备的明确日期。可先编辑说明与日期；原记录会保留。", "Quiet"))
        layout.addStretch()
        row = QHBoxLayout()
        self.edit_button = make_button("编辑笔记" if entity["type"] == "note" else "编辑说明与日期" if entity["type"] == "milestone" else "编辑", lambda: (self.accept(), on_edit(self.entity)) if on_edit else None, True)
        self.edit_button.setEnabled(on_edit is not None and not entity.get("archived"))
        row.addWidget(self.edit_button)
        self.assistant_button = None
        if entity["type"] == "note" and on_codex:
            self.assistant_button = make_button("请助手整理", lambda: (self.accept(), on_codex(entity)), parent=self)
            row.addWidget(self.assistant_button); self.assistant_button.setVisible(assistants_visible)
        if entity["type"] == "task":
            self.delete_button = make_button("恢复任务" if entity.get("archived") else "删除任务", self.delete_task)
            self.delete_button.setObjectName("DeleteTask")
            row.addWidget(self.delete_button)
        row.addStretch()
        row.addWidget(make_button("关闭", self.accept))
        layout.addLayout(row)

    def set_assistants_visible(self, visible):
        if self.assistant_button: self.assistant_button.setVisible(bool(visible))

    def load_children(self):
        if self.closed or self.entity['type'] != 'task' or self.entity.get('archived'): return
        self.children_generation += 1; generation = self.children_generation
        self.children_previous.setEnabled(False); self.children_more.setEnabled(False)
        def loaded(result):
            if self.closed or generation != self.children_generation: return
            self.child_tasks.clear()
            for entity in result.get('items', []):
                item = QTreeWidgetItem([entity['title'], str(entity.get('data', {}).get('completion_gate') or '尚未填写')])
                item.setData(0, Qt.ItemDataRole.UserRole, entity)
                for column in range(2): item.setToolTip(column, item.text(column))
                self.child_tasks.addTopLevelItem(item)
            self.children_next = result.get('next_offset')
            total = result.get('total', len(result.get('items', [])))
            self.children_note.setText(f'子任务 · 共 {total} 项。每项有独立完成记录；完成全部子任务不会自动确认原任务完成。' if total else '尚无子任务。可以把大任务拆成有独立完成标准的步骤。')
            self.child_tasks.setVisible(bool(total))
            self.children_previous.setEnabled(bool(self.children_history)); self.children_more.setEnabled(self.children_next is not None)
            if self.child_tasks.topLevelItemCount(): self.child_tasks.setCurrentItem(self.child_tasks.topLevelItem(0))
        def failed(error):
            if not self.closed and generation == self.children_generation: self.children_note.setText('子任务读取失败：' + error.get('message', str(error)))
        self.bridge.query('list', loaded, failed, type='task', parent_id=self.entity['id'], limit=20, offset=self.children_offset)

    def next_children(self):
        if self.children_more.isEnabled() and self.children_next is not None:
            self.children_history.append(self.children_offset); self.children_offset = self.children_next; self.load_children()

    def previous_children(self):
        if self.children_previous.isEnabled() and self.children_history:
            self.children_offset = self.children_history.pop(); self.load_children()

    def open_child(self, *_):
        item = self.child_tasks.currentItem()
        if item: self.open_child_id(item.data(0, Qt.ItemDataRole.UserRole)['id'])

    def open_child_id(self, identifier):
        if self.closed: return
        if self.on_open: self.on_open(identifier); return
        def loaded(result):
            if self.closed: return
            dialog = TaskDetailDialog(self.bridge, result['entity'], self, self.on_edit, on_saved=self.child_saved, business_date=self.completion_date)
            self.dialogs.append(dialog)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dialog.finished.connect(lambda *_:self.dialogs.remove(dialog) if dialog in self.dialogs else None)
            dialog.open()
        self.bridge.query('get', loaded, lambda error: self.children_note.setText(error.get('message', str(error))) if not self.closed else None, id=identifier, display=True)

    def child_saved(self, receipt):
        if not self.closed:
            self.completion_epoch = receipt.get('epoch', self.bridge.epoch)
            self.completion_revision = receipt.get('revision', self.bridge.revision)
            self.children_offset, self.children_history = 0, []
            self.load_children()
        if self.on_saved: self.on_saved(receipt)

    def split_task(self):
        from .gui_task_batch import TaskBatchDialog, can_split_task
        if self.closed or self._detail_write_locked() or not can_split_task(self.entity): return
        dialog = TaskBatchDialog(self.bridge, self, source=self.entity, on_saved=self.child_saved, on_open=self.open_child_id,
                                 on_saved_ids=self.show_split_results, on_plan=self.plan_split_results)
        self.dialogs.append(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.finished.connect(lambda *_:self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.open()

    def _split_host(self):
        host = self.parentWidget()
        while host is not None:
            if hasattr(host, 'tasks_page') and callable(getattr(host, 'manual_plan', None)):
                return host
            host = host.parentWidget()
        return None

    def show_split_results(self, ids):
        if self.closed: return
        host = self._split_host()
        if host is not None:
            host.navigate('tasks')
            host.tasks_page.show_batch_tasks(list(ids))
            # Successful results may be several dialogs deep. Close only this
            # saved result branch so the requested library is actually visible.
            for child in self.dialogs[:]:
                if getattr(child, 'saved', False): child.accept()
            current = self
            while isinstance(current, TaskDetailDialog):
                parent = current.parentWidget(); current.accept(); current = parent
            host.raise_(); host.activateWindow()
        else:
            self.children_offset, self.children_history = 0, []
            self.load_children()

    def plan_split_results(self, ids):
        if self.closed: return
        def loaded(result):
            if self.closed: return
            host = self._split_host()
            if host is not None:
                host.manual_plan(result['date'], task_ids=list(ids))
                return
            from .gui_workflows import PlanDialog
            dialog = PlanDialog(self.bridge, self, self.child_saved,
                                date=QDate.fromString(result['date'], 'yyyy-MM-dd'), task_ids=list(ids))
            self.dialogs.append(dialog)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dialog.finished.connect(lambda *_: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
            dialog.open()
        self.bridge.query('task_pool', loaded,
                          lambda error: self.children_note.setText(error.get('message', str(error))) if not self.closed else None,
                          limit=1)

    def open_dependencies(self):
        if self._detail_write_locked():return
        def saved(receipt):
            if not self.closed:
                self.completion_epoch = receipt.get('epoch', self.bridge.epoch)
                self.completion_revision = receipt.get('revision', self.bridge.revision)
                self.load_plan()
            if self.on_saved: self.on_saved(receipt)
        dialog = TaskDependenciesDialog(self.bridge, self.entity, self, saved)
        self.dialogs.append(dialog); dialog.open()

    def _detail_write_locked(self):
        return self.completion_saving or self.saving_plan or self._completion_request is not None or self._plan_request is not None

    def _write_controls(self):
        locked = self._detail_write_locked()
        self.details_area.setEnabled(not locked)
        self.edit_button.setEnabled(not locked and self.on_edit is not None and not self.entity.get('archived'))
        if hasattr(self, 'delete_button'):self.delete_button.setEnabled(not locked)
        if hasattr(self, 'split_button'):
            from .gui_task_batch import can_split_task
            self.split_button.setEnabled(not locked and can_split_task(self.entity))
        if hasattr(self, 'complete_button'):
            self.complete_button.setEnabled(not self.completion_saving and not self.saving_plan and self._plan_request is None)
            self.plan_date.setEnabled(not locked)
            self.join_plan_button.setEnabled(not self.completion_saving and not self.saving_plan and self._completion_request is None and (self.plan_ready or self._plan_request is not None or self.join_plan_button.text()=='重新读取安排'))

    @staticmethod
    def _result_unknown(error, was_unknown):
        return write_result_unknown(error, was_unknown)

    def _allow_detail_close(self):
        if not self._detail_write_locked():return True
        message='请先等待保存结束或核对上次保存结果，再关闭。'
        if self._completion_request is not None:self.completion_note.setText(message)
        if self._plan_request is not None:self.plan_note.setText(message)
        return False

    def accept(self):
        if self._allow_detail_close():super().accept()

    def reject(self):
        if self._allow_detail_close():super().reject()

    def closeEvent(self,event):
        event.ignore();self.reject()

    def mark_complete(self):
        if self.closed or self.completion_saving or self.saving_plan or self._plan_request is not None:return
        if self._completion_needs_reload and self._completion_request is None:
            self.completion_saving=True;self._write_controls()
            def loaded(result):
                if self.closed:return
                self.completion_saving=False;self._completion_needs_reload=False
                self.entity=result['entity'];self.completion_epoch=result.get('epoch',self.bridge.epoch);self.completion_revision=result.get('revision',self.bridge.revision)
                current=self.entity.get('completion_state')=='done' if self.entity.get('completion_state') is not None else self.entity.get('status')=='done'
                self.complete_button.setText('标记未完成' if current else '标记完成')
                self.completion_note.setText('已读取最新实际结果，请核对后再选择是否修改。');self._write_controls()
            def failed(error):
                if self.closed:return
                self.completion_saving=False;self.completion_note.setText(error.get('message',str(error)));self._write_controls()
            self.bridge.query('get',loaded,failed,id=self.entity['id'],display=True);return
        if self._completion_request is None:
            current=self.entity.get('completion_state')=='done' if self.entity.get('completion_state') is not None else self.entity.get('status')=='done'
            payload={'target_id':self.entity['id'],'target_version':self.entity['version'],'business_date':self.completion_date,'result':'incomplete' if current else 'done'}
            self._completion_request=(payload,{'epoch':self.completion_epoch,'expected_revision':self.completion_revision,'request_id':str(uuid.uuid4())})
        payload,options=self._completion_request
        self.completion_saving=True;self.completion_note.setText('正在保存实际结果…');self._write_controls()
        def saved(receipt):
            self.completion_saving=self._completion_uncertain=False;self._completion_request=None
            if self.on_saved:self.on_saved(receipt)
            if not self.closed:self.accept()
        def failed(error):
            self.completion_saving=False
            if self.closed:return
            self._completion_uncertain=self._result_unknown(error,self._completion_uncertain)
            if not self._completion_uncertain:self._completion_request=None;self._completion_needs_reload=True
            self.complete_button.setText('核对上次保存结果' if self._completion_uncertain else '重新读取任务')
            self.completion_note.setText(error.get('message',str(error))+(' 将核对同一次完成记录，不会重复新增。' if self._completion_uncertain else ' 输入仍保留，请重新读取任务后核对。'))
            self._write_controls()
        self.bridge.command('set_task_completion',copy.deepcopy(payload),saved,failed,**options)

    def delete_task(self):
        if self._detail_write_locked():
            return
        dialog = DeleteTaskDialog(self.bridge, self.entity, self, self.on_saved)
        try:
            dialog.exec()
            previous_version = self.entity["version"]
            self.entity = dialog.entity
            if self.entity.get("archived") or self.entity["version"] != previous_version:
                self.accept()
        finally:
            dialog.deleteLater()

    def load_plan(self, *_):
        if self.closed or self._plan_request is not None or self._completion_request is not None:return
        self.plan_generation += 1; generation = self.plan_generation
        self.plan_ready = False; self.join_plan_button.setEnabled(False); self.join_plan_button.setText('加入这天计划')
        day = self.plan_date.date().toString('yyyy-MM-dd')
        def loaded(result):
            if self.closed or generation != self.plan_generation or self._plan_request is not None:return
            self.plan_snapshot=result.get('plan');self.plan_ready=True
            self.plan_epoch=result.get('epoch',self.bridge.epoch);self.plan_revision=result.get('revision',self.bridge.revision)
            self.join_plan_button.setEnabled(not self.saving_plan and self._completion_request is None)
            self.plan_note.setText('加入后保留已有安排；重复加入不会新增一项。' if self.plan_snapshot else '这一天还没有计划。加入时会建立按先后顺序的计划，不推定具体时间。')
        def failed(error):
            if not self.closed and generation == self.plan_generation:
                self.plan_note.setText(error.get('message',str(error)));self.join_plan_button.setEnabled(True);self.join_plan_button.setText('重新读取安排')
        self.bridge.query('daily_tasks',loaded,failed,date=day,limit=1)

    def join_plan(self):
        if self.closed or self.saving_plan or self.completion_saving or self._completion_request is not None:return
        if self._plan_request is None:
            if not self.plan_ready:self.load_plan();return
            day=self.plan_date.date().toString('yyyy-MM-dd')
            if self.plan_snapshot and self.plan_snapshot.get('mode')=='rest':
                self.plan_note.setText('这一天已设为休息日。请在今天页查看并调整当天安排后再加入任务。');self.join_plan_button.setEnabled(False);return
            payload={'date':day,'target_id':self.entity['id'],'plan_id':None,'plan_version':None}
            if self.plan_snapshot:payload.update(plan_id=self.plan_snapshot['id'],plan_version=self.plan_snapshot['version'])
            self._plan_request=(payload,{'epoch':self.plan_epoch,'expected_revision':self.plan_revision,'request_id':str(uuid.uuid4())})
        payload,options=self._plan_request;day=payload['date']
        self.saving_plan=True;self.plan_note.setText('正在加入 '+day+' 的安排…');self._write_controls()
        def saved(receipt):
            self.saving_plan=self._plan_uncertain=False;self._plan_request=None
            if self.on_saved:self.on_saved(receipt)
            if self.closed:return
            self._write_controls();self.load_plan();self.plan_note.setText('已加入 '+day+' 的计划，可在当天复盘中确认完成情况。')
        def failed(error):
            self.saving_plan=False
            if self.closed:return
            self._plan_uncertain=self._result_unknown(error,self._plan_uncertain)
            if not self._plan_uncertain:self._plan_request=None;self.plan_ready=False
            self.join_plan_button.setText('核对上次保存结果' if self._plan_uncertain else '重新读取安排')
            self.plan_note.setText(error.get('message',str(error))+(' 日期和原请求保持锁定，将核对同一次加入操作。' if self._plan_uncertain else ' 输入仍保留，请读取最新计划后再加入。'))
            self._write_controls()
        self.bridge.command('add_to_plan',copy.deepcopy(payload),saved,failed,**options)

    def open_recurring(self):
        if not has_preparation_date(self.entity): return
        from .gui_recurring import RecurringDialog
        dialog = RecurringDialog(self.bridge, self.entity, self, self.on_saved)
        self.dialogs.append(dialog); dialog.open()
