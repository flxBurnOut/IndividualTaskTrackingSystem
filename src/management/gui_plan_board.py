"""Date-based planner. The service owns the preview, both revisions and undo."""
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame, QDialog,
    QDateEdit, QSpinBox, QScrollArea, QListWidget, QListWidgetItem, QAbstractItemView)

from .gui_calendar import install_calendar
from .gui_layout import ActionRow, ReadingLabel
from .gui_schedule import business_clock
from .gui_workspace_widgets import make_button
from .gui_write_state import ReceiptWrite
from .review_display import RESULT_LABELS


def day_text(date):
    return date.toString('yyyy-MM-dd')


def load_text(value):
    unknown=value['missing']
    parts=[f"{value['count']} 项"]
    if value['minutes'] or not unknown:parts.append(f"{value['minutes']} 分钟")
    if unknown:parts.append(f"{unknown} 项未估时")
    if value['capacity'] is None:parts.append('容量未设')
    elif unknown:parts.append(f"容量 {value['capacity']} 分钟，余量待确认")
    else:parts.append(f"可用 {value['remaining']} 分钟")
    return ' · '.join(parts)


def date_field(day):
    field=QDateEdit(day)
    field.setDisplayFormat('yyyy-MM-dd')
    field.setCalendarPopup(True)
    install_calendar(field)
    return field


class AdjustDialog(QDialog):
    def __init__(self,board,item):
        super().__init__(board)
        self.setWindowTitle('调整计划')
        self.resize(580,410)
        self.board=board
        self.item=item
        self.day=board.day.date()
        self.source=board.value
        self.generation=0
        self.closed=False
        self.preview=None
        self.write=ReceiptWrite(board.bridge)
        self.finished.connect(self.finish)
        root=QVBoxLayout(self)
        root.addWidget(ReadingLabel(item.get('display_title') or item['title'],'SectionHeading'))
        self.fields=QWidget()
        fields=QVBoxLayout(self.fields)
        fields.setContentsMargins(0,0,0,0)
        root.addWidget(self.fields)
        self.dest=date_field(self.day)
        self.dest.setAccessibleName('移到日期')
        dates=ActionRow()
        dates.addWidget(ReadingLabel('调整到','Body'))
        dates.addWidget(self.dest)
        for label,delta in [('前一天',-1),('后一天',1)]:
            dates.addWidget(make_button(label,lambda _,d=delta:self.dest.setDate(self.dest.date().addDays(d))))
        fields.addWidget(dates)
        order=ActionRow()
        self.position=QSpinBox()
        self.position.setRange(1,self.source['load']['count'])
        self.position.setValue(item['position']+1)
        self.position.setAccessibleName('当天顺序')
        self.minutes=QSpinBox()
        self.minutes.setRange(0,1440)
        self.minutes.setSingleStep(5)
        self.minutes.setSpecialValueText('保留原值')
        self.minutes.setValue(item.get('planned_minutes') or 0)
        self.minutes.setSuffix(' 分钟')
        self.minutes.setAccessibleName('计划估时')
        self.earlier=make_button('上移',self.position.stepDown)
        self.later=make_button('下移',self.position.stepUp)
        for w in (ReadingLabel('顺序','Body'),self.position,self.earlier,self.later):
            order.addWidget(w)
        fields.addWidget(order)
        estimate=ActionRow()
        for w in (ReadingLabel('预计','Body'),self.minutes,make_button('减 5 分钟',self.minutes.stepDown),
                  make_button('加 5 分钟',self.minutes.stepUp)):
            estimate.addWidget(w)
        fields.addWidget(estimate)
        self.hint=ReadingLabel('','Quiet')
        fields.addWidget(self.hint)
        self.preview_text=ReadingLabel('','Body')
        root.addWidget(self.preview_text)
        root.addStretch()
        buttons=ActionRow()
        self.inspect=make_button('预览变化',self.check)
        self.confirm=make_button('确认调整',self.apply,True)
        self.cancel=make_button('取消',self.reject)
        for w in (self.inspect,self.confirm,self.cancel):
            w.setAutoDefault(False)
            buttons.addWidget(w)
        root.addWidget(buttons)
        self.dest.dateChanged.connect(self.invalidate)
        self.minutes.valueChanged.connect(self.invalidate)
        self.position.valueChanged.connect(self.invalidate)
        self.invalidate()

    def finish(self,*_):
        self.closed=True
        self.generation+=1

    def invalidate(self,*_):
        self.generation+=1
        self.preview=None
        self.confirm.setEnabled(False)
        same=self.day==self.dest.date()
        self.position.setEnabled(same)
        self.earlier.setEnabled(same and self.position.value()>1)
        self.later.setEnabled(same and self.position.value()<self.position.maximum())
        self.hint.setText(('保留原任务和截止日期。' if same else '移到目标日末尾，保留原任务和截止日期。')
                          +(' 定时任务保留开始时间。' if self.item.get('start') else ''))
        self.preview_text.clear()
        self.inspect.setEnabled(True)

    def check(self):
        if self.write.request:return
        self.invalidate()
        generation=self.generation
        plan=self.source['plan']
        args={'date':day_text(self.day),'to_date':day_text(self.dest.date()),
              'plan':{k:plan[k] for k in ('id','version')},'id':self.item['target_id'],
              'version':self.item['target_version'],'minutes':self.minutes.value() or None}
        if self.day==self.dest.date():args['position']=self.position.value()-1
        self.inspect.setEnabled(False)
        def loaded(result):
            if self.closed or self.generation!=generation:return
            if result['epoch']!=self.source['epoch']:
                failed({'message':'数据空间已切换，请重新打开计划。'})
                return
            lines=[f"顺序  第 {result['from_position']+1} 项 → 第 {result['to_position']+1} 项"]
            for change in result['days']:
                lines.append(change['date']+'\n原来  '+load_text(change['before'])+'\n调整后  '+load_text(change['after']))
            if result.get('due_date'):
                lines.append('截止日期仍为 '+result['due_date']+('，调整后晚于截止日' if args['to_date']>result['due_date'] else ''))
            self.preview_text.setText('\n'.join(lines))
            self.preview=({**args,'token':result['token']},result)
            self.confirm.setEnabled(True)
        def failed(error):
            if not self.closed and generation==self.generation:
                self.inspect.setEnabled(True)
                self.preview_text.setText(error['message'])
        self.board.bridge.query('preview_plan_adjustment',loaded,failed,**args)

    def apply(self):
        if self.closed or self.write.busy or not self.preview:return
        if not self.write.request:self.write.begin('adjust_plan',*self.preview)
        self.fields.setEnabled(False)
        self.confirm.setEnabled(False)
        self.cancel.setEnabled(False)
        def saved(receipt):
            self.board.saved(receipt,'调整已保存')
            self.accept()
        def failed(error):
            retry=bool(self.write.request)
            self.preview_text.setText(('结果待核对。' if retry else '未保存。')+error['message'])
            self.fields.setEnabled(not retry)
            self.cancel.setEnabled(not retry)
            self.inspect.setEnabled(not retry)
            self.confirm.setText('核对上次调整' if retry else '确认调整')
            self.confirm.setEnabled(retry)
            if not retry:self.preview=None
        self.write.send(saved,failed)

    def reject(self):
        if not self.write.request:super().reject()


class PlanBoard(QWidget):
    def __init__(self,bridge,parent):
        super().__init__(parent)
        self.bridge=bridge
        self.host=parent
        self.generation=0
        self.offset=0
        self.restore_scroll=None
        self.value=None
        self.last_move=None
        self.write=ReceiptWrite(bridge)
        self.dialog=None
        root=QVBoxLayout(self)
        root.setContentsMargins(0,0,0,0)
        dates=ActionRow()
        self.day=date_field(parent._calendar_day)
        self.day.setAccessibleName('计划日期')
        self.editor = make_button('创建计划', lambda: self.host.manual_plan(day_text(self.day.date())), True)
        self.follow = make_button('查看与跟进', lambda: self.host.open_today(day_text(self.day.date())))
        self.review = make_button('每日复盘', lambda: self.host.open_review(day_text(self.day.date())))
        self.undo_button=make_button('撤销上次调整',self.undo)
        self.undo_button.hide()
        for widget in (make_button('‹',lambda:self.day.setDate(self.day.date().addDays(-1))),
                       self.day,make_button('›',lambda:self.day.setDate(self.day.date().addDays(1))),
                       make_button('今天',lambda:self.day.setDate(business_clock(self.host._business_timezone)[0])),
                       self.editor, self.follow, self.review, self.undo_button):
            dates.addWidget(widget)
        root.addWidget(dates)
        self.summary=ReadingLabel('','SectionHeading')
        root.addWidget(self.summary)
        from .gui_progress import AnimatedProgressBar
        self.capacity_bar=AnimatedProgressBar(reveal_scope=self,reveal_key='capacity')
        self.capacity_bar.setFixedHeight(8)
        self.capacity_bar.setTextVisible(False)
        self.capacity_bar.setAccessibleName('已安排用时占当天容量')
        self.capacity_bar.hide()
        root.addWidget(self.capacity_bar)
        self.fixed=ReadingLabel('','Body')
        fixed_scroll=QScrollArea()
        fixed_scroll.setFrameShape(QFrame.Shape.NoFrame)
        fixed_scroll.setWidgetResizable(True)
        fixed_scroll.setWidget(self.fixed)
        fixed_scroll.setMaximumHeight(110)
        self.fixed_scroll=fixed_scroll
        root.addWidget(fixed_scroll)
        content=QHBoxLayout()
        root.addLayout(content,1)
        self.actions=[]
        for side,title in (('tasks','当天顺序'),('waiting','未排入这天')):
            card=QFrame()
            card.setObjectName('PlanCard')
            col=QVBoxLayout(card)
            col.setContentsMargins(14,12,14,12)
            heading=ReadingLabel(title,'SectionHeading')
            setattr(self,side+'_heading',heading)
            col.addWidget(heading)
            items=QListWidget()
            items.setAccessibleName(title)
            items.setWordWrap(True)
            items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            items.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            items.setSpacing(4)
            col.addWidget(items,1)
            setattr(self,side,items)
            row=ActionRow()
            col.addWidget(row)
            if side=='tasks':
                self.change=make_button('调整顺序、日期或估时',self.edit,True)
                items.itemActivated.connect(lambda *_:self.edit())
                row.addWidget(self.change)
                self.actions.append(self.change)
            else:
                self.add=make_button('加入当天',self.append)
                self.previous=make_button('上一页',lambda:self.move_page(-10))
                self.next=make_button('下一页',lambda:self.move_page(10))
                for button in (self.add,self.previous,self.next):
                    self.actions.append(button)
                    row.addWidget(button)
            view=make_button('详情',lambda _,list_widget=items:self.details(list_widget))
            row.addWidget(view)
            self.actions.append(view)
            content.addWidget(card,1)
        self.message=ReadingLabel('','Quiet')
        self.message.hide()
        root.addWidget(self.message)
        self.retry=make_button('核对上次保存',self.send)
        self.retry.hide()
        root.addWidget(self.retry)
        self.day.dateChanged.connect(self.changed_day)
        self.tasks.currentRowChanged.connect(self.buttons)
        self.waiting.currentRowChanged.connect(self.buttons)
        self.buttons()

    def pending_writes(self):
        return bool(self.write.request or self.dialog and self.dialog.write.request)

    def changed_day(self,*_):
        self.offset=0
        self.restore_scroll=None
        self.value=None
        self.editor.setText('安排计划')
        self.buttons()
        self.refresh()

    def move_page(self,step):
        self.offset=max(0,self.offset+step)
        self.refresh()

    def buttons(self,*_):
        ready=bool(self.value and not self.pending_writes())
        for w in self.actions:w.setEnabled(ready)
        self.editor.setEnabled(ready)
        self.day.setEnabled(not self.pending_writes())
        self.undo_button.setEnabled(ready)
        if ready:
            item=self.selected(self.tasks)
            self.change.setEnabled(bool(item and item.get('movable')))
            self.add.setEnabled(bool(self.selected(self.waiting)))
            paged=self.offset>0 or self.value['waiting'].get('next_offset') is not None
            self.previous.setVisible(paged)
            self.next.setVisible(paged)
            self.previous.setEnabled(self.offset>0)
            self.next.setEnabled(self.value['waiting'].get('next_offset') is not None)

    @staticmethod
    def selected(widget):
        row=widget.currentItem()
        return row.data(Qt.ItemDataRole.UserRole) if row else None

    def details(self,widget):
        item=self.selected(widget)
        if item:self.host.open_task(item.get('target_id') or item['id'])

    def refresh(self):
        if self.pending_writes():return
        self.generation+=1
        generation=self.generation
        def loaded(value):
            if generation!=self.generation or self.host.closed:return
            if self.offset and not value['waiting']['items']:
                self.move_page(-10)
                return
            if self.value and self.value['epoch']!=value['epoch']:self.last_move=None
            self.value=value
            self.render()
            if self.restore_scroll is not None:
                self.tasks.verticalScrollBar().setValue(self.restore_scroll)
                self.restore_scroll = None
        def failed(error):
            if self.generation==generation and not self.host.closed:
                self.value=None
                self.buttons()
                self.host.show_error(error)
        self.bridge.query('plan_day',loaded,failed,date=day_text(self.day.date()),offset=self.offset)

    def render(self):
        value=self.value
        self.editor.setText('编辑计划' if value['plan'] else '创建计划')
        self.summary.setText(load_text(value['load'])+('  ·  休息日' if (value['plan'] or {}).get('mode')=='rest' else ''))
        load=value['load']
        self.capacity_bar.setVisible(bool(load['capacity']) and not load['missing'])
        if load['capacity']:
            self.capacity_bar.setRange(0,load['capacity'])
            self.capacity_bar.setValue(min(load['minutes'],load['capacity']))
        events=[item for item in value['items'] if item.get('fixed_schedule')]+value['continuations']
        lines=['固定安排  '+(('–'.join([e['start'],e['end']])) if e.get('start') and e.get('end') else '时段待确认')
               +'  '+(e.get('display_title') or e['title']) for e in events]
        if value['unknowns']:lines.append(f"{value['unknowns']} 项时段待确认")
        self.fixed.setText('\n'.join(lines) or '没有已确认的固定时段')
        self.fixed_scroll.setFixedHeight(min(110,max(42,(len(lines) or 1)*self.fontMetrics().height()+18)))
        tasks=[item for item in value['items'] if not item.get('fixed_schedule')]
        workload=value.get('workload')
        self.tasks_heading.setText((f"当天计划  ·  完成 {workload['done']} / {workload['total']}" if workload else '当天顺序')
                                   if tasks else ('计划中暂无任务' if value['plan'] else '尚无计划'))
        self.waiting_heading.setText(f"未排入这天  {value['waiting']['total']} 项")
        for widget,rows,key in ((self.tasks,tasks,'target_id'),(self.waiting,value['waiting']['items'],'id')):
            previous=(self.selected(widget) or {}).get(key)
            widget.clear()
            select=0
            for index,item in enumerate(rows):
                if item[key]==previous:select=index
                title=item.get('display_title') or item['title']
                minutes=item.get('planned_minutes') if key=='target_id' else item['data'].get('estimated_minutes')
                meta=[f'{minutes} 分钟' if minutes else '未估时']
                if key=='target_id':
                    title=f'{index+1}.  '+title
                    if item.get('start'):meta.insert(0,item['start']+'–'+item['end'])
                    result = item.get('result') or item.get('raw_result')
                    meta.append(RESULT_LABELS.get(result, '已反馈') if item.get('reported') else '未反馈')
                    if not item['movable'] and not item.get('reported'):meta.append('保留原安排')
                elif item['data'].get('due_date'):meta.append('截止 '+item['data']['due_date'])
                line=QListWidgetItem(title+'\n'+'  ·  '.join(meta))
                line.setToolTip(title)
                line.setData(Qt.ItemDataRole.UserRole,item)
                widget.addItem(line)
            if rows:widget.setCurrentRow(select)
        self.undo_button.setVisible(bool(self.last_move and self.last_move[1]==value['epoch']))
        self.buttons()

    def edit(self):
        item=self.selected(self.tasks)
        if self.dialog or self.pending_writes() or not self.value or not item or not item.get('movable'):return
        dialog=self.dialog=AdjustDialog(self,item)
        def finished(*_):
            self.dialog=None
            dialog.deleteLater()
            self.refresh()
        dialog.finished.connect(finished)
        dialog.open()

    def append(self):
        if self.pending_writes() or not self.value:return
        item=self.selected(self.waiting)
        if not item:return
        plan=self.value['plan'] or {}
        self.write.begin('add_to_plan',{'date':self.value['date'],'target_id':item['id'],
            'plan_id':plan.get('id'),'plan_version':plan.get('version')},self.value)
        self.send()

    def undo(self):
        if not self.last_move or self.pending_writes() or not self.value:return
        if self.last_move[1]!=self.value['epoch']:return
        self.write.begin('undo_plan_adjustment',{'request_id':self.last_move[0]},self.value)
        self.send()

    def send(self):
        if not self.write.request or self.write.busy:return
        name=self.write.request[0]
        self.generation+=1
        self.buttons()
        self.retry.hide()
        def saved(receipt):
            if name=='undo_plan_adjustment':self.last_move=None
            self.saved(receipt,'调整已撤销' if name=='undo_plan_adjustment' else '已加入计划')
        def failed(error):
            self.message.setText(error['message'])
            self.message.show()
            self.retry.setVisible(bool(self.write.request))
            self.buttons()
            self.refresh()
        self.write.send(saved,failed)

    def saved(self,receipt,message):
        if 'days' in receipt.get('result',{}):
            self.last_move=(receipt['request_id'],receipt['epoch'])
        self.message.setText(message)
        self.message.show()
        self.host.saved(receipt)
