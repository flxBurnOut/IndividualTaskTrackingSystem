"""Entity editing and feedback forms."""
from __future__ import annotations

import copy
import uuid
from .gui_calendar import install_calendar
from .schemas import RESERVED_TYPES
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QTextEdit, QVBoxLayout, QWidget,
    QMessageBox
)
from .gui_form_fields import (
    TYPE_LABELS, STATUS_LABELS, FIELD_LABELS, label_type, label_status, location_label, readable,
    FormDialog, DeleteTaskDialog, EntityPicker, FieldEditor,
)


FORM_PROFILES = {
    'course': {'name':'课程', 'title':'课程名称', 'placeholder':'例如：工程数学',
        'intro':'先建立课程本身，再在课程中整理任务、课次和资料。课程可以独立存在，不需要放进另一个项目。',
        'fields':['code','notes'], 'labels':{'code':'课程代码（可选）','notes':'课程说明','term':'学期名称','semester_start':'学期开始日期','semester_end':'学期结束日期'},
        'hints':{'code':'例如课程编号；没有编号可以留空。','notes':'记录课程范围、平台或其他需要保留的说明。','term':'例如 2030 第一学期；未确认可留空。','semester_start':'填写实际开始日，所在周为第 1 周，周次按周一划分。日期未知时可留空。','semester_end':'只填写已经明确的学期结束日期。'}},
    'project': {'name':'项目', 'title':'项目名称', 'placeholder':'例如：完成课程展示作品',
        'intro':'项目围绕一个可验收的结果组织工作。先写目标，再逐步加入阶段、任务和资料。',
        'fields':['purpose','acceptance','due_date'], 'labels':{'purpose':'想达到什么结果','acceptance':'怎样算项目完成','due_date':'项目截止日期'},
        'hints':{'purpose':'说明这件事为什么要做、最终要得到什么。','acceptance':'列出需要交付或验证的结果；未知条件可暂时留空。'}},
    'activity': {'name':'活动', 'title':'活动名称', 'placeholder':'例如：比赛、分享会或参访',
        'intro':'建立一次活动，集中管理参与任务和资料。具体时段可在活动下另建日程，不必把活动归入其他项目。',
        'fields':['notes','due_date'], 'labels':{'notes':'活动说明','due_date':'报名或提交截止日'},
        'hints':{'notes':'可记录地点、参与方式、联系人或需要准备的内容。','due_date':'仅在确有报名或提交期限时填写；不是自动推定的活动时间。'}},
    'task': {'name':'任务', 'title':'要做什么', 'placeholder':'例如：独立完成两道练习并核对',
        'intro':'任务是一件可以直接行动的事。明确完成条件，必要时选择课程、项目或其他归属。',
        'fields':['completion_gate','estimated_minutes','due_date'], 'labels':{'completion_gate':'怎样算完成','estimated_minutes':'预计用时（分钟）','due_date':'截止日期'},
        'hints':{'completion_gate':'写清需要达到的结果；预计用时不会缩减完成条件。'}},
    'domain': {'name':'分类', 'title':'分类名称', 'placeholder':'例如：学习、健康、职业',
        'intro':'分类用于长期整理不同课程、项目和活动，例如学习、健康或职业。分类本身不表示一项待完成任务。',
        'fields':['notes'], 'labels':{'notes':'分类说明'}},
    'goal': {'name':'目标', 'title':'目标名称', 'placeholder':'例如：形成稳定的学习习惯',
        'intro':'目标描述希望达到的长期状态。目标可关联不同项目，不必把所有工作收进一条父子链。',
        'fields':['success_criteria','due_date'], 'labels':{'success_criteria':'如何判断目标达成','due_date':'希望达成的日期'}},
    'phase': {'name':'阶段', 'title':'阶段名称', 'placeholder':'例如：完成资料收集',
        'intro':'阶段属于项目，用来组织这一段工作的任务和里程碑。阶段完成条件与每个任务的结果分别保留。',
        'fields':['exit_gate','target_date'], 'labels':{'exit_gate':'进入下一阶段前要完成什么','target_date':'预计推进日期'}},
    'milestone': {'name':'交付 / 检查点', 'title':'要交付或检查什么', 'placeholder':'例如：提交实验报告、完成项目演示',
        'intro':'记录一项可检查的交付或阶段结果。长期要求可留在笔记，具体行动放在任务中；这里不会自动生成每日任务。',
        'fields':['acceptance','due_date','notes','source_text'], 'labels':{'acceptance':'需要交付或达到的结果','due_date':'明确截止日期','notes':'说明','source_text':'来源与依据'},
        'hints':{'due_date':'只填写已经确认的日期。未定日期的旧记录仍可保存，但不会显示提前准备入口。','source_text':'保留课程通知、资料页码或你的明确说明，便于核对这项记录的含义。'}},
    'topic': {'name':'知识点', 'title':'知识点名称', 'placeholder':'例如：向量的几何意义',
        'intro':'知识点整理要理解的内容。建立条目不代表已经学习或掌握。',
        'fields':['description'], 'labels':{'description':'知识范围'}},
    'note': {'name':'笔记', 'title':'笔记标题', 'placeholder':'给这份内容一个容易查找的名称',
        'intro':'保存内容与来源；写成笔记不会自动创建任务或改变完成状态。',
        'fields':['content'], 'labels':{'content':'正文'}},
    'event': {'name':'日程', 'title':'日程名称', 'placeholder':'例如：课程、面试或出行',
        'intro':'记录已知日期和时段。时间未确定时可留空，不会被当作空闲时间。',
        'fields':['date','start','end','recurrence','until','location','notes','source_text'], 'labels':{'date':'第一次发生日期','start':'开始时间','end':'结束时间','recurrence':'重复方式','until':'重复结束日期','location':'地点（可选）','notes':'日程说明','source_text':'来源与依据'},
        'hints':{'recurrence':'无重复表示只发生一次。每周等重复日程按各次发生日期安排准备。','until':'仅在重复日程有明确结束日期时填写。','source_text':'保留时间表、通知或你的确认依据。'}},
    'assessment': {'name':'评分项目','title':'评分项目名称','placeholder':'例如：期末笔试、课程项目',
        'intro':'登记课程如何计分。权重不是已得成绩，也不表示这部分学习或提交已经完成。',
        'fields':['weight','due_date','source_text'],'labels':{'weight':'占总评百分比（%）','due_date':'相关截止日期','source_text':'评分依据'},
        'hints':{'weight':'填写已经确认的总评权重，未知时保持未填写。'}},
}


class EntityForm(FormDialog):
    def __init__(self, bridge, capabilities, parent=None, entity=None, default_type="task", parent_entity=None, on_saved=None, initial_payload=None, workflow=None):
        super().__init__("编辑事项" if entity else "新建事项", parent)
        self.bridge = bridge
        self.epoch = bridge.epoch
        self.edit_revision = getattr(bridge, 'revision', None)
        self.entity = entity
        self.saving = False
        self._submission = None
        self._submission_options = None
        self._uncertain = False
        self._discard_close = False
        self.initial_payload = initial_payload or {}
        self.workflow = workflow
        self.on_saved = on_saved
        types = capabilities.get("types", [])
        self.types = {t["id"]: t for t in types} if isinstance(types, list) else types
        if not entity:
            reserved = RESERVED_TYPES
            self.types = {k: v for k, v in self.types.items() if k not in reserved and not v.get("read_only")}
        self.context_parent = parent_entity
        chosen = entity['type'] if entity else default_type
        self.parent_id = entity.get('parent_id') if entity else (parent_entity or {}).get('id', self.initial_payload.get('parent_id'))
        self.ignored_context = False
        if not entity and parent_entity and parent_entity.get('type') not in self.types.get(chosen, {}).get('parent_types', []):
            self.parent_id, self.context_parent, self.ignored_context = None, None, True
        self.fields = {}
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignTop)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.intro = QLabel()
        self.intro.setWordWrap(True)
        self.intro.setObjectName('Hint')
        self.body_layout.addWidget(self.intro)
        self.body_layout.addLayout(self.form)
        self.type_box = QComboBox()
        for key, definition in self.types.items():
            self.type_box.addItem("分类" if key == "domain" else definition.get("label", label_type(key)), key)
        chosen = entity["type"] if entity else default_type
        i = self.type_box.findData(chosen)
        if i >= 0:
            self.type_box.setCurrentIndex(i)
        self.type_box.setEnabled(entity is None)
        self.form.addRow("类型", self.type_box)
        self.form.setRowVisible(self.type_box, False)
        self.setWindowTitle(("编辑" if entity else "新建") + self.types.get(chosen, {}).get("label", label_type(chosen)))
        self.title_edit = QLineEdit(entity.get("title", "") if entity else self.initial_payload.get("title", ""))
        self.title_edit.setPlaceholderText("要做的事或需要保存的信息")
        self.title_label = QLabel("名称 *")
        self.form.addRow(self.title_label, self.title_edit)
        self.status_box = QComboBox()
        for status in ("pending", "planned", "active", "blocked", "done", "cancelled", "draft", "failed"):
            self.status_box.addItem(label_status(status), status)
        if entity:
            status = entity.get("status", "active")
            i = self.status_box.findData(status)
            if i < 0:
                self.status_box.addItem(label_status(status), status)
                i = self.status_box.count() - 1
            self.status_box.setCurrentIndex(i)
        self.period_box = QComboBox()
        self.period_box.addItem("按学期名称或当前学期归属", "")
        self.period_supported = 'create_academic_term' in capabilities.get('commands', [])
        self.period_loaded = False
        self.form.addRow("所属学期",self.period_box)
        self.form.addRow("状态", self.status_box)
        self.form.setRowVisible(self.status_box, False)
        self.parent_label = QLabel()
        self.parent_area = QWidget()
        parent_layout = QVBoxLayout(self.parent_area)
        parent_layout.setContentsMargins(0, 0, 0, 0)
        self.classification_enabled = QCheckBox('按长期分类整理（可选）')
        parent_layout.addWidget(self.classification_enabled)
        self.parent_picker = QWidget()
        parent_row = QHBoxLayout(self.parent_picker)
        parent_row.setContentsMargins(0, 0, 0, 0)
        self.parent_button = QPushButton('选择位置…')
        self.parent_button.clicked.connect(self.choose_parent)
        self.clear_parent_button = QPushButton('清除')
        self.clear_parent_button.clicked.connect(self.clear_parent)
        parent_row.addWidget(self.parent_button, 1)
        parent_row.addWidget(self.clear_parent_button)
        parent_layout.addWidget(self.parent_picker)
        from .gui_layout import ReadingLabel
        self.parent_path = ReadingLabel('', 'Quiet')
        parent_layout.addWidget(self.parent_path)
        self.parent_info = QLabel()
        self.parent_info.setWordWrap(True)
        self.parent_info.setObjectName('Hint')
        parent_layout.addWidget(self.parent_info)
        self.form.addRow(self.parent_label, self.parent_area)
        self.classification_enabled.toggled.connect(self._classification_changed)
        if self.parent_id:
            if not self.context_parent: self.parent_button.setText('正在读取位置…')
            selected_parent = self.parent_id
            self.bridge.query('get', lambda result: self._show_parent_location(result['entity']) if self.parent_id == selected_parent else None,
                              lambda _: self.parent_button.setText('位置暂不可读取'), id=self.parent_id, include_path=True)
        self.event_owner_id = (entity or {}).get("data", {}).get("owner_id") if entity else self.initial_payload.get("data", {}).get("owner_id")
        self.owner_row = QWidget()
        owner_layout = QHBoxLayout(self.owner_row)
        owner_layout.setContentsMargins(0, 0, 0, 0)
        self.owner_button = QPushButton("未关联")
        self.owner_button.clicked.connect(self.choose_event_owner)
        self.clear_owner_button = QPushButton("清除")
        self.clear_owner_button.clicked.connect(self.clear_event_owner)
        owner_layout.addWidget(self.owner_button, 1)
        owner_layout.addWidget(self.clear_owner_button)
        self.form.addRow("关联项目或课程", self.owner_row)
        if self.event_owner_id:
            expected_owner = self.event_owner_id
            self.owner_button.setText("正在读取关联事项…")
            self.bridge.query("get", lambda result: self.owner_button.setText(result["entity"]["title"]) if self.event_owner_id == expected_owner else None, lambda _: self.owner_button.setText("关联事项暂不可读取"), id=expected_owner)
        self.field_area = QWidget()
        self.field_layout = QFormLayout(self.field_area)
        self.field_layout.setContentsMargins(0, 12, 0, 0)
        self.field_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.body_layout.addWidget(self.field_area)
        self.more_fields = QPushButton('更多信息')
        self.more_fields.setCheckable(True)
        self.more_fields.toggled.connect(self.toggle_more_fields)
        self.body_layout.addWidget(self.more_fields)
        self.form_hint = QLabel()
        self.form_hint.setWordWrap(True)
        self.form_hint.setObjectName('Hint')
        self.body_layout.addWidget(self.form_hint)
        self.body_layout.addStretch(1)
        self.type_box.currentIndexChanged.connect(self.rebuild_fields)
        self.rebuild_fields()
        self._initial_form = self._form_state()
        self.buttons.accepted.connect(self.save)
        if entity and entity["type"] == "task":
            self.delete_button = QPushButton("恢复任务" if entity.get("archived") else "删除任务")
            self.delete_button.setObjectName("DeleteTask")
            self.delete_button.clicked.connect(self.delete_task)
            self.buttons.addButton(self.delete_button, QDialogButtonBox.ButtonRole.ActionRole)

        from .gui_tutorials import install_dialog_tutorial
        install_dialog_tutorial(self, 'editor')

    def delete_task(self):
        dialog = DeleteTaskDialog(self.bridge, self.entity, self, self.on_saved)
        try:
            dialog.exec()
            self.entity = dialog.entity
            if self.entity.get("archived"):
                self.accept()
        finally:
            dialog.deleteLater()

    def rebuild_fields(self):
        while self.field_layout.rowCount():
            self.field_layout.removeRow(0)
        self.fields.clear()
        definition = self.types.get(self.type_box.currentData(), {})
        academic = self.type_box.currentData() in ('course','timetable')
        self.form.setRowVisible(self.period_box, academic and self.period_supported)
        if academic and self.period_supported and not self.period_loaded:
            self.period_loaded=True
            def periods(result):
                from shiboken6 import isValid
                if not isValid(self):return
                for row in result.get('items',[]):self.period_box.addItem(row['title'],row['id'])
                self.period_box.addItem('暂不分配学期','unassigned')
                if self.entity:self.period_box.setItemText(0,'保留现有归属')
                elif result.get('current_id'):
                    current=next((r['title'] for r in result['items'] if r['id']==result['current_id']),'')
                    self.period_box.setItemText(0,'默认 · '+current)
            self.bridge.query('academic_terms',periods,self.error)
        is_event = self.type_box.currentData() == "event"
        self.form.setRowVisible(self.owner_row, is_event)
        self._configure_profile()
        self._configure_parent()
        raw_fields = definition.get("fields", {})
        if isinstance(raw_fields, list):
            raw_fields = {f.get("id", f.get("name")): f for f in raw_fields}
        raw_fields = dict(raw_fields)
        if self.type_box.currentData() in {"task", "milestone", "event"}:
            raw_fields.setdefault("source_text", {"id": "source_text", "label": "来源与依据", "type": "multiline"})
        if is_event:
            raw_fields.setdefault("location", {"id": "location", "label": "地点", "type": "text"})
        old_status = self.status_box.currentData()
        self.status_box.clear()
        for key, label in definition.get("statuses", {"pending": "待确认", "active": "进行中", "done": "已完成"}).items():
            self.status_box.addItem(label, key)
        index = self.status_box.findData(old_status)
        if index >= 0:
            self.status_box.setCurrentIndex(index)
        current = self.entity.get("data", {}) if self.entity else self.initial_payload.get("data", {})
        profile = FORM_PROFILES.get(self.type_box.currentData(), {})
        primary = profile.get('fields', list(raw_fields))
        if current.get('source_text') and 'source_text' not in primary:
            primary = [*primary, 'source_text']
        self.primary_field_names = [key for key in primary if key in raw_fields]
        essentials = set(self.primary_field_names)
        raw_fields = {key: raw_fields[key] for key in [*self.primary_field_names, *(k for k in raw_fields if k not in essentials)]}
        self.extra_fields = []
        for key, spec in raw_fields.items():
            if self.type_box.currentData() == "task" and key.startswith("catchup_"):
                continue  # Edited through the dedicated catch-up workflow.
            if key in ("id", "title", "status", "parent_id", "version"):
                continue
            spec = spec if isinstance(spec, dict) else {"type": spec}
            if self.type_box.currentData() == 'task':
                from .gui_task_fields import TaskFieldEditor
                editor = TaskFieldEditor(key, spec, current.get(key), self)
            else:
                editor = FieldEditor(key, spec, current.get(key), self)
            self.fields[key] = editor
            if spec.get("read_only"):
                editor.setEnabled(False)
                editor.setToolTip("此字段所属模块已停用，历史值保持不变")
            label = profile.get('labels', {}).get(key, spec.get('label', FIELD_LABELS.get(key, key)))
            self.field_layout.addRow(label, editor)
            hint = profile.get('hints', {}).get(key)
            if hint:
                editor.setToolTip(hint)
                if isinstance(editor.editor, (QTextEdit, QLineEdit)):
                    editor.editor.setPlaceholderText(hint)
            if key not in essentials and current.get(key) is None:
                self.extra_fields.append(editor)
                self.field_layout.setRowVisible(editor, self.more_fields.isChecked())
            elif spec.get('type') in {'text','multiline'}:
                editor.enabled.setChecked(True)
                editor.enabled.hide()

        if self.type_box.currentData() == 'task':
            from .gui_layout import ActionRow
            self.task_properties = ActionRow()
            self.field_layout.insertRow(0, self.task_properties)
            for key, caption in (('due_date', '截止日期'), ('estimated_minutes', '预计用时')):
                if key not in self.fields: continue
                editor = self.fields[key]
                button = QPushButton(); button.setCheckable(True)
                button.setAccessibleName('编辑' + caption)
                def update_caption(e=editor, b=button, title=caption):
                    b.setText(title + '：' + e.display_value())
                editor.changed.connect(update_caption); update_caption()
                button.toggled.connect(lambda checked, e=editor: (self.field_layout.setRowVisible(e, checked), e.editor.setFocus() if checked else None))
                self.field_layout.setRowVisible(editor, False)
                self.task_properties.addWidget(button)

        if self.entity is None:
            index = self.status_box.findData('active')
            if index >= 0:
                self.status_box.setCurrentIndex(index)
        self.more_fields.setVisible(bool(self.extra_fields) or self.entity is not None)
        self.more_fields.setText(('收起学期信息' if self.more_fields.isChecked() else '学期与更多信息') if self.type_box.currentData() == 'course' else ('收起更多信息' if self.more_fields.isChecked() else '更多信息'))
        if not raw_fields:
            editor = FieldEditor("description", {"type": "text", "label": "说明"}, current.get("description"), self)
            self.fields["description"] = editor
            self.field_layout.addRow("说明", editor)

    def _configure_profile(self):
        kind = self.type_box.currentData()
        profile = FORM_PROFILES.get(kind, {})
        name = profile.get('name', self.types.get(kind, {}).get('label', label_type(kind)))
        title = ('编辑' if self.entity else '新建') + name
        if not self.entity and kind == 'project' and self.context_parent and self.context_parent.get('type') == 'project':
            title = '新建子项目'
        self.setWindowTitle(title)
        self.heading.setText(title)
        self.title_label.setText(profile.get('title', '名称') + ' *')
        self.title_edit.setPlaceholderText(profile.get('placeholder', '填写容易识别的名称'))
        self.intro.setText(profile.get('intro', '按此类型保存内容。未提供的信息保持待确认；扩展字段与历史记录会保留。'))
        hints = {
            'course': '课程信息可以分次补充；资料、任务和学习情况在课程内分别记录。',
            'project': '先保存已知目标；日期与验收条件可以稍后补充。',
            'activity': '参加、提交与活动结果分别记录；建立活动不表示已报名或已出席。',
            'domain': '分类只改变整理方式，不会自动增加任务或改变完成情况。',
            'goal': '目标可以关联多个项目；建立目标不会自动安排每日任务。',
        }
        self.form_hint.setText(hints.get(kind, '未填写的用时和日期保持待确认；完成、提交和掌握分别记录。'))
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存修改' if self.entity else '建立' + name)

    def _configure_parent(self):
        kind = self.type_box.currentData()
        allowed = [x for x in self.types.get(kind, {}).get('parent_types', []) if x]
        self.parent_picker_types = allowed
        context_type = (self.context_parent or {}).get('type')
        anchored = bool(self.parent_id and kind == 'project' and context_type != 'domain' and not self.entity)
        classification = kind in {'course', 'project', 'activity', 'goal', 'domain'} and not anchored
        if self.entity and kind != 'task':
            self.parent_mode = 'existing'
            self.parent_label.setText('当前归属')
            self.parent_info.setText('此处保留现有归属。需要移动时，请在项目与课程中调整。')
        elif anchored:
            self.parent_mode = 'context'
            self.parent_label.setText('所属' + label_type(context_type or 'project'))
            self.parent_info.setText('作为这里的子项目建立；它仍有自己的目标、任务和完成条件。')
        elif classification:
            self.parent_mode = 'classification'
            self.parent_picker_types = ['domain'] if 'domain' in allowed else []
            self.parent_label.setText('上级分类（可选）' if kind == 'domain' else '分类（可选）')
            self.parent_info.setText('例如学习、健康、职业。不选择分类也可以独立建立。')
        else:
            self.parent_mode = 'assignment'
            self.parent_label.setText('所属位置' if kind == 'task' else '归属')
            self.parent_info.setText('选择所属的课程、项目、分类、活动或另一任务；也可以暂不分类。' if kind == 'task' else '')
        self.classification_enabled.blockSignals(True)
        self.classification_enabled.setChecked(bool(self.parent_id))
        self.classification_enabled.blockSignals(False)
        self.classification_enabled.setVisible(self.parent_mode == 'classification')
        self.parent_picker.setVisible(self.parent_mode != 'classification' or bool(self.parent_id))
        editable = (self.entity is None or kind == 'task') and self.parent_mode != 'context' and bool(self.parent_picker_types)
        self.parent_button.setEnabled(editable)
        self.clear_parent_button.setEnabled(editable)
        self.clear_parent_button.setVisible(self.parent_mode not in {'existing', 'context'})
        self.form.setRowVisible(self.parent_area, bool(allowed) or bool(self.parent_id))
        if not self.parent_id:
            self.parent_path.setText(''); self.parent_button.setToolTip('')
            self.parent_button.setText('选择分类…' if self.parent_mode == 'classification' else '独立任务（可选择归属）' if kind == 'task' else '选择归属…')
        elif self.context_parent:
            self._show_parent_location(self.context_parent)

    def _show_parent_location(self, entity):
        self.parent_button.setText(('更改分类…' if getattr(self, 'parent_mode', '') == 'classification' else '更改位置…')
                                   if self.parent_button.isEnabled() else '当前所属位置')
        path = location_label(entity)
        self.parent_button.setToolTip(path)
        self.parent_path.setText(path)

    def _classification_changed(self, enabled):
        if getattr(self, 'parent_mode', '') != 'classification':
            return
        self.parent_picker.setVisible(enabled)
        if not enabled:
            self.parent_id = None
            self.parent_button.setText('选择分类…')
            self.parent_path.setText(''); self.parent_button.setToolTip('')

    def toggle_more_fields(self, visible):
        for editor in getattr(self, 'extra_fields', []):
            self.field_layout.setRowVisible(editor, visible)
        self.form.setRowVisible(self.status_box, bool(visible and self.entity))
        self.more_fields.setText(('收起学期信息' if visible else '学期与更多信息') if self.type_box.currentData() == 'course' else ('收起更多信息' if visible else '更多信息'))

    def set_event_owner(self, entity):
        self.event_owner_id = entity["id"]
        self.owner_button.setText(entity["title"])

    def choose_event_owner(self):
        picker = EntityPicker(self.bridge, self, allowed_types=["domain", "project", "course", "activity", "phase"])
        if picker.exec() == QDialog.DialogCode.Accepted:
            self.set_event_owner(picker.selected)

    def clear_event_owner(self):
        self.event_owner_id = None
        self.owner_button.setText("未关联")

    def choose_parent(self):
        if (self.entity and self.entity['type'] != 'task') or self.parent_mode == 'context' or not self.parent_picker_types:
            return
        picker = EntityPicker(self.bridge, self, allowed_types=self.parent_picker_types, exclude=[self.entity['id']] if self.entity else None)
        if self.parent_mode == 'classification':
            picker.setWindowTitle('选择分类')
            picker.heading.setText('选择分类')
        if picker.exec() == QDialog.DialogCode.Accepted:
            if picker.selected.get('type') not in self.parent_picker_types:
                self.error('这项内容不能作为当前类型的归属。')
                return
            self.parent_id = picker.selected['id']
            self._show_parent_location(picker.selected)

    def clear_parent(self):
        if (self.entity and self.entity['type'] != 'task') or getattr(self, 'parent_mode', '') == 'context':
            return
        self.parent_id = None
        self.parent_path.setText(''); self.parent_button.setToolTip('')
        if getattr(self, 'parent_mode', '') == 'classification':
            self.classification_enabled.setChecked(False)
            self.parent_button.setText('选择分类…')
        else:
            self.parent_button.setText('独立任务（可选择归属）' if self.type_box.currentData() == 'task' else '选择归属…')

    def save(self):
        if self.saving:
            return
        if self._submission is not None:
            self._send_submission()
            return
        if getattr(self, '_content_saved', False) and self._content_state() == self._saved_content_state:
            self._retry_parent_move()
            return
        title = self.title_edit.text().strip()
        if not title:
            self.error('请填写' + FORM_PROFILES.get(self.type_box.currentData(), {}).get('title', '名称') + '。')
            return
        if self.parent_mode == 'classification' and self.classification_enabled.isChecked() and not self.parent_id:
            self.error('请选择一个分类，或取消分类选项以独立建立。')
            return
        try:
            data = {}
            for name, editor in self.fields.items():
                if editor.definition.get("read_only"):
                    continue
                value = editor.value()
                if value is not None:
                    prior = (self.entity or self.initial_payload).get('data', {})
                    if value == '' and prior.get(name) is None and not editor.definition.get('required'):
                        continue
                    data[name] = value
                elif self.entity and name in self.entity.get("data", {}):
                    data[name] = None
            if self.type_box.currentData() == "event":
                data["owner_id"] = self.event_owner_id
        except (ValueError, TypeError) as exc:
            self.error(str(exc))
            return
        self.saving = True
        self.busy()
        if self.entity:
            payload = {"id": self.entity["id"], "version": self.entity["version"], "patch": {"title": title, "status": self.status_box.currentData(), "data": data}}
            command = "update"
        else:
            payload = {"type": self.type_box.currentData(), "title": title, "status": self.status_box.currentData(), "parent_id": self.parent_id, "data": data}
            command = "create"
        if self.type_box.currentData() in ('course','timetable') and self.period_box.currentData():
            selected=self.period_box.currentData()
            payload['term_id']=None if selected=='unassigned' else selected
        if self.workflow:
            payload = {"module_id": self.workflow["module_id"], "workflow_id": self.workflow["id"], "input": payload}
            command = "run_workflow"
        self._submitted_form_state = copy.deepcopy(self._form_state())
        self._desired_parent = self.parent_id
        self._move_pending = bool(self.entity and self.entity['type'] == 'task' and self.parent_id != self.entity.get('parent_id'))
        self._submission = (command, payload)
        self._submission_options = {'request_id': str(uuid.uuid4()), 'epoch': self.epoch, 'expected_revision': self.edit_revision}
        self._send_submission()

    def _send_submission(self):
        self.saving = True
        self.busy()
        command, payload = self._submission
        def saved(receipt):
            self.saving = self._uncertain = False
            self._submission = None
            self._submission_options = None
            entity = receipt.get('result', receipt).get('entity')
            if self._move_pending and entity:
                self.entity = entity
                self._move_pending = False
                self._content_saved = True
                state = list(self._submitted_form_state)
                self._saved_content_state = tuple(state[:3] + state[4:])
                state[3] = entity.get('parent_id')
                self._initial_form = tuple(state)
                self._submission = ('move', {'id': entity['id'], 'version': entity['version'], 'parent_id': self._desired_parent})
                self._submission_options = {'request_id': str(uuid.uuid4()), 'epoch': receipt.get('epoch', self.epoch), 'expected_revision': receipt.get('revision', self.bridge.revision)}
                self.error_label.setText('内容已保存，正在更新所属位置…')
                self._send_submission()
                return
            if entity: self.entity = entity
            self._initial_form = self._form_state()
            if self.on_saved: self.on_saved(receipt)
            self.accept()
        self.bridge.command(command, copy.deepcopy(payload), saved, self.error, **self._submission_options)

    def _content_state(self):
        state = self._form_state()
        return state[:3] + state[4:]

    def _retry_parent_move(self):
        # Content already committed. Read a fresh version and retry only location.
        self.saving = True; self.busy()
        desired = self.parent_id
        def loaded(result):
            if result.get('epoch', self.epoch) != self.epoch:
                failed({'message':'数据空间已变化，请保留输入并重新打开任务核对。'});return
            entity = result['entity']
            self.entity = entity
            if entity.get('parent_id') == desired:
                self.saving = False
                self._initial_form = self._form_state()
                if self.on_saved:self.on_saved({'result':{'entity':entity},'epoch':result.get('epoch'),'revision':result.get('revision')})
                self.accept();return
            self._desired_parent = desired
            self._move_pending = False
            self._submission = ('move', {'id':entity['id'], 'version':entity['version'], 'parent_id':desired})
            self._submission_options = {'request_id':str(uuid.uuid4()), 'epoch':result.get('epoch',self.epoch), 'expected_revision':result.get('revision',self.bridge.revision)}
            self._send_submission()
        def failed(error):
            self.saving = False
            # This failed read has no unknown write to resolve.
            self.body.setEnabled(True)
            self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(True)
            self.error_label.setText('任务内容已保存，所属位置尚未更新。重新读取失败，输入仍保留。\n'+error.get('message',str(error)))
            self.error_label.show()
        self.bridge.query('get',loaded,failed,id=self.entity['id'],display=True)

    def error(self, error):
        self.saving = False
        code = error.get('code') if isinstance(error, dict) else None
        transport_unknown = code in {'connection_lost', 'connection_error', 'timeout', 'request_timeout', 'protocol_error', 'response_limit', 'internal_error'}
        definite_rejection = code in {'revision_conflict', 'entity_conflict', 'validation'}
        self._uncertain = transport_unknown or (self._uncertain and not definite_rejection)
        if not self._uncertain: self._submission = self._submission_options = None
        super().error(error)
        if self._uncertain:
            self.body.setEnabled(False)
            self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('核对上次保存结果')
        if getattr(self, '_content_saved', False):
            self.error_label.setText('任务内容已保存，所属位置尚未确认更改。\n' + self.error_label.text())

    def _form_state(self):
        values = {}
        for name, field in self.fields.items():
            widget = field.editor
            if isinstance(widget, QTextEdit): value = widget.toPlainText()
            elif isinstance(widget, QComboBox): value = widget.currentData()
            elif isinstance(widget, QCheckBox): value = widget.isChecked()
            elif isinstance(widget, QDateEdit): value = widget.date().toString('yyyy-MM-dd')
            elif isinstance(widget, (QSpinBox, QDoubleSpinBox)): value = widget.lineEdit().text()
            else: value = widget.text()
            values[name] = (field.enabled.isChecked(), value)
        return (self.type_box.currentData(), self.title_edit.text(), self.status_box.currentData(),
                self.parent_id, self.event_owner_id, self.period_box.currentData(), values)

    def _allow_close(self):
        if self.saving or self._uncertain:
            self.error_label.setText('请先等待保存结束或核对上一次保存结果，再关闭。')
            self.error_label.show()
            return False
        if self._discard_close or self._form_state() == self._initial_form: return True
        message = ('任务内容已经保存。所属位置仍有未保存的修改；保存后关闭，还是只放弃位置修改？'
                   if getattr(self, '_content_saved', False) and self._content_state() == self._saved_content_state
                   else '保存后关闭，还是放弃本次未保存的修改？')
        answer = QMessageBox.warning(self, '有未保存的修改', message,
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Save:
            self.save(); return False
        return answer == QMessageBox.StandardButton.Discard

    def reject(self):
        if self._allow_close():
            super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


class FeedbackDialog(FormDialog):
    def __init__(self, bridge, target, parent=None, on_saved=None, workflow=None):
        super().__init__("记录执行反馈", parent)
        self.bridge, self.target, self.on_saved = bridge, target, on_saved
        self.edit_revision = getattr(bridge, 'revision', None)
        self.workflow = workflow
        self.epoch = bridge.epoch
        self.body_layout.addWidget(QLabel(target["title"]))
        form = QFormLayout()
        self.body_layout.addLayout(form)
        self.date = QDateEdit(QDate.currentDate())
        install_calendar(self.date)
        self.date.setDisplayFormat("yyyy-MM-dd")
        form.addRow("反馈归属日期", self.date)
        self.editors = {}
        choices = {
            "completion": [("未完成", "incomplete"), ("未开始", "not_started"), ("部分完成", "partial"), ("已完成", "done"), ("受阻", "blocked")],
            "attendance": [("已到场", "attended"), ("未到场", "absent"), ("活动取消", "cancelled"), ("异步替代", "asynchronous"), ("在线替代", "online_replacement")],
            "viewing": [("未观看", "not_viewed"), ("部分观看", "partial"), ("已看完", "viewed")],
            "submission": [("未提交", "not_submitted"), ("已提交", "submitted"), ("已验收", "accepted"), ("被退回", "rejected")],
            "mastery": [("尚未测验", "not_tested"), ("需要复习", "needs_review"), ("已验证掌握", "verified")],
        }
        for key, options in choices.items():
            box = QComboBox()
            box.addItem("本次不更新", None)
            for label, value in options:
                box.addItem(label, value)
            self.editors[key] = box
            form.addRow(FIELD_LABELS[key], box)
        self.minutes = FieldEditor("actual_minutes", {"type": "integer", "minimum": 0, "maximum": 1440})
        form.addRow("实际用时（分钟）", self.minutes)
        self.source = QTextEdit()
        self.source.setPlaceholderText("写下本次实际发生的情况，作为这次更新的依据…")
        self.source.setMinimumHeight(120)
        form.addRow("原始反馈 *", self.source)
        note = QLabel("完成、到场、观看、提交和掌握分别记录。反馈不会自动把整日计划重新安排。")
        note.setWordWrap(True)
        note.setObjectName("Hint")
        self.body_layout.addWidget(note)
        self.buttons.accepted.connect(self.save)

    def save(self):
        dimensions = {key: box.currentData() for key, box in self.editors.items() if box.currentData() is not None}
        minutes = self.minutes.value()
        if minutes is not None:
            dimensions["actual_minutes"] = minutes
        source = self.source.toPlainText().strip()
        if not source or not dimensions:
            self.error("请填写原始反馈，并至少明确更新一项情况。")
            return
        self.busy()
        def saved(result):
            if self.on_saved:
                self.on_saved(result)
            self.accept()
        payload = {"target_id": self.target["id"], "business_date": self.date.date().toString("yyyy-MM-dd"), "dimensions": dimensions, "source_text": source}
        command = "record_feedback"
        if self.workflow:
            command = "run_workflow"
            payload = {"module_id": self.workflow["module_id"], "workflow_id": self.workflow["id"], "input": payload}
        self.bridge.command(command, payload, saved, self.error, epoch=self.epoch, expected_revision=self.edit_revision)
