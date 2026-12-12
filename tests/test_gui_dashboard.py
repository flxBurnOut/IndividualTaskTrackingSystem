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
