import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication,QPushButton
from management.core import Core
from management.gui_dashboard import DashboardPage
from gui_test_support import QueuedCoreBridge, wait


def test_home_route_and_past_warnings_start_closed(tmp_path):
    app=QApplication.instance() or QApplication([])
    core=Core(tmp_path);bridge=QueuedCoreBridge(core);opened=[]
    page=DashboardPage(bridge,on_today=opened.append);page.show();page.refresh()
    try:
        wait(app,lambda:bridge.pending==0)
        assert '星期' in page.date.text()
        assert not page.past_box.isVisible() and not page.past_toggle.isChecked()
        next(b for b in page.findChildren(QPushButton) if b.text()=='查看今天').click()
        assert opened==[page.result['date']]
        assert core.query('list',type='task')['total']==0
    finally:page.close();page.deleteLater();app.processEvents()

def test_priority_uses_the_day_plan_and_distinct_warning_counts(tmp_path):
    from test_plan_assistance import cmd
    app=QApplication.instance() or QApplication([])
    core=Core(tmp_path)
    day=core.query('task_pool')['date']
    task=cmd(core,'create',{'type':'task','title':'Synthetic next','data':{'due_date':day}})['entity']
    cmd(core,'create_plan',{'date':day,'mode':'no_precise_time','blocks':[{'target_id':task['id'],'minutes':20}]})
    before=core.query('state')
    page=DashboardPage(QueuedCoreBridge(core))
    try:
        value=core.query('dashboard',date=day)
        page.render(value)
        assert 'Synthetic next' in page.up_next.text()
        assert page.body.indexOf(page.priority)<page.body.indexOf(page.metric_panel)
        counts=core.query('warnings',group='all',category='all',date=day)['category_counts']
        assert page.due_counts.text()==f"今日到期 {counts['today']} · 过期待核对 {counts['past']}"
        assert core.query('state')==before
    finally:page.close();page.deleteLater();app.processEvents()


def test_agenda_shows_all_active_classes_without_displacing_flexible_tasks(tmp_path,monkeypatch):
    from PySide6.QtCore import QDate,QTime
    from management import gui_schedule
    from test_plan_assistance import cmd
    from management.gui_today import TodayPage,next_plan_item
    from management.gui_plan_dialog import PlanDialog
    from PySide6.QtWidgets import QLabel
    app=QApplication.instance() or QApplication([])
    core=Core(tmp_path)
    day=core.query('task_pool')['date']
    date=QDate.fromString(day,'yyyy-MM-dd')
    tasks=[cmd(core,'create',{'type':'task','title':t})['entity'] for t in ('Z first','A second')]
    cmd(core,'create_plan',{'date':day,'mode':'no_precise_time','blocks':[{'target_id':t['id'],'minutes':20} for t in tasks]})
    for title,start,end in [('Class A','10:00','11:00'),('Class B','10:10','10:20'),('Class C','15:00','16:00')]:
        cmd(core,'create',{'type':'event','title':title,'data':{'date':day,'start':start,'end':end}})
    before=core.query('state')
    result=core.query('daily_review',date=day)
    assert next_plan_item(result['items'],date,date,QTime(10,15))['title']=='Class A'
    monkeypatch.setattr(gui_schedule,'business_clock',lambda zone=None:(date,QTime(10,15)))
    bridge=QueuedCoreBridge(core)
    home=DashboardPage(bridge)
    today=TodayPage(bridge)
    editor=PlanDialog(bridge,date=date)
    try:
        home.render(core.query('dashboard',date=day))
        today.date.setDate(date)
        today.render_plan(result)
        wait(app,lambda:bridge.pending==0)
        assert home.up_next_time.text()=='当前时段' and 'Class A' in home.up_next.text() and 'Class B' in home.up_next.text()
        assert '下一场固定安排' in home.schedule_more.text() and 'Class C' in home.schedule_more.text()
        assert '可自主安排' in home.schedule_more.text() and 'Z first' in home.schedule_more.text()
        assert '当前时段' in editor.agenda_note.text() and 'Class C' in editor.agenda_note.text()
        assert any('当前时段' in label.text() for label in today.plan_box.findChildren(QLabel))
        assert [row['title'] for row in result['items'][:2]]==['Z first','A second']
        assert before==core.query('state')
    finally:
        for widget in (home,today,editor):
            widget.close()
            widget.deleteLater()
        app.processEvents()
