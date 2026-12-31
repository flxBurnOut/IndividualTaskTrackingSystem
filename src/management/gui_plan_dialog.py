"""Daily plan editor and saved draft reconciliation."""
from __future__ import annotations

import copy
import uuid
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QShortcut, QKeySequence
from .gui_layout import ActionRow
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
    QAbstractItemView, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTextEdit, QTreeWidget,
    QTreeWidgetItem, QWidget
)
from .gui_calendar import install_calendar
from .gui_write_state import write_result_unknown
from .gui_forms import EntityForm, EntityPicker, FormDialog


class PlanDialog(FormDialog):
    """A dated plan editor with visible candidates and preserved existing blocks."""
    def __init__(self, bridge, parent=None, on_saved=None, date=None, task_ids=None):
        super().__init__("安排一天", parent, 1040)
        self.bridge, self.on_saved = bridge, on_saved
        self.epoch = bridge.epoch
        self.context_generation = self.candidate_generation = 0
        self.context_day = None
        self.plan = None
        self.plan_loading = True
        self.context_ready = False
        self.closed = self.dirty = self.loading_fields = False
        self.saving = False
        self._plan_submission = None
        self._plan_uncertain = False
        self.checked_candidates = {}
        self._initial_task_ids = list(dict.fromkeys(task_ids or []))
        self._prefill_pending = bool(self._initial_task_ids)
        self._prefill_reading = False
        self._prefill_generation = 0
        self._prefill_results, self._prefill_failures = {}, {}
        from .gui_schedule import business_clock
        date = date or business_clock(getattr(parent,'_business_timezone',None))[0]
        self._initial_task_date = date.toString('yyyy-MM-dd')
        self._prefill_timer = QTimer(self)
        self._prefill_timer.setInterval(80)
        self._prefill_timer.timeout.connect(self._prefill_tasks)
        if self._initial_task_ids: self._prefill_timer.start()
        self.candidate_history = []
        self.candidate_next = None
        self.candidate_loading = False
        self.dialogs = []
        self.draft_token = None
        self.draft_ready = False
        self.draft_blocked = False
        from .gui_plan_drafts import PlanDrafts
        if not hasattr(bridge, '_plan_drafts'):
            bridge._plan_drafts = PlanDrafts(getattr(bridge, 'data_dir', getattr(getattr(bridge, 'core', None), 'root', None)))
        self.drafts = bridge._plan_drafts
        self.draft_timer = QTimer(self)
        self.draft_timer.setSingleShot(True)
        self.draft_timer.setInterval(400)
        self.draft_timer.timeout.connect(self.persist_draft)
        self.finished.connect(lambda *_: setattr(self, "closed", True))
        self.resize(1040, 850)
        top = ActionRow()
        self.date = QDateEdit(date)
        install_calendar(self.date)
        self.date.setDisplayFormat("yyyy-MM-dd dddd")
        self.mode = QComboBox()
        for label, key in [("常规安排", "standard"), ("低精力", "low_state"), ("只排先后，不定时", "no_precise_time"), ("休息", "rest")]:
            self.mode.addItem(label, key)
        for caption,field in (("安排哪一天",self.date),("方式",self.mode)):
            group=QWidget();group_layout=QHBoxLayout(group);group_layout.setContentsMargins(0,0,0,0)
            group_layout.addWidget(QLabel(caption));group_layout.addWidget(field);top.addWidget(group)
        self.body_layout.addWidget(top)
        self.agenda_note = QLabel()
        self.agenda_note.setTextFormat(Qt.TextFormat.PlainText)
        self.agenda_note.setWordWrap(True)
        self.agenda_note.hide()
        self.body_layout.addWidget(self.agenda_note)
        self._review = None
        self._clock = QTimer(self)
        self._clock.timeout.connect(self.render_agenda)
        self._clock.start(30000)
        self.context = QLabel("正在读取当天的固定安排…")
        self.context.setTextFormat(Qt.TextFormat.PlainText)
        self.context.setObjectName("ContextCard");self.context.setWordWrap(True)
        self.body_layout.addWidget(self.context)
        self.prefill_note = QLabel('正在读取本批任务；全部读回并核对后才能保存计划。')
        self.prefill_note.setWordWrap(True); self.prefill_note.setObjectName('Hint')
        self.prefill_note.setVisible(self._prefill_pending)
        self.body_layout.addWidget(self.prefill_note)
        prefill_actions = ActionRow()
        self.cancel_prefill_button = QPushButton('取消带入这批任务')
        self.cancel_prefill_button.clicked.connect(lambda:self._cancel_prefill('已取消本次带入；任务仍保存在任务库，现有计划和草稿保持原样。'))
        self.cancel_prefill_button.setVisible(self._prefill_pending);prefill_actions.addWidget(self.cancel_prefill_button)
        self.body_layout.addWidget(prefill_actions)
        self.unknown_toggle = QPushButton("查看时间待确认的安排")
        self.unknown_toggle.setCheckable(True);self.unknown_toggle.hide()
        self.unknowns = QLabel();self.unknowns.setTextFormat(Qt.TextFormat.PlainText);self.unknowns.setWordWrap(True);self.unknowns.hide()
        self.unknown_toggle.toggled.connect(self.unknowns.setVisible)
        self.body_layout.addWidget(self.unknown_toggle);self.body_layout.addWidget(self.unknowns)
        candidate_hint=QLabel("从任务池勾选，可跨页选择；未定日期的任务也可以安排。")
        candidate_hint.setWordWrap(True);self.body_layout.addWidget(candidate_hint)
        filters = QHBoxLayout()
        self.candidate_search = QLineEdit();self.candidate_search.setPlaceholderText('搜索任务标题')
        self.candidate_group = QComboBox()
        for label, key in [('全部待办','open'),('未定日期','undated'),('到期与逾期','due'),('未来截止','future'),('未归属','unowned')]:
            self.candidate_group.addItem(label,key)
        filters.addWidget(self.candidate_search,1);filters.addWidget(self.candidate_group)
        self.new_task_button = QPushButton('新建任务');self.new_task_button.clicked.connect(self.new_task);filters.addWidget(self.new_task_button)
        self.body_layout.addLayout(filters)
        self.search_timer = QTimer(self);self.search_timer.setSingleShot(True);self.search_timer.setInterval(200)
        self.search_timer.timeout.connect(lambda:self.load_candidates(0))
        self.candidate_search.textChanged.connect(lambda:self.search_timer.start())
        self.candidate_group.currentIndexChanged.connect(lambda:self.load_candidates(0))
        self.candidates = QTreeWidget();self.candidates.setHeaderLabels(["课程 / 项目与任务", "日期与安排状态", "完成标准与前置任务"])
        self.candidates.setColumnWidth(0, 350);self.candidates.setColumnWidth(1,180);self.candidates.setMinimumHeight(150);self.candidates.setMaximumHeight(230)
        self.candidates.itemDoubleClicked.connect(self.add_candidate)
        self.candidates.itemChanged.connect(self.candidate_checked)
        self.body_layout.addWidget(self.candidates)
        row = ActionRow()
        self.add_candidate_button = QPushButton("加入勾选任务");self.add_candidate_button.setObjectName("Primary");self.add_candidate_button.clicked.connect(self.add_checked)
        row.addWidget(self.add_candidate_button)
        self.candidate_previous = QPushButton("上一页");self.candidate_previous.clicked.connect(self.previous_candidates);row.addWidget(self.candidate_previous)
        self.candidate_more = QPushButton("下一页");self.candidate_more.clicked.connect(self.next_candidates);row.addWidget(self.candidate_more)
        self.candidate_count = QLabel("正在读取…");self.candidate_count.setWordWrap(True);row.addWidget(self.candidate_count)
        self.body_layout.addWidget(row)
        self.plan_note = QLabel("下面是这一天的计划，可调整顺序和时间。")
        self.plan_note.setWordWrap(True);self.body_layout.addWidget(self.plan_note)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["任务与归属", "开始", "结束", "分钟", "任务完成标准（只读）"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        for column,width in [(0,290),(1,85),(2,85),(3,75)]:self.table.setColumnWidth(column,width)
        self.table.setMinimumHeight(180);self.body_layout.addWidget(self.table)
        actions = ActionRow()
        add = QPushButton("搜索其他任务…");add.clicked.connect(self.add_block);actions.addWidget(add)
        edit = QPushButton('编辑源任务');edit.clicked.connect(self.edit_task);actions.addWidget(edit)
        remove = QPushButton("移除选中安排");remove.clicked.connect(self.remove_block);actions.addWidget(remove)
        self.edit_actions=[add,edit,remove]
        for title,step in [("上移",-1),("下移",1)]:
            button=QPushButton(title);button.clicked.connect(lambda _,step=step:self.move_block(step));actions.addWidget(button)
            self.edit_actions.append(button)
        self.body_layout.addWidget(actions)
        for keys, step in [('Alt+Up',-1),('Alt+Down',1)]:
            shortcut = QShortcut(QKeySequence(keys), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda step=step:self.move_block(step))
        self.source = QTextEdit();self.source.setPlaceholderText("安排依据或说明（可留空）");self.source.setMaximumHeight(65);self.source.textChanged.connect(self.mark_dirty);self.body_layout.addWidget(self.source)
        hint = QLabel("时间和分钟数可留空，只排先后。选中一行后按 Alt+↑ / Alt+↓ 调序。完成标准请在源任务中编辑；已保存的原计划标准与反馈保留。前置任务须已完成或排在同日之前。")
        hint.setWordWrap(True);hint.setObjectName("Hint");self.body_layout.addWidget(hint)
        draft_row = QHBoxLayout()
        self.draft_note = QLabel('草稿仅保留编辑内容；点击“保存计划”后才成为正式计划。');self.draft_note.setWordWrap(True)
        draft_row.addWidget(self.draft_note,1)
        self.discard_draft_button = QPushButton('放弃草稿，重读计划');self.discard_draft_button.clicked.connect(self.discard_draft);draft_row.addWidget(self.discard_draft_button)
        self.body_layout.addLayout(draft_row)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存计划')
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('保留草稿并关闭')
        self.date.dateChanged.connect(self.load_context)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.buttons.accepted.connect(self.save)
        self.load_context()
        from .gui_tutorials import install_dialog_tutorial
        install_dialog_tutorial(self, 'plan')

    def mark_dirty(self,*_):
        if not self.loading_fields and not self.closed:
            self.dirty=True
            self.draft_note.setText('编辑尚未保存为正式计划。正在保留草稿…')
            if self.draft_ready:self.draft_timer.start()

    def mode_changed(self,*_):
        self.mark_dirty();self.load_context()

    def update_save_state(self):
        save = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText('正在保存…' if self.saving else '核对上次保存结果' if self._plan_uncertain else '保存计划')
        save.setEnabled(not self.saving and not self._prefill_pending and (self._plan_uncertain or (self.context_ready and not self.plan_loading and not self.draft_blocked)))
        self.body.setEnabled(not self.saving and not self._plan_uncertain)
        for widget in (self.mode,self.table,self.source,self.new_task_button,self.candidates,*self.edit_actions):widget.setEnabled(self.can_edit())
        self.add_candidate_button.setEnabled(self.can_edit() and bool(self.checked_candidates))

    def can_edit(self):
        return self.draft_ready and not self.plan_loading and not self.saving and not self._plan_uncertain

    def _cancel_prefill(self, message):
        if not self._prefill_pending:return
        self._prefill_pending = self._prefill_reading = False
        self._prefill_generation += 1
        self._initial_task_ids = []
        self._prefill_timer.stop();self.cancel_prefill_button.hide()
        self.prefill_note.setText(message);self.update_save_state()

    def _prefill_tasks(self):
        if self.closed or not self._prefill_pending:
            self._prefill_timer.stop();return
        if self.context_day != self._initial_task_date:
            self._cancel_prefill('日期已切换，本批任务尚未加入任何一天。请在选定日期从任务库重新选择。');return
        if not self.can_edit() or not self.context_ready:return
        if self.draft_blocked:
            self._cancel_prefill('现有草稿需先核对，本批任务尚未加入。任务仍在任务库中。');return
        identifiers = self._initial_task_ids
        if self._prefill_reading:
            if len(self._prefill_results) + len(self._prefill_failures) != len(identifiers):return
            before = self.table.rowCount()
            for identifier in identifiers:
                if identifier in self._prefill_results:self.insert_block(self._prefill_results[identifier])
            added = self.table.rowCount()-before
            failures = len(self._prefill_failures)
            self._prefill_pending = self._prefill_reading = False
            self._initial_task_ids=[];self._prefill_timer.stop();self.cancel_prefill_button.hide()
            note=f'已将本批 {added} 项任务放入草稿；核对日期并点击“保存计划”后才加入当天安排。'
            if self.mode.currentData()=='rest':note+=' 当前仍为休息日；若要安排工作，请先明确选择其他安排方式。'
            self.prefill_note.setText(note);self.draft_note.setText(note)
            if failures:self.error(f'本批有 {failures} 项未能读取，尚未加入草稿。其余任务仍保留，请从任务库核对缺少的项目。')
            self.update_save_state();return
        self._prefill_reading=True;self._prefill_generation+=1
        day,epoch,generation=self.context_day,self.epoch,self._prefill_generation
        self._prefill_results,self._prefill_failures={},{}
        def received(identifier, result=None, error=None):
            if self.closed or not self._prefill_pending or generation!=self._prefill_generation or self.context_day!=day:return
            entity=(result or {}).get('entity')
            if result and result.get('epoch',epoch)!=epoch:error={'message':'数据空间已变化，未带入该任务。'}
            if error or not entity or entity.get('type')!='task' or entity.get('archived'):
                self._prefill_failures[identifier]=error or {'message':'任务已删除或不可安排。'}
            else:self._prefill_results[identifier]=entity
            # A same-day mode/context refresh can finish later. The timer keeps
            # collected results until that context is ready, without losing IDs.
            self._prefill_tasks()
        for identifier in identifiers:
            self.bridge.query('get',lambda result,identifier=identifier:received(identifier,result),
                              lambda error,identifier=identifier:received(identifier,error=error),id=identifier,display=True)

    def load_context(self,*_):
        if self.saving or self._plan_uncertain:
            self.date.blockSignals(True); self.date.setDate(QDate.fromString(self.context_day, 'yyyy-MM-dd')); self.date.blockSignals(False)
            return
        day=self.date.date().toString("yyyy-MM-dd")
        new_day=day!=self.context_day
        if new_day and self.context_day and self.dirty:
            if not self.persist_draft():
                self.date.blockSignals(True);self.date.setDate(QDate.fromString(self.context_day,"yyyy-MM-dd"));self.date.blockSignals(False);return
        if new_day and self.context_day and self._prefill_pending:
            self._cancel_prefill('日期已切换，本批任务尚未加入任何一天。请在选定日期从任务库重新选择。')
        self.context_generation+=1;generation=self.context_generation
        self.context_ready=False;self.error_label.hide()
        if new_day:
            self._review=None
            self.agenda_note.hide()
            self.context_day=day;self.plan=None;self.plan_loading=True;self.table.setRowCount(0);self.loading_fields=True;self.source.clear();self.loading_fields=False;self.dirty=False
            self.checked_candidates.clear();self.draft_token=None;self.draft_ready=False;self.draft_blocked=False
            self.mode.blockSignals(True);self.mode.setCurrentIndex(0);self.mode.blockSignals(False)
            self.load_candidates(0)
            self.load_existing_plan(generation,day)
        self.update_save_state()
        def loaded(result):
            if self.closed or generation!=self.context_generation:return
            if self.draft_ready and result.get('epoch',self.epoch)!=self.epoch:
                self.draft_blocked=True
                self.error('数据空间已经切换。当前草稿仍保留在原数据空间，请关闭后重新打开安排。')
                self.update_save_state();return
            self.context_revision=result.get("revision");self.epoch=result.get("epoch",self.epoch)
            lines=[]
            for event in sorted(result.get("hard_events",result.get("events",[])),key=lambda e:(e.get("start_minute") is None,e.get("start_minute") or 0,e.get("title",""))):
                data=event.get("data",event)
                a,b=event.get("start_minute"),event.get("end_minute")
                start=f"{a//60:02d}:{a%60:02d}" if a is not None else "时间待确认"
                end=f"{b//60:02d}:{b%60:02d}" if b is not None else "待确认"
                title=event.get("display_title") or event.get("title","固定安排")
                owner=event.get("owner_code") or event.get("owner_label")
                if owner and owner!="未归属" and owner not in title:title=owner+" · "+title
                lines.append(f"• {title}　{start}–{end}")
            text="当天固定安排\n"+("\n".join(lines) if lines else "这一天没有已记录的固定安排。")
            capacity=result.get("capacity_minutes")
            if capacity is not None:text+=f"\n已设置可安排时间：{capacity} 分钟"
            self.context.setText(text)
            unknowns=result.get("unknowns",[])
            self.unknowns.setText("这些安排的时间尚未确认，不代表它们就在这一天：\n"+"\n".join("• "+str(e.get("title") or "未命名安排")+"："+str(e.get("reason") or "时间待确认") for e in unknowns))
            self.unknown_toggle.setText(f"时间待确认的安排（{len(unknowns)}）")
            self.unknown_toggle.setVisible(bool(unknowns));self.unknowns.setVisible(bool(unknowns) and self.unknown_toggle.isChecked())
            self.context_ready=True;self.restore_draft();self.update_save_state()
        def failed(error):
            if not self.closed and generation==self.context_generation:self.error(error)
        self.bridge.query("plan_context",loaded,failed,date=day,mode=self.mode.currentData())

    def next_candidates(self):
        if self.candidate_loading or self.candidate_next is None:return
        self.candidate_history.append(self.candidate_offset)
        self.load_candidates(self.candidate_next)

    def previous_candidates(self):
        if self.candidate_loading or not self.candidate_history:return
        self.load_candidates(self.candidate_history.pop())

    def load_candidates(self,offset=0):
        if offset is None:return
        if offset==0:self.candidate_history.clear()
        self.candidate_loading=True;self.candidate_next=None
        self.candidate_previous.setEnabled(False);self.candidate_more.setEnabled(False)
        self.candidate_generation+=1;generation=self.candidate_generation
        self.candidate_offset=offset;day=self.context_day or self.date.date().toString("yyyy-MM-dd")
        self.candidates.clear();self.add_candidate_button.setEnabled(False)
        def loaded(result):
            if self.closed or generation!=self.candidate_generation or day!=self.context_day:return
            self.candidates.blockSignals(True)
            groups=result.get("groups")
            if groups is None:
                grouped={}
                for e in result.get("items",[]):grouped.setdefault(e.get("owner_id") or "unowned",[]).append(e)
                groups=[{"owner_label":items[0].get('owner_label') or '未归属课程 / 项目',"items":items} for items in grouped.values()]
            for group in groups:
                parent=QTreeWidgetItem([group.get("owner_label") or "未归属课程 / 项目",""]);self.candidates.addTopLevelItem(parent)
                for entity in group["items"]:
                    in_plan=any(self.table.cellWidget(row,0).property('target_id')==entity['id'] for row in range(self.table.rowCount()))
                    date_label=str(entity.get("candidate_date") or entity.get("data",{}).get("scheduled_date") or entity.get("data",{}).get("due_date") or "未定日期")
                    if in_plan:date_label+=' · 已在下方安排'
                    elif entity.get('in_plan'):date_label+=' · 已在当天正式计划'
                    detail=str(entity.get('data',{}).get('completion_gate') or entity.get('data',{}).get('acceptance') or '完成标准未填写')
                    predecessors=self.predecessor_text(entity)
                    if predecessors:detail+=' · '+predecessors
                    item=QTreeWidgetItem([entity.get("title", "任务"),date_label,detail])
                    item.setData(0,Qt.ItemDataRole.UserRole,entity)
                    item.setCheckState(0,Qt.CheckState.Checked if entity['id'] in self.checked_candidates else Qt.CheckState.Unchecked)
                    item.setToolTip(0,detail);item.setToolTip(2,detail)
                    if in_plan:item.setDisabled(True)
                    parent.addChild(item)
                parent.setExpanded(True)
            self.candidate_next=result.get("next_offset")
            self.candidate_loading=False
            self.candidate_previous.setEnabled(bool(self.candidate_history));self.candidate_more.setEnabled(self.candidate_next is not None)
            self.candidate_previous.setVisible(bool(self.candidate_history));self.candidate_more.setVisible(self.candidate_next is not None)
            self.candidate_total=result.get('total',len(result.get('items',[])))
            self.candidates.blockSignals(False);self.update_candidate_count()
        def failed(error):
            if not self.closed and generation==self.candidate_generation:
                self.candidate_loading=False
                self.candidate_previous.setEnabled(bool(self.candidate_history))
                self.candidate_previous.setVisible(bool(self.candidate_history))
                self.error(error)
        self.bridge.query("task_pool",loaded,failed,date=day,group=self.candidate_group.currentData(),search=self.candidate_search.text().strip(),limit=100,offset=offset)

    def render_agenda(self):
        if self.closed or not self._review:return
        from .gui_schedule import schedule, summary_text
        text=summary_text(schedule(self._review,self.date.date()))
        self.agenda_note.setText('已保存的安排\n'+text)
        self.agenda_note.setVisible(bool(text))

    def load_existing_plan(self,generation,day):
        def loaded(review):
            if self.closed or generation!=self.context_generation:return
            self._review=review
            self.render_agenda()
            snapshot=review.get("plan")
            if not snapshot:
                self.plan_loading=False;self.plan_note.setText("尚无计划。勾选上面的任务，加入后保存即可。");self.restore_draft();self.update_save_state();return
            def plan_loaded(value):
                if self.closed or generation!=self.context_generation:return
                plan=value['entity']
                if plan['version']!=snapshot['version']:
                    self.error({'code':'stale_revision','message':'当天计划已经更新，请重新打开手动安排。'});return
                self.plan=plan;self.loading_fields=True
                labels={e['target_id']:e for e in review.get('items',[])}
                for block in plan['data'].get('blocks',[]):
                    entity=labels.get(block.get('target_id'),{})
                    self.insert_block({'id':block['target_id'],'title':entity.get('title') or block.get('title') or '原计划事项','display_title':entity.get('display_title'),'owner_label':entity.get('owner_label'),'data':{}},block)
                index=self.mode.findData(plan['data'].get('mode','standard'))
                self.mode.blockSignals(True);self.mode.setCurrentIndex(max(0,index));self.mode.blockSignals(False)
                self.source.setPlainText(plan['data'].get('source_text') or '')
                self.loading_fields=False;self.dirty=False;self.plan_loading=False
                self.plan_note.setText('已载入这一天的现有计划。保存会生成修订版，原计划与反馈保留。');self.restore_draft();self.update_save_state()
                # The saved mode affects capacity and protected-time projections.
                self.load_context()
            def failed(error):
                if not self.closed and generation==self.context_generation:self.error(error)
            self.bridge.query('get',plan_loaded,failed,id=snapshot['id'])
        def failed(error):
            if not self.closed and generation==self.context_generation:self.error(error)
        self.bridge.query('daily_review',loaded,failed,date=day)

    def candidate_checked(self,item,*_):
        entity=item.data(0,Qt.ItemDataRole.UserRole)
        if not entity:return
        if item.checkState(0)==Qt.CheckState.Checked:self.checked_candidates[entity['id']]=entity
        else:self.checked_candidates.pop(entity['id'],None)
        self.update_candidate_count()

    def update_candidate_count(self):
        self.candidate_count.setText(f"共 {getattr(self,'candidate_total',0)} 项 · 已勾选 {len(self.checked_candidates)} 项")
        self.add_candidate_button.setEnabled(self.can_edit() and bool(self.checked_candidates))

    def add_candidate(self,item,*_):
        if not self.can_edit():return
        entity=item.data(0,Qt.ItemDataRole.UserRole)
        if entity:
            self.insert_block(entity);item.setCheckState(0,Qt.CheckState.Unchecked)
            self.load_candidates(self.candidate_offset)

    def add_checked(self):
        if not self.can_edit():return
        for entity in list(self.checked_candidates.values()):self.insert_block(entity)
        self.checked_candidates.clear();self.load_candidates(self.candidate_offset)

    def new_task(self):
        if not self.can_edit():return
        self.open_task_editor()

    def edit_task(self):
        if not self.can_edit():return
        row=self.table.currentRow()
        if row<0:self.error('请先选中要编辑的任务。');return
        identifier=self.table.cellWidget(row,0).property('target_id')
        self.bridge.query('get',lambda result:self.open_task_editor(result['entity']) if not self.closed else None,self.error,id=identifier)

    def open_task_editor(self,entity=None):
        if not self.can_edit():return
        day=self.context_day
        def ready(capabilities):
            if self.closed:return
            def saved(receipt):
                if self.closed:return
                updated=(receipt.get('result') or {}).get('entity')
                if updated and day==self.context_day:
                    if entity is None:self.insert_block(updated)
                    else:
                        for row in range(self.table.rowCount()):
                            target=self.table.cellWidget(row,0)
                            if target.property('target_id')!=updated['id']:continue
                            target.setProperty('entity',updated)
                            target.setText(updated.get('display_title') or updated['title'])
                            if not target.property('original_block'):
                                self.table.cellWidget(row,4).setText(updated.get('data',{}).get('completion_gate') or updated.get('data',{}).get('acceptance') or '')
                        self.mark_dirty()
                    self.load_candidates(0);self.load_context()
                if self.on_saved:self.on_saved(receipt)
            dialog=EntityForm(self.bridge,capabilities,self,entity=entity,default_type='task',on_saved=saved)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose,True)
            self.dialogs.append(dialog);dialog.finished.connect(lambda *_:self.dialogs.remove(dialog) if dialog in self.dialogs else None)
            dialog.show()
        self.bridge.query('capabilities',ready,self.error)

    def add_block(self):
        if not self.can_edit():return
        picker=EntityPicker(self.bridge,self,allowed_types=['task'])
        if picker.exec()!=QDialog.DialogCode.Accepted:return
        day=self.context_day
        def loaded(value):
            if not self.closed and day==self.context_day:self.insert_block(value['entity'])
        self.bridge.query('get',loaded,self.error,id=picker.selected['id'])

    def insert_block(self,entity,original=None):
        if any(self.table.cellWidget(row,0).property('target_id')==entity['id'] for row in range(self.table.rowCount())):return
        row=self.table.rowCount();self.table.insertRow(row)
        title=entity.get('display_title') or entity['title']
        if entity.get('owner_label') and entity['owner_label'] not in title:title=entity['owner_label']+' · '+title
        predecessors=self.predecessor_text(entity)
        if predecessors:title+='\n'+predecessors
        target=QLabel(title);target.setTextFormat(Qt.TextFormat.PlainText);target.setProperty('target_id',entity['id']);target.setProperty('entity',entity);target.setProperty('original_block',dict(original or {}));target.setWordWrap(True);self.table.setCellWidget(row,0,target)
        for column,key in [(1,'start'),(2,'end')]:
            entry=QLineEdit((original or {}).get(key) or '');entry.setPlaceholderText('可留空');entry.textChanged.connect(self.mark_dirty);self.table.setCellWidget(row,column,entry)
        planned_minutes=(original.get('minutes') or 0) if original is not None else (entity.get('data',{}).get('estimated_minutes') or 0)
        minutes=QSpinBox();minutes.setRange(0,1440);minutes.setSpecialValueText('待确认');minutes.setValue(planned_minutes);minutes.valueChanged.connect(self.mark_dirty);self.table.setCellWidget(row,3,minutes)
        standard=(original.get('completion_gate') or '') if original is not None else (entity.get('data',{}).get('completion_gate') or entity.get('data',{}).get('acceptance') or '')
        gate=QLineEdit(standard);gate.setReadOnly(True);gate.setPlaceholderText('请编辑源任务填写完成标准');self.table.setCellWidget(row,4,gate)
        self.table.setRowHeight(row,60);self.mark_dirty()

    @staticmethod
    def predecessor_text(entity):
        values=[str(dep.get('title') or '未命名任务')+('（已完成）' if dep.get('completed') else '（未完成）') for dep in entity.get('dependencies',[])]
        if entity.get('dependencies_truncated'):values.append('另有前置任务，请查看源任务')
        return '前置：'+'、'.join(values) if values else ''

    def remove_block(self):
        if not self.can_edit():return
        row=self.table.currentRow()
        if row>=0:self.table.removeRow(row);self.mark_dirty();self.load_candidates(self.candidate_offset)

    def move_block(self,step):
        if not self.can_edit():return
        row=self.table.currentRow();other=row+step
        if row<0 or not 0<=other<self.table.rowCount():return
        def snapshot(index):
            target=self.table.cellWidget(index,0)
            return {'text':target.text(),'id':target.property('target_id'),'entity':target.property('entity'),'original':target.property('original_block'),'start':self.table.cellWidget(index,1).text(),'end':self.table.cellWidget(index,2).text(),'minutes':self.table.cellWidget(index,3).value(),'gate':self.table.cellWidget(index,4).text()}
        left,right=snapshot(row),snapshot(other)
        for index,value in [(row,right),(other,left)]:
            target=self.table.cellWidget(index,0);target.setText(value['text']);target.setProperty('target_id',value['id']);target.setProperty('entity',value['entity']);target.setProperty('original_block',value['original'])
            for column,key in [(1,'start'),(2,'end'),(4,'gate')]:self.table.cellWidget(index,column).setText(value[key])
            self.table.cellWidget(index,3).setValue(value['minutes'])
        self.table.setCurrentCell(other,0);self.mark_dirty()

    def block_values(self):
        blocks=[]
        for row in range(self.table.rowCount()):
            target=self.table.cellWidget(row,0);block=dict(target.property('original_block') or {});block['target_id']=target.property('target_id')
            if not target.property('original_block') and (target.property('entity') or {}).get('version') is not None:
                block['target_version']=target.property('entity')['version']
            for column,key in [(1,'start'),(2,'end'),(4,'completion_gate')]:
                value=self.table.cellWidget(row,column).text().strip()
                if value:block[key]=value
                elif key!='completion_gate' or key not in (target.property('original_block') or {}):block.pop(key,None)
            minutes=self.table.cellWidget(row,3).value()
            if minutes:block['minutes']=minutes
            else:block.pop('minutes',None)
            blocks.append(block)
        return blocks

    def draft_payload(self):
        return {'plan':{'id':self.plan['id'],'version':self.plan['version']} if self.plan else None,
                'mode':self.mode.currentData(),'source_text':self.source.toPlainText(),
                'rows':[{'entity':self.table.cellWidget(row,0).property('entity'),
                         'original':self.table.cellWidget(row,0).property('original_block'),
                         'block':block} for row,block in enumerate(self.block_values())]}

    def persist_draft(self):
        self.draft_timer.stop()
        if not self.dirty:return True
        if not self.draft_ready:
            self.error('尚未完成读取，请稍等再切换日期或关闭。');return False
        try:
            self.draft_token=self.drafts.write(self.epoch,self.context_day,self.draft_payload(),self.draft_token)
        except (OSError,ValueError,RuntimeError) as exc:
            self.draft_note.setText('草稿未能保留：'+str(exc));return False
        self.draft_note.setText('草稿已保留；切换日期或关闭后可继续。尚未保存为正式计划。')
        return True

    def restore_draft(self):
        if self.draft_ready or self.plan_loading or not self.context_ready:return
        self.draft_ready=True
        try:
            stored=self.drafts.read(self.epoch,self.context_day)
        except (OSError,ValueError,RuntimeError) as exc:
            self.draft_note.setText('草稿读取失败：'+str(exc));self.draft_blocked=True;return
        self.draft_token=(stored or {}).get('token')
        draft=(stored or {}).get('payload')
        if not draft:
            self.draft_note.setText('编辑会保留为草稿；点击“保存计划”后才成为正式计划。');return
        current={'id':self.plan['id'],'version':self.plan['version']} if self.plan else None
        self.draft_blocked=draft.get('plan')!=current
        if self.draft_blocked:self.plan=draft.get('plan')
        self.loading_fields=True;self.table.setRowCount(0)
        for row in draft.get('rows',[]):
            self.insert_block(row['entity'],row['block'])
            self.table.cellWidget(self.table.rowCount()-1,0).setProperty('original_block',row.get('original') or {})
        self.mode.blockSignals(True);self.mode.setCurrentIndex(max(0,self.mode.findData(draft.get('mode'))));self.mode.blockSignals(False)
        self.source.setPlainText(draft.get('source_text') or '')
        self.loading_fields=False;self.dirty=True
        self.draft_note.setText('草稿对应的正式计划已在另一处更新。草稿仍保留，请核对后放弃草稿并重读当前计划。' if self.draft_blocked else '已恢复这一天尚未保存的草稿。点击“保存计划”后才生效。')
        # Re-read mode-specific constraints after restoring a mode from the draft.
        QTimer.singleShot(0,lambda:self.load_context() if not self.closed else None)

    def discard_draft(self):
        if self.saving or self._plan_uncertain:return
        if QMessageBox.question(self,'放弃当前草稿','放弃此窗口的编辑并重新读取？已保存的计划和反馈不变。',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        try:
            current=self.drafts.read(self.epoch,self.context_day)
            if (current or {}).get('token')==self.draft_token:
                self.drafts.clear(self.epoch,self.context_day,self.draft_token)
        except (OSError,ValueError,RuntimeError) as exc:
            self.error(str(exc));return
        self.draft_timer.stop();self.dirty=False;self.context_day=None;self.load_context()

    def error(self,error):
        if self.closed:return
        if self.saving or self._plan_uncertain:
            self.error_label.setText(error.get('message',str(error)) if isinstance(error,dict) else str(error));self.error_label.show();return
        super().error(error)
        self.update_save_state()

    def reject(self):
        if self._prefill_pending:
            self.prefill_note.setText('本批任务仍在读取，尚未完整写入草稿。请等待读取完成，或先点击“取消带入这批任务”再关闭。');return
        if self.saving or self._plan_uncertain:
            self.error_label.setText('正在保存计划，请等待结果后关闭。' if self.saving else '保存结果尚未确认，请先点击“核对上次保存结果”，避免重复安排。');self.error_label.show();return
        if self.persist_draft():super().reject()

    def closeEvent(self,event):
        if self._prefill_pending:event.ignore();self.reject();return
        if self.saving or self._plan_uncertain:event.ignore();self.reject();return
        if not self.persist_draft():event.ignore();return
        super().closeEvent(event)

    def save(self):
        if self.saving or self._prefill_pending:return
        if self._plan_submission is None:
            if self.plan_loading or not self.context_ready or self.draft_blocked:return
            if not self.persist_draft():return
            payload={'date':self.context_day,'mode':self.mode.currentData(),'blocks':self.block_values(),'source_text':self.source.toPlainText().strip()}
            if self.plan:payload.update(plan_id=self.plan['id'],plan_version=self.plan['version'])
            self._plan_submission = {
                'command': 'revise_plan' if self.plan else 'create_plan', 'payload': copy.deepcopy(payload),
                'options': {'epoch': self.epoch, 'expected_revision': getattr(self, 'context_revision', None), 'request_id': str(uuid.uuid4())},
                'draft_token': self.draft_token,
            }
        request = self._plan_submission
        self.saving=True
        self.busy()
        self.update_save_state()
        def saved(result):
            self.saving=False
            self._plan_submission = None; self._plan_uncertain = False
            if self.closed:return
            self.dirty=False
            self.draft_timer.stop()
            try:self.drafts.clear(request['options']['epoch'],request['payload']['date'],request['draft_token'])
            except (OSError,ValueError,RuntimeError):pass  # Preserve any newer window's draft.
            if self.on_saved:self.on_saved(result)
            self.accept()
        def failed(error):
            self.saving=False
            code = error.get('code')
            self._plan_uncertain = write_result_unknown(error, self._plan_uncertain)
            if not self._plan_uncertain: self._plan_submission = None
            self.error(error)
            if self._plan_uncertain:
                self.error_label.setText(error.get('message', str(error)) + '\n结果尚未确认，草稿和原请求已保留。请核对本次保存，勿重新创建计划。')
            self.update_save_state()
        self.bridge.command(request['command'],copy.deepcopy(request['payload']),saved,failed,**request['options'])
