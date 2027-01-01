"""Progress across dates, plans, courses and projects, with optional reminder detail."""
from __future__ import annotations
from PySide6.QtCore import QDate,QTime,QEvent,Signal,Qt,QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QBoxLayout,QFrame,QScrollArea,QLabel,QLayout,QProgressBar,QPushButton,QGridLayout,QSizePolicy,QComboBox
from .gui_workspace import plain_label,make_button,clear_layout
from .gui_charts import CoverageChart, TaskWeekChart
from .gui_progress import AnimatedProgressBar
from .chart_preferences import normalize_chart_preferences
from .gui_layout import ActionRow, ReadingLabel


class DashboardPage(QScrollArea):
    error=Signal(object)
    review_attention=Signal(bool)
    chart_settings_requested=Signal(str)
    def __init__(self,bridge,parent=None,on_today=None,on_timetable=None,on_projects=None,on_task=None,on_chart_settings=None):
        super().__init__(parent);self.bridge=bridge;self.on_today=on_today;self.on_timetable=on_timetable;self.on_projects=on_projects;self.on_task=on_task
        self.generation=0;self.past_generation=0;self.dead=False;self.day=None;self.past_offset=0;self.result={};self.destroyed.connect(lambda *_:setattr(self,'dead',True))
        self.chart_preferences=normalize_chart_preferences()
        self.on_all_tasks=None
        self.requested_day=None
        self.owner_offset=0
        self.restore_scroll=None
        self._layout_pending=False;self._relayout_active=False
        self._layout_timer=QTimer(self);self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._apply_metric_layout)
        if on_chart_settings:self.chart_settings_requested.connect(on_chart_settings)
        self.setWidgetResizable(True);self.setFrameShape(QFrame.Shape.NoFrame)
        body=QWidget();self.body=QVBoxLayout(body);self.body.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint);self.body.setContentsMargins(0,0,10,12);self.body.setSpacing(12);self.setWidget(body)
        hero=QHBoxLayout();texts=QVBoxLayout();self.date=plain_label('正在读取今天…','DashboardDate');self.position=plain_label('','DashboardWeek');texts.addWidget(self.date);texts.addWidget(self.position);hero.addLayout(texts,1)
        self.today_button=make_button('查看今天',lambda:self.open_today(self.day),True)
        hero.addWidget(self.today_button)
        self.body.addLayout(hero)
        self.actions=ActionRow()
        self.body.addWidget(self.actions)
        for caption,delta in [('上一周',-7),('本周',0),('下一周',7)]:
            self.actions.addWidget(make_button(caption,lambda _,step=delta:self.change_week(step)))
        self.extras=make_button('日程与警戒')
        self.extras.setCheckable(True)
        self.actions.addWidget(self.extras)
        self.week_chart = TaskWeekChart()
        self.week_chart.day_selected.connect(self.open_today)
        self.body.addWidget(self.week_chart)
        self.priority = QFrame()
        self.priority.setObjectName('PlanCard')
        priority = QGridLayout(self.priority)
        priority.setContentsMargins(16,12,16,12)
        priority.setVerticalSpacing(4)
        priority.setHorizontalSpacing(16)
        self.up_next = ReadingLabel('正在读取安排…','SectionHeading')
        self.deadline = ReadingLabel('', 'SectionHeading')
        self.due_counts = ReadingLabel('', 'Quiet')
        self.up_next_time = ReadingLabel('接下来', 'Quiet')
        priority.addWidget(self.up_next_time,0,0)
        priority.addWidget(self.up_next,1,0)
        self.schedule_more = ReadingLabel('', 'Quiet')
        priority.addWidget(self.schedule_more,2,0,1,2)
        priority.addWidget(self.due_counts,0,1)
        priority.addWidget(self.deadline,1,1)
        priority.setColumnStretch(0,1);priority.setColumnStretch(1,1)
        self.body.addWidget(self.priority)
        self.priority.hide()
        self.extras.toggled.connect(self.priority.setVisible)
        self.metric_panel=QWidget();self.metric_panel.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Minimum)
        self.metric_grid=QGridLayout(self.metric_panel);self.metric_grid.setContentsMargins(0,0,0,0);self.metric_grid.setSpacing(18)
        self.metric_grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.metric_cards=[];self.metrics={};self.charts={}
        for key,title in [('plan','当日计划'),('warnings','当前警戒'),('tasks','全部有效任务')]:
            box=QFrame();box.setObjectName('CurrentWarningCard' if key=='warnings' else 'PlanCard');layout=QVBoxLayout(box);layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize);layout.setContentsMargins(16,14,16,14)
            heading=QHBoxLayout();heading.addWidget(plain_label(title,'SectionHeading'),1)
            if key!='warnings':
                preference='dashboard_today_style' if key=='plan' else 'dashboard_tasks_style'
                button=make_button('图表样式…',lambda _,name=preference:self.chart_settings_requested.emit(name))
                button.setObjectName('QuietButton');button.setAccessibleName('设置'+title+'图表样式');heading.addWidget(button)
            layout.addLayout(heading);value=plain_label('—','DashboardMetric');layout.addWidget(value);detail=plain_label('','Quiet');layout.addWidget(detail)
            chart=None
            if key!='warnings':
                chart=CoverageChart();chart.heading.hide();layout.addWidget(chart);self.charts[key]=chart
                chart.geometry_changed.connect(self._relayout_metric_cards)
            layout.addStretch();self.metrics[key]=(value,detail,chart);self.metric_cards.append(box)
        self.body.addWidget(self.metric_panel)
        self.reflow_metrics()
        head=QHBoxLayout();head.addWidget(plain_label('本周固定日程','SectionHeading'),1);head.addWidget(make_button('查看每周日程',lambda:self.on_timetable(self.day) if self.on_timetable else None));self.body.addLayout(head)
        self.week_heading=head.itemAt(0).widget()
        self.week_caption=ReadingLabel('','Quiet')
        self.body.addWidget(self.week_caption)
        self.week=QGridLayout();self.week.setSpacing(8);self.week_cards=[];self.body.addLayout(self.week)
        self.details_panel=QWidget();self.details_grid=QGridLayout(self.details_panel);self.details_grid.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize);self.details_grid.setContentsMargins(0,10,0,0);self.details_grid.setHorizontalSpacing(36);self.details_grid.setVerticalSpacing(24);self.body.addWidget(self.details_panel)
        self.attention_section=QWidget();attention=QVBoxLayout(self.attention_section);attention.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize);attention.setContentsMargins(0,0,0,0);attention.setSpacing(12)
        self.alert_box=QFrame();self.alert_box.setObjectName('CurrentWarningCard');alerts=QVBoxLayout(self.alert_box);alerts.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize);alerts.setContentsMargins(16,14,16,14)
        self.alert_title=ReadingLabel('需要留意','CurrentWarningTitle');alerts.addWidget(self.alert_title);self.alerts=QVBoxLayout();alerts.addLayout(self.alerts)
        self.all_alerts=make_button('在今天页查看全部警戒',lambda:self.open_today(self.day));alerts.addWidget(self.all_alerts);attention.addWidget(self.alert_box)
        self.past_toggle=QPushButton('已过节点');self.past_toggle.setCheckable(True);self.past_toggle.clicked.connect(self.load_past);attention.addWidget(self.past_toggle)
        self.past_box=QWidget();self.past_layout=QVBoxLayout(self.past_box);self.past_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize);self.past_layout.setContentsMargins(12,0,12,0);self.past_box.hide();attention.addWidget(self.past_box);attention.addStretch()
        self.attention_section.hide()
        self.extras.toggled.connect(self.toggle_alerts)
        self.term_filter=QComboBox()
        self.term_filter.setAccessibleName('课程学期范围')
        self.term_filter.setMinimumContentsLength(8)
        self.term_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for text,scope in [('当前学期','current'),('其他学期未结课','other_open'),('往期课程','history'),('全部学期','all'),('未分配学期','unassigned')]:
            self.term_filter.addItem(text,scope)
        self.term_filter.currentIndexChanged.connect(self.filter_owners)
        self.owner_section=QWidget();owners=QVBoxLayout(self.owner_section);owners.setContentsMargins(0,0,0,0);owners.setSpacing(8);owners.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.owner_heading=QHBoxLayout();self.owner_heading.addWidget(plain_label('课程与项目进度','SectionHeading'))
        self.owner_open=make_button('查看全部任务',self.show_tasks);self.owner_heading.addWidget(self.owner_open);owners.addLayout(self.owner_heading)
        filters=ActionRow()
        filters.addWidget(self.term_filter)
        self.prev_owners=make_button('上一页',lambda:self.turn_owners(-8))
        self.next_owners=make_button('下一页',lambda:self.turn_owners(8))
        filters.addWidget(self.prev_owners)
        filters.addWidget(self.next_owners)
        owners.addWidget(filters)
        owners.addWidget(ReadingLabel('课程按学期筛选，项目不分学期。进度含下级任务，与归属详情一致。','Quiet'))
        self.owner_rows=QGridLayout()
        self.owner_rows.setSpacing(10)
        self.owner_tiles=[]
        owners.addLayout(self.owner_rows)
        owners.addStretch()
        self.body.removeWidget(self.details_panel)
        self.body.insertWidget(self.body.indexOf(self.metric_panel),self.details_panel)
        self.body.addStretch()
        from .gui_theme import bind_theme
        body.installEventFilter(self)
        bind_theme(self,self.apply_visual_style)

    def eventFilter(self,watched,event):
        if event.type()==QEvent.Type.LayoutRequest and watched is self.widget() and not self.dead:
            self._fit_content()
        return super().eventFilter(watched,event)

    def _fit_content(self):
        body=self.widget()
        needed=max(self.body.minimumSize().height(),self.body.totalHeightForWidth(max(1,body.width())))
        if body.minimumHeight()!=needed:body.setMinimumHeight(needed)

    def show_tasks(self):
        if self.on_all_tasks:self.on_all_tasks()
        elif self.on_projects:self.on_projects(None)

    def open_today(self,day):
        if day and self.on_today:self.on_today(day)

    def set_chart_preferences(self,preferences):
        """Only repaint existing cards; filters, warnings and business state stay intact."""
        self.chart_preferences=normalize_chart_preferences(preferences,current=self.chart_preferences)
        self.charts['plan'].set_style(self.chart_preferences['dashboard_today_style'])
        self.charts['tasks'].set_style(self.chart_preferences['dashboard_tasks_style'])
        self._relayout_metric_cards()

    def _relayout_metric_cards(self):
        if not hasattr(self,'metric_cards') or self.dead:return
        self._layout_pending=True
        if not self._relayout_active and not self._layout_timer.isActive():self._layout_timer.start(0)

    def _apply_metric_layout(self):
        if self.dead:return
        # A chart can change height during the grid's resize pass. Re-entering
        # activate() there loses the new row height; settle it next event turn.
        self._layout_pending=False
        self._relayout_active=True
        try:
            for card in self.metric_cards:
                card.layout().invalidate();card.layout().activate();card.updateGeometry()
            # QGridLayout's height-for-width pass can otherwise propose a row
            # shorter than a resized card. Rebuild row bounds from live content
            # in both directions so switching back to bars can still shrink.
            for row in range(self.metric_grid.rowCount()):self.metric_grid.setRowMinimumHeight(row,0)
            for index in range(self.metric_grid.count()):
                card=self.metric_grid.itemAt(index).widget();row=self.metric_grid.getItemPosition(index)[0]
                minimum=max(card.minimumHeight(),card.minimumSizeHint().height(),card.layout().totalHeightForWidth(max(1,card.width())))
                self.metric_grid.setRowMinimumHeight(row,max(self.metric_grid.rowMinimumHeight(row),minimum))
            self.metric_grid.invalidate()
            required=max(self.metric_grid.minimumSize().height(),self.metric_grid.totalHeightForWidth(max(1,self.metric_panel.width())))
            self.metric_panel.setMinimumHeight(required);self.metric_panel.updateGeometry()
            # Re-evaluate the stacked alert sections after their wrapped text
            # has received the new column width, including the expanded history.
            for panel in (self.alert_box,self.past_box,self.attention_section,self.owner_section,self.details_panel):
                panel.layout().invalidate()
                panel.layout().activate()
                panel.updateGeometry()
            for row in range(self.details_grid.rowCount()):
                self.details_grid.setRowMinimumHeight(row,0)
            for index in range(self.details_grid.count()):
                panel=self.details_grid.itemAt(index).widget()
                if panel.isHidden():continue
                row=self.details_grid.getItemPosition(index)[0]
                minimum=max(panel.minimumSizeHint().height(),panel.layout().totalHeightForWidth(max(1,panel.width())))
                self.details_grid.setRowMinimumHeight(row,max(minimum,self.details_grid.rowMinimumHeight(row)))
            self.details_grid.invalidate()
            self.details_grid.activate()
            self.body.invalidate();self.body.activate();self.metric_grid.activate()
            # QScrollArea may hold a pre-wrap size while the final label is already
            # laid out below it. Bind the scroll extent to the actual content width.
            self._fit_content()
            self.widget().updateGeometry()
        finally:self._relayout_active=False
        if self._layout_pending:self._layout_timer.start(0)

    def reflow_metrics(self):
        if not hasattr(self,'metric_cards'):return
        from .gui_theme import current_appearance
        minimum=max(round(270*current_appearance()['font_size']/13),self.fontMetrics().horizontalAdvance('今日计划  图表样式…')+80)
        minimum=max(minimum,round(340*current_appearance()['font_size']/13))
        maximum_columns=2
        columns=maximum_columns if self.viewport().width()>=minimum*maximum_columns else 1
        while self.metric_grid.count():self.metric_grid.takeAt(0)
        plan,warning,tasks=self.metric_cards
        self.metric_grid.addWidget(plan,0,0)
        self.metric_grid.addWidget(tasks,0 if columns==2 else 1,1 if columns==2 else 0)
        self.metric_grid.addWidget(warning,1 if columns==2 else 2,0,1,columns,Qt.AlignmentFlag.AlignLeft)
        warning.layout().setDirection(QBoxLayout.Direction.LeftToRight)
        warning.setObjectName('WarningSummary');warning.layout().setContentsMargins(0,2,0,2)
        warning.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Preferred)
        self.metrics['warnings'][0].setObjectName('SectionHeading')
        self.metrics['warnings'][1].setVisible(False)
        for index in range(3):self.metric_grid.setColumnStretch(index,1 if index<columns else 0)
        self._relayout_metric_cards()

    def apply_visual_style(self):
        if not hasattr(self,'owner_section'):return
        self.owner_heading.setStretch(0,1)
        self.alert_box.setObjectName('ContentSection')
        self.alert_box.layout().setContentsMargins(0,0,0,0)
        for widget,layout in ((self.all_alerts,self.alert_box.layout()),(self.past_toggle,self.attention_section.layout()),(self.owner_open,self.owner_heading)):
            widget.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed)
            layout.setAlignment(widget,Qt.AlignmentFlag.AlignLeft)
            widget.setObjectName('QuietButton')
        self.reflow_details()
        self.reflow_metrics()
        for widget in (self.alert_box,self.metric_cards[1],self.metrics['warnings'][0]):
            widget.style().unpolish(widget);widget.style().polish(widget);widget.update()

    def reflow_details(self):
        if not hasattr(self,'owner_section'):return
        from .gui_theme import current_appearance
        columns=2 if self.viewport().width()>=round(920*current_appearance()['font_size']/13) else 1
        while self.details_grid.count():self.details_grid.takeAt(0)
        # Let the grid supply each section's full height-for-width geometry.
        # AlignTop clamps a nested widget to its unwrapped sizeHint; the
        # stretches inside the sections already keep their contents at the top.
        self.details_grid.addWidget(self.owner_section,0,0)
        self.details_grid.addWidget(self.attention_section,0 if columns==2 else 1,1 if columns==2 else 0)
        self.attention_section.setVisible(self.extras.isChecked() or not self.result.get('week_workload'))
        split=columns==2 and not self.attention_section.isHidden()
        self.details_grid.setColumnStretch(0,3 if split else 1)
        self.details_grid.setColumnStretch(1,2 if split else 0)
        self.reflow_owners(split)

    def reflow_owners(self,split):
        if not hasattr(self,'owner_tiles'):return
        width=self.viewport().width()*(.56 if split else 1)
        columns=max(1,min(3,len(self.owner_tiles),int(width/max(330,self.fontMetrics().height()*18))))
        while self.owner_rows.count():self.owner_rows.takeAt(0)
        for i,tile in enumerate(self.owner_tiles):
            self.owner_rows.addWidget(tile,i//columns,i%columns)
        for i in range(3):
            self.owner_rows.setColumnStretch(i,int(i<columns))


    def toggle_alerts(self,visible):
        self.reflow_details()
        self._relayout_metric_cards()

    def change_week(self,delta):
        if not self.day:return
        self.requested_day=QDate.fromString(self.day,'yyyy-MM-dd').addDays(delta).toString('yyyy-MM-dd') if delta else None
        self.refresh()

    def filter_owners(self,*_):
        self.owner_offset=0
        self.refresh()

    def turn_owners(self,delta):
        self.owner_offset=max(0,self.owner_offset+delta)
        self.refresh()

    def restore_position(self):
        if self.restore_scroll is not None and not self.dead:
            self.verticalScrollBar().setValue(self.restore_scroll)
            self.restore_scroll=None

    def refresh(self):
        self.generation+=1;generation=self.generation
        def loaded(result):
            if self.dead or generation!=self.generation:return
            if self.owner_offset and not result['owners']:
                self.turn_owners(-8)
                return
            self.result=result;self.day=result['date'];self.render(result)
            if self.restore_scroll is not None:QTimer.singleShot(0,self,self.restore_position)
            self.review_attention.emit(not result['plan'].get('can_review',result['plan']['has_plan']) or result['plan']['summary'].get('pending_review',0)>0)
            if self.past_toggle.isChecked():self.load_past()
        self.bridge.query('dashboard',loaded,lambda e:self.error.emit(e) if not self.dead and generation==self.generation else None,
                          progress=True,date=self.requested_day,term_scope=self.term_filter.currentData(),owner_offset=self.owner_offset)

    def render_priority(self,r):
        from .gui_schedule import schedule, describe, summary_text
        plan=r['plan']
        date=r.get('date') or self.day
        day=QDate.fromString(date,'yyyy-MM-dd')
        groups=schedule(r,day)
        self.up_next_time.setText(groups[0][0] if groups else '当天安排')
        self.schedule_more.setText(summary_text(groups[1:]))
        self.schedule_more.setVisible(len(groups)>1)
        if groups:
            title=describe(*groups[0])
        elif not plan.get('can_review',plan.get('has_plan')):
            title='还没有安排，可到今天页添加'
        elif plan['summary'].get('unreported'):
            title='尚有结果待核对'
        else:
            title='暂无后续安排'
        self.up_next.setText(title)
        warnings=r['warnings']
        cats=warnings.get('category_counts',{})
        self.due_counts.setText(f"今日到期 {cats.get('today',0)} · 过期待核对 {warnings['counts']['past']}")
        first=next((v for v in warnings['items'] if v.get('due_date')),None)
        if first:
            self.deadline.setText((first.get('display_title') or first['title'])+
                                  (' · '+first['due_date'] if first['due_date']!=date else ''))
        else:
            self.deadline.setText('有日期待核对' if cats.get('unknown') else '暂无临近截止事项')

    def render(self,r):
        self.week_chart.set_days(r['days'], r.get('date', self.day))
        self.render_priority(r)
        self.term_filter.blockSignals(True)
        while self.term_filter.count()>5:self.term_filter.removeItem(5)
        for term in r.get('terms',[]):self.term_filter.addItem(term['title'],term['id'])
        self.term_filter.setCurrentIndex(max(0,self.term_filter.findData(r.get('term_scope','current'))))
        self.term_filter.blockSignals(False)
        self.prev_owners.setVisible(self.owner_offset>0)
        self.next_owners.setVisible(bool(r.get('owners_more')))
        self.today_button.setText('查看当天' if self.requested_day else '查看今天')
        if r.get('week_workload'):
            self.attention_section.setVisible(self.extras.isChecked())
            self.week_heading.setText('本周进度与固定日程')
            week=r['week_workload']
            self.week_caption.setText(f"计划任务完成 {week['done']} / {week['total']} 项  ·  未反馈 {week['unreported']} 项  ·  明确未完成 {week['incomplete']} 项"
                + ('  ·  历史记录覆盖不完整' if not r.get('week_coverage') else ''))
        else:self.week_caption.setText('')
        self.result=r
        self.date.setText(r['date_label']+'  '+r['weekday']);self.position.setText((r['week_label'] if r['periods'] else '本周')+'  ·  '+r['week_start'][5:]+' — '+r['week_end'][5:])
        self.position.setToolTip('\n'.join(p['title']+'：'+p['label'] for p in r['periods']))
        daily=r['plan']['summary']
        if not r.get('workload'):
            value,detail,chart=self.metrics['plan']
            value.setText(f"{daily['done']} / {daily['total']}" if r['plan'].get('can_review',r['plan']['has_plan']) else '尚未安排')
            detail.setText('已完成 / 计划与固定安排' if r['plan'].get('can_review',r['plan']['has_plan']) else '进入今天，生成或手动安排')
            chart.set_summary(daily,denominator='今日计划与固定安排；任务完成和出勤分别统计')
            if daily.get('fixed_scheduled'):
                reported=daily['total']-daily['unreported']
                value.setText(f"{reported} / {daily['total']}")
                detail.setText(f"已反馈 · 参加 {daily.get('attended',0)} 次 · 待补 {daily.get('catchup_needed',0)} 次")
        else:
            workload=r['workload']
            value,detail,chart=self.metrics['plan']
            value.setText(f"{workload['done']} / {workload['total']}" if workload['total'] else ('空计划' if r['plan']['has_plan'] else '当天无计划任务'))
            history=r.get('history')
            scope='计划任务完成数'
            if history:scope+=f"  ·  调整前 {history['original_done']} / {history['original_count']}  ·  移出 {history['moved_out']} 项"
            if daily.get('fixed_scheduled'):scope+=f"  ·  出勤 {daily['attended']} 次，待补 {daily['catchup_needed']} 次"
            detail.setText(scope)
            chart.set_summary(workload,denominator='所选日期的当前计划任务')
        counts=r['warnings']['counts'];value,detail,_=self.metrics['warnings'];value.setText(str(counts['current'])+' 项');detail.setText('当前警戒与日期待核对事项')
        tasks=r['tasks'];value,detail,chart=self.metrics['tasks'];value.setText(str(tasks['open'])+' 项待办');detail.setText(str(tasks['done'])+' 项已完成，记录保留')
        chart.set_summary({'total':tasks['total'],'done':tasks['done'],'breakdown':[
            {'key':'done','kind':'task','result':'done','count':tasks['done']},
            {'key':'open','kind':'task','result':'unknown','count':tasks['open'],'label':'任务 · 待办（含待反馈）'},
        ]},denominator='全部活动任务；待办不等于失败')
        clear_layout(self.week);self.week_cards=[]
        for day in r['days']:
            box=QFrame();box.setObjectName('DashboardToday' if day['is_today'] else 'PlanCard');column=QVBoxLayout(box);column.setContentsMargins(8,10,8,10)
            button=make_button(day['weekday']+' '+day['date'][5:].replace('-','/'),lambda _,d=day['date']:self.open_today(d));column.addWidget(button)
            work=day.get('workload')
            if work:
                label=f"完成 {work['done']} / {work['total']}" if work['total'] else ('空计划' if day['has_plan'] else '无计划')
                column.addWidget(plain_label(label,'Body'))
                if work['total']:
                    bar=AnimatedProgressBar(reveal_scope=self,reveal_key=('weekday',day['date']))
                    bar.setTextVisible(False)
                    bar.setFixedHeight(6)
                    bar.setRange(0,work['total'])
                    bar.setValue(work['done'])
                    column.addWidget(bar)
            for event in day['events'][:2]:
                label=(event.get('start') or '时间待核对')+' '+(event.get('owner_code') or event.get('owner_label') or '')
                kind={'lecture':'Lecture','tutorial':'Tutorial','lab':'Lab','exam':'考核'}.get(event.get('event_kind'),event['title'])
                text=plain_label(label+'\n'+kind,'Quiet');text.setMinimumWidth(0);column.addWidget(text)
            if not day['events']:column.addWidget(plain_label('无固定安排','Quiet'))
            if day['event_count']>2:column.addWidget(plain_label('另有 '+str(day['event_count']-2)+' 项','Quiet'))
            column.addStretch();self.week_cards.append(box)
        self.reflow_week()
        self._render_detail_rows(r)
        self._relayout_metric_cards()

    def _render_detail_rows(self,r):
        counts=r['warnings']['counts']
        clear_layout(self.alerts)
        for item in r['warnings']['items']:self.warning_row(self.alerts,item)
        if not r['warnings']['items']:self.alerts.addWidget(plain_label('当前没有进入已配置警戒范围的事项。','Quiet'))
        self.alert_title.setText('当前需要留意（不含过期） · '+str(counts['current'])+' 项');self.all_alerts.setVisible(r['warnings'].get('next_offset') is not None)
        self.past_toggle.setText(('收起' if self.past_toggle.isChecked() else '展开')+'过期待核对 · '+str(counts['past'])+' 项');self.past_toggle.setVisible(counts['past']>0)
        if not counts['past']:self.past_toggle.setChecked(False);self.past_box.hide()
        clear_layout(self.owner_rows)
        self.owner_tiles=[]
        if not r['owners']:
            self.owner_tiles.append(ReadingLabel('这个范围内还没有课程或项目。','Quiet'))
        for owner in r['owners']:
            tile=QFrame()
            tile.setObjectName('PlanCard')
            row=QVBoxLayout(tile)
            row.setContentsMargins(12,10,12,12)
            row.setSpacing(6)
            row.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            button=make_button(owner['label'],lambda _,o=owner['id']:self.on_projects(o) if self.on_projects else None)
            summary=plain_label(str(owner['done'])+' / '+str(owner['total'])+' 已完成','Quiet')
            # Owner names are user text, not short action captions. Keeping
            # them in a capped single-line button silently cut off the name.
            row.addWidget(ReadingLabel(owner['label'],'SectionHeading'))
            if owner.get('term'):row.addWidget(ReadingLabel(owner['term'],'Quiet'))
            button.setText('查看');button.setObjectName('OwnerOpen')
            button.setAccessibleName('查看课程或项目：'+owner['label'])
            actions=ActionRow();actions.addWidget(summary);actions.addWidget(button)
            row.addWidget(actions)
            bar=AnimatedProgressBar(reveal_scope=self,reveal_key=('owner',owner.get('id',owner.get('title'))));bar.setRange(0,max(1,owner['total']));bar.setValue(owner['done']);bar.setTextVisible(False)
            bar.setObjectName('OwnerProgress');bar.setFixedHeight(12);bar.setMaximumWidth(280);row.addWidget(bar)
            self.owner_tiles.append(tile)
        self.reflow_details()

    def reflow_week(self):
        if not hasattr(self,'week_cards') or not self.week_cards:return
        from .gui_theme import current_appearance
        minimum=140*current_appearance()['font_size']/13
        columns=7 if self.viewport().width()>=minimum*7 else 4 if self.viewport().width()>=minimum*4 else 3
        while self.week.count():self.week.takeAt(0)
        for index,card in enumerate(self.week_cards):self.week.addWidget(card,index//columns,index%columns)
        for index in range(7):self.week.setColumnStretch(index,1 if index<columns else 0)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.reflow_metrics()
        self.reflow_week()
        self.reflow_details()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type() in {QEvent.Type.FontChange,QEvent.Type.ApplicationFontChange,QEvent.Type.StyleChange}:
            self.reflow_metrics()
            self.reflow_week()
            self.reflow_details()

    def warning_row(self,layout,item):
        row=QVBoxLayout();row.setSpacing(4)
        title=item.get('display_title') or item['title']
        caption=ReadingLabel(title,'SectionHeading');row.addWidget(caption)
        if item.get('owner_label') and item['owner_label'] not in title:row.addWidget(ReadingLabel(item['owner_label'],'Quiet'))
        row.addWidget(ReadingLabel(item.get('reason',''),'Body'))
        if self.on_task:
            button=make_button('查看事项  ›',lambda _,i=item['id']:self.on_task(i));button.setObjectName('QuietButton')
            button.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed);row.addWidget(button,0,Qt.AlignmentFlag.AlignLeft)
        row.addSpacing(10);layout.addLayout(row)

    def load_past(self,*_,offset=0):
        count=self.result.get('warnings',{}).get('counts',{}).get('past',0)
        self.past_toggle.setText(('收起' if self.past_toggle.isChecked() else '展开')+f'过期待核对 · {count} 项')
        self.past_generation+=1;request=self.past_generation
        self.past_box.setVisible(self.past_toggle.isChecked())
        self._relayout_metric_cards()
        if not self.past_toggle.isChecked():return
        generation=self.generation
        def loaded(result):
            if self.dead or generation!=self.generation or request!=self.past_generation or not self.past_toggle.isChecked():return
            clear_layout(self.past_layout)
            for item in result['items']:self.warning_row(self.past_layout,item)
            controls=QHBoxLayout()
            if offset:controls.addWidget(make_button('上一页',lambda:self.load_past(offset=max(0,offset-5))))
            if result.get('next_offset') is not None:controls.addWidget(make_button('下一页',lambda:self.load_past(offset=result['next_offset'])))
            self.past_layout.addLayout(controls)
            self._relayout_metric_cards()
        self.bridge.query('warnings',loaded,lambda e:self.error.emit(e) if not self.dead and generation==self.generation and request==self.past_generation and self.past_toggle.isChecked() else None,date=self.day,group='past',limit=5,offset=offset)
