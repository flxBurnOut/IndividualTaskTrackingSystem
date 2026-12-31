"""Asynchronous settings, in-dialog Codex candidates and lossless simple forms."""
from __future__ import annotations
import copy
import os
import time
import uuid
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QDate, QTime, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QPushButton
from management.core import Core
from management.gui_assistant import AssistanceDialog
from management.gui_forms import EntityForm
from management.gui_workflows import HabitsDialog
from management.schemas import BusinessError
from management.storage import encode


from gui_test_support import app,app_with_fonts


from gui_test_support import ControlledBridge, QueuedCoreBridge, wait


def cmd(core,name,payload):
    state=core.query('state')
    return core.command(name,payload,request_id=str(uuid.uuid4()),epoch=state['epoch'],expected_revision=state['revision'])


def preference(revision=10,time='22:10'):
    return {'daily':{'enabled':True,'time':time},'weekly':{'enabled':False,'weekday':5,'time':'18:45'},
            'timezone':'Asia/Shanghai','epoch':'synthetic-epoch','revision':revision}


def save_button(dialog):
    return next(b for b in dialog.findChildren(QPushButton) if b.text()=='保存复盘时间')


def proposal(id='job-a',title='Synthetic candidate',status='awaiting_review'):
    return {'id':id,'kind':'ai','status':status,'input':{'prompt':'Synthetic prompt','context':{}},
            'result':{'summary':'Review before writing: '+title,'unknowns':['Not reported remains unknown'],
                      'actions':[{'command':'create','payload':{'type':'task','title':title},'reason':'Explicit request'}]} if status=='awaiting_review' else None}


@pytest.fixture
def settings_dialog(app,tmp_path):
    bridge=ControlledBridge()
    dialog=HabitsDialog(bridge,{'types':[]})
    dialog.show()
    yield dialog,bridge
    dialog.close()
    dialog.deleteLater()
    app.processEvents()


@pytest.fixture
def assistant_dialog(app):
    bridge=ControlledBridge()
    dialog=AssistanceDialog(bridge,prompt='Please organize this synthetic task',business_date='2030-01-07')
    dialog.show()
    yield dialog,bridge
    dialog.close()
    dialog.deleteLater()
    app.processEvents()




def test_reminder_save_waits_for_initial_asynchronous_read(settings_dialog):
    dialog,bridge=settings_dialog
    assert not save_button(dialog).isEnabled()
    save_button(dialog).click()
    dialog.save_review_times()
    assert bridge.commands==[]
    bridge.deliver('review_preferences',preference())
    assert save_button(dialog).isEnabled()
    assert dialog.daily_time.time().toString('HH:mm')=='22:10'
    assert dialog.weekly_day.currentIndex()==5
    assert not dialog.weekly_time.isEnabled()
    assert not dialog.weekly_enabled.isChecked()


def test_reminder_save_uses_loaded_snapshot_and_disables_duplicate_submission(settings_dialog):
    dialog,bridge=settings_dialog
    bridge.deliver('review_preferences',preference(revision=17))
    dialog.daily_time.setTime(QTime(23,5))
    dialog.weekly_enabled.setChecked(True)
    dialog.weekly_day.setCurrentIndex(6)
    dialog.weekly_time.setTime(QTime(20,25))
    save_button(dialog).click()
    save_button(dialog).click()
    dialog.save_review_times()
    assert len(bridge.commands)==1
    call=bridge.commands[0]
    assert call['name']=='set_review_preferences'
    assert call['payload']=={'daily':{'enabled':True,'time':'23:05'},'weekly':{'enabled':True,'weekday':6,'time':'20:25'},'timezone':'Asia/Shanghai'}
    assert call['options']=={'epoch':'synthetic-epoch','expected_revision':17}
    assert not dialog.daily_time.isEnabled() and not dialog.weekly_day.isEnabled()
    call['callback']({'epoch':'synthetic-epoch','revision':18,'result':{}})
    assert '已保存' in dialog.preference_note.text()
    assert save_button(dialog).isEnabled()


def test_late_preferences_response_cannot_overwrite_newer_read(settings_dialog):
    dialog,bridge=settings_dialog
    dialog.load_review_times()
    bridge.deliver('review_preferences',preference(revision=20,time='23:40'))
    dialog.daily_time.setTime(QTime(23,50))
    bridge.deliver('review_preferences',preference(revision=10,time='19:00'),first=True)
    assert dialog.daily_time.time().toString('HH:mm')=='23:50'
    assert dialog.preferences_revision==20


def test_reminder_failed_save_retains_user_values(settings_dialog):
    dialog,bridge=settings_dialog
    bridge.deliver('review_preferences',preference())
    dialog.daily_time.setTime(QTime(23,15))
    save_button(dialog).click()
    bridge.commands[0]['error']({'code':'revision_conflict','message':'Settings changed elsewhere; read again'})
    assert dialog.daily_time.time().toString('HH:mm')=='23:15'
    assert 'changed' in dialog.message.text()
    assert bridge.commands[0]['payload']['daily']['time']=='23:15'


def test_real_settings_round_trip_reuses_two_schedules_and_does_not_enable_defaults(app,tmp_path):
    core=Core(tmp_path/'settings-core')
    bridge=QueuedCoreBridge(core)
    dialog=HabitsDialog(bridge,core.query('capabilities'))
    reopened=None
    try:
        wait(app,lambda:bridge.pending==0)
        assert not dialog.daily_enabled.isChecked() and not dialog.weekly_enabled.isChecked()
        assert core.query('list',type='schedule')['total']==0
        dialog.daily_enabled.setChecked(True)
        dialog.daily_time.setTime(QTime(22,35))
        dialog.weekly_enabled.setChecked(True)
        dialog.weekly_day.setCurrentIndex(4)
        dialog.weekly_time.setTime(QTime(20,10))
        save_button(dialog).click()
        wait(app,lambda:bridge.pending==0)
        assert '已保存' in dialog.preference_note.text(),dialog.message.text()
        schedules=core.query('list',type='schedule')['items']
        ids={s['id'] for s in schedules}
        assert len(ids)==2
        save_button(dialog).click()
        wait(app,lambda:bridge.pending==0)
        assert {s['id'] for s in core.query('list',type='schedule')['items']}==ids
        reopened=HabitsDialog(bridge,core.query('capabilities'))
        wait(app,lambda:bridge.pending==0)
        assert reopened.daily_time.time().toString('HH:mm')=='22:35'
        assert reopened.weekly_day.currentIndex()==4
        assert reopened.weekly_time.time().toString('HH:mm')=='20:10'
    finally:
        dialog.close()
        if reopened:
            reopened.close()














def test_simplified_form_edit_preserves_hidden_fields_status_and_unlisted_data(app,tmp_path):
    core=Core(tmp_path/'form-core')
    entity=cmd(core,'create',{'type':'task','title':'Original','status':'blocked','data':{
        'completion_gate':'Explicit gate','estimated_minutes':35,'priority':'high','notes':'Keep existing note',
        'custom_extension_data':{'source':'retained','count':7}}})['result']['entity']
    bridge=QueuedCoreBridge(core)
    dialog=EntityForm(bridge,core.query('capabilities'),entity=entity)
    try:
        assert not dialog.form.isRowVisible(dialog.status_box)
        assert dialog.field_layout.isRowVisible(dialog.fields['priority'])
        dialog.title_edit.setText('Renamed without data loss')
        dialog.more_fields.click()
        dialog.more_fields.click()
        dialog.save()
        wait(app,lambda:bridge.pending==0)
        assert dialog.result()==QDialog.DialogCode.Accepted,dialog.error_label.text()
        updated=core.query('get',id=entity['id'])['entity']
        assert updated['title']=='Renamed without data loss'
        assert updated['status']=='blocked'
        for key,value in entity['data'].items():
            assert updated['data'][key]==value
    finally:
        dialog._discard_close=True;dialog.saving=False;dialog._uncertain=False;dialog.close()


def test_new_simple_form_does_not_invent_unknown_date_or_minutes(app,tmp_path):
    core=Core(tmp_path/'new-form')
    bridge=QueuedCoreBridge(core)
    dialog=EntityForm(bridge,core.query('capabilities'),default_type='task')
    try:
        dialog.title_edit.setText('Only a known title')
        dialog.save()
        wait(app,lambda:bridge.pending==0)
        assert dialog.result()==QDialog.DialogCode.Accepted,dialog.error_label.text()
        entity=core.query('list',type='task')['items'][0]
        assert 'estimated_minutes' not in entity['data']
        assert 'due_date' not in entity['data']
        assert entity['status']=='active'
    finally:
        dialog._discard_close=True;dialog.saving=False;dialog._uncertain=False;dialog.close()



def test_reminder_reload_during_save_cannot_overwrite_saved_value(settings_dialog):
    dialog,bridge=settings_dialog
    bridge.deliver('review_preferences',preference(revision=10,time='22:10'))
    dialog.daily_time.setTime(QTime(23,25))
    save_button(dialog).click()
    dialog.load_review_times()
    bridge.commands[0]['callback']({'epoch':'synthetic-epoch','revision':11,'result':{}})
    for query in bridge.queries:
        if query['name']=='review_preferences' and not query['delivered']:
            query['delivered']=True
            query['callback'](preference(revision=10,time='22:10'))
    assert dialog.daily_time.time().toString('HH:mm')=='23:25'
    assert dialog.preferences_revision==11




def test_disabled_extension_field_survives_simplified_builtin_edit(app,tmp_path):
    core=Core(tmp_path/'extension-edit')
    cmd(core,'install_module',{'manifest':{'id':'ux_test','version':1,'fields':[
        {'id':'external_score','label':'外部记录分数','target_type':'task','type':'integer'}]}})
    entity=cmd(core,'create',{'type':'task','title':'Original','data':{'external_score':7,'notes':'Confirmed source'}})['result']['entity']
    cmd(core,'disable_module',{'id':'ux_test'})
    bridge=QueuedCoreBridge(core)
    dialog=EntityForm(bridge,core.query('capabilities'),entity=entity)
    try:
        dialog.more_fields.click()
        assert not dialog.fields['external_score'].isEnabled()
        dialog.title_edit.setText('Renamed with module disabled')
        dialog.save()
        wait(app,lambda:bridge.pending==0)
        assert dialog.result()==QDialog.DialogCode.Accepted,dialog.error_label.text()
        submitted=bridge.commands[-1][1]['patch']['data']
        assert 'external_score' not in submitted
        result=core.query('get',id=entity['id'])['entity']
        assert result['data']['external_score']==7
        assert result['data']['notes']=='Confirmed source'
    finally:
        dialog._discard_close=True;dialog.saving=False;dialog._uncertain=False;dialog.close()


def conversation_result(job=None,state='available',active=None,text='Synthetic reply'):
    return {'conversation':{'id':'conversation-a','scope':{'kind':'daily_plan','date':'2030-01-07'},'active_job_id':active,'current_proposal_job_id':job,'source_ids':[],'sources':[]},
            'messages':[{'id':'reply-'+str(job),'seq':2,'role':'assistant','text':text,'job_id':job,'state':'completed','proposal_state':state}], 'has_more':False}


def ready_conversation(dialog,bridge):
    bridge.deliver('settings',{'settings':{'ai':{'enabled':True}}})
    bridge.deliver('conversation',{'conversation':None,'messages':[],'has_more':False})


def ready_candidate(dialog,bridge,id='job-a'):
    ready_conversation(dialog,bridge)
    dialog.send.click()
    assert bridge.commands[-1]['name']=='send_message'
    bridge.commands[-1]['callback']({'result':{'job':{'id':id},'conversation':{'active_job_id':id}}})
    bridge.deliver('conversation',conversation_result(id))
    bridge.deliver('job',{'job':proposal(id)},id=id)
    assert dialog.apply.isEnabled()


def assistant_text(dialog):
    from PySide6.QtWidgets import QTextBrowser
    return '\n'.join(w.toPlainText() for w in dialog.history_body.findChildren(QTextBrowser))


def test_codex_candidate_and_confirmation_stay_under_same_reply(assistant_dialog):
    dialog,bridge=assistant_dialog;ready_candidate(dialog,bridge)
    assert 'Synthetic candidate' in assistant_text(dialog)
    assert 'Not reported remains unknown' in assistant_text(dialog)
    assert dialog.apply.parent() is not dialog
    dialog.apply.click()
    assert bridge.commands[-1]['name']=='apply_proposal'
    assert bridge.commands[-1]['payload']=={'id':'job-a'}
    assert not dialog.apply.isEnabled()
    bridge.commands[-1]['callback']({'result':{'job_id':'job-a'}})
    bridge.deliver('conversation',conversation_result('job-a',state='applied'))
    bridge.deliver('job',{'job':proposal('job-a',status='applied')},id='job-a')
    assert not dialog.apply.isVisible()


def test_new_current_candidate_needs_its_complete_content_before_apply(assistant_dialog):
    dialog,bridge=assistant_dialog;ready_candidate(dialog,bridge)
    dialog.poll();bridge.deliver('conversation',conversation_result('job-b'))
    assert dialog.job_id=='job-b' and not dialog.apply.isVisible()
    dialog.apply_result()
    assert not any(c['name']=='apply_proposal' for c in bridge.commands)
    bridge.deliver('job',{'job':proposal('job-b','New candidate read in full')},id='job-b')
    assert 'New candidate read in full' in assistant_text(dialog)
    dialog.apply.click();assert bridge.commands[-1]['payload']=={'id':'job-b'}


def test_late_old_conversation_error_does_not_replace_new_send(assistant_dialog):
    dialog,bridge=assistant_dialog;ready_conversation(dialog,bridge)
    dialog.poll();old=bridge.take('conversation')
    dialog.start_job();bridge.commands[-1]['callback']({'result':{'job':{'id':'new-job'}}})
    old['error']({'message':'Old error must stay invisible'})
    assert dialog.active_job_id=='new-job'
    assert 'Old error' not in dialog.status.text()
    assert dialog.send.text()=='停止'


def test_unconfigured_chat_has_one_settings_path_and_no_legacy_toolbar(app):
    bridge=ControlledBridge();opened=[];dialog=AssistanceDialog(bridge,on_open_settings=lambda:opened.append(True))
    try:
        bridge.deliver('settings',{'settings':{'ai':{'enabled':False}}})
        bridge.deliver('conversation',{'conversation':None,'messages':[]})
        assert not dialog.send.isEnabled()
        labels=[w.text() for w in dialog.findChildren(QPushButton)]
        assert '连接 Codex' in labels
        assert all('复制到' not in t and '继续上次' not in t for t in labels)
        dialog.connect_button.click();assert opened==[True] and bridge.commands==[]
    finally:dialog.close()


def test_plain_source_text_is_not_html_and_cancelled_candidate_cannot_apply(assistant_dialog):
    dialog,bridge=assistant_dialog;ready_conversation(dialog,bridge)
    dialog.poll();bridge.deliver('conversation',conversation_result(None,state='none',text='<b>Literal source text</b>'))
    assert '<b>Literal source text</b>' in assistant_text(dialog)
    dialog.apply_result();assert bridge.commands==[]
    dialog.poll();bridge.deliver('conversation',conversation_result('old',state='cancelled'))
    bridge.deliver('job',{'job':proposal('old',status='cancelled')},id='old')
    dialog.apply_result();assert bridge.commands==[]


def test_late_candidate_after_apply_cannot_reenable_old_proposal(assistant_dialog):
    dialog,bridge=assistant_dialog;ready_candidate(dialog,bridge)
    dialog.load_proposal('job-a');old=bridge.take('job',id='job-a')
    dialog.apply.click();bridge.commands[-1]['callback']({'result':{'job_id':'job-a'}})
    old['callback']({'job':proposal('job-a')})
    assert not dialog.apply.isEnabled()


def notice_candidate(core,task,*,sourced=True):
    """Drive the existing candidate pipeline with a deterministic synthetic Agent answer."""
    from management.session_coordinator import complete_candidate
    text='合成课程通知：截止时间改为 18:00。'
    source_ids=[]
    import asyncio,re
    if sourced:
        notice=cmd(core,'add_source',{'kind':'notice','title':'课程通知','text':text})['result']['entity']
        source_ids.append(notice['id'])
        from management.mcp_server import create_server
        server=create_server(core.root,client=core)
        answer=asyncio.run(server.call_tool('query_business',{'name':'source_content','params':{'id':notice['id']}}))
        assert not answer.is_error and not answer.structured_content['next_offset']
        text=answer.structured_content['text']
    new_time=re.search(r'\d\d:\d\d',text).group()
    cmd(core,'settings',{'settings':{'ai':{'enabled':True}}})
    sent=cmd(core,'send_message',{'text':'核对这份合成通知','scope':{'kind':'general'}})['result']
    proposal={'summary':'核对报告截止时间','sources':['课程通知']+source_ids,'unknowns':[],
              'actions':[{'command':'update','reason':text,'payload':{
                  'id':task['id'],'version':task['version'],'patch':{'data':{'due_time':new_time,'source_text':text}}}}]}
    with core.store.connect() as c:
        job=core._job(c,sent['job']['id'])
        complete_candidate(core,c,job,proposal)
    return job['id']


@pytest.mark.parametrize('decision',['apply','keep','conflict','later'])
def test_notice_comparison_and_receipt_bound_correction(app_with_fonts,tmp_path,decision):
    from management.gui_changes import ChangeDialog
    from management.gui_theme import apply_appearance,current_appearance
    app=app_with_fonts
    old=current_appearance()
    apply_appearance(app,{'theme':'light','font_size':13})
    core=Core(tmp_path/'notice')
    task=cmd(core,'create',{'type':'task','title':'合成报告','data':{'due_date':'2030-01-08','due_time':'20:00'}})['result']['entity']
    cmd(core,'create_plan',{'date':'2030-01-08','blocks':[{'target_id':task['id']}]})
    job=notice_candidate(core,task)
    bridge=QueuedCoreBridge(core)
    before=core.query('state')
    dialog=ChangeDialog(bridge,job)
    dialog.show()
    def current():return core.query('get',id=task['id'])['entity']
    try:
        wait(app,lambda:bridge.pending==0)
        assert core.query('state')==before and task['id'] in core.query('assistant_activity')['changes'][0]['target_ids']
        if decision=='apply':
            from pathlib import Path
            app.processEvents()
            assert dialog.grab().save(str(Path(os.environ.get('PERSONAL_MANAGEMENT_CHECK_REPORT_DIR',str(tmp_path)))/'change-review.png'))
        text=dialog.detail.toPlainText()
        assert all(part in text for part in ('课程通知','20:00','18:00','2030-01-08'))
        if decision=='conflict':
            cmd(core,'update',{'id':task['id'],'version':task['version'],'patch':{'data':{'due_time':'16:00'}}})
        action=dialog.keep if decision=='keep' else dialog.confirm
        action.click()
        action.click()
        wait(app,lambda:bridge.pending==0)
        assert len(bridge.commands)==1
        if decision=='conflict':
            assert '16:00' in dialog.detail.toPlainText() and not dialog.confirm.isEnabled()
            assert current()['data']['due_time']=='16:00'
            return
        assert core.query('list',type='feedback')['total']==0
        assert core.query('assistant_activity')['awaiting_review']==0
        if decision=='keep':
            assert current()==task and core.query('job',id=job)['job']['status']=='cancelled'
            return
        assert current()['data']['due_time']=='18:00' and dialog.undo.isVisible()
        name,payload,options=bridge.commands[0]
        assert core.command(name,payload,**options)['replayed']
        if decision=='later':
            cmd(core,'update',{'id':task['id'],'version':current()['version'],'patch':{'data':{'due_time':'17:00'}}})
        dialog.undo.click()
        wait(app,lambda:bridge.pending==0)
        assert current()['data']['due_time']==('17:00' if decision=='later' else '20:00')
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
        apply_appearance(app,old)


def test_pending_change_timeout_reuses_original_decision(app):
    from management.gui_changes import ChangeDialog
    bridge=ControlledBridge()
    dialog=ChangeDialog(bridge,'suggestion')
    dialog.show()
    try:
        bridge.deliver('change_review',{'id':'suggestion','complete':True,'token':'proof','epoch':bridge.epoch,
            'revision':10,'items':[],'summary':'<b>Text only</b>','conflict':''})
        assert '<b>Text only</b>' in dialog.detail.toPlainText()
        dialog.confirm.click()
        bridge.commands[0]['error']({'code':'connection_lost','message':'待核对'})
        dialog.reject()
        assert dialog.isVisible() and dialog.retry.isVisible()
        dialog.retry.click()
        assert bridge.commands[0]['options']==bridge.commands[1]['options']
        assert bridge.commands[0]['payload']==bridge.commands[1]['payload']
        bridge.commands[1]['callback']({'result':{'decision':'apply'},'epoch':bridge.epoch,'revision':11})
        assert dialog.undo.isVisible()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_real_candidate_confirmation_and_same_scope_reopen_without_model(app,tmp_path):
    from management import conversations
    core=Core(tmp_path/'conversation-ui-core');cmd(core,'settings',{'settings':{'ai':{'enabled':True}}})
    bridge=QueuedCoreBridge(core);saved=[]
    dialog=AssistanceDialog(bridge,prompt='Create one synthetic task',scope={'kind':'daily_plan','date':'2030-01-07'},on_saved=saved.append)
    reopened=None
    try:
        wait(app,lambda:bridge.pending==0)
        dialog.start_job();wait(app,lambda:bridge.pending==0)
        job_id=dialog.active_job_id;assert job_id
        dialog.timer.stop();assert core.query('list',type='task')['total']==0
        result=proposal(job_id,title='Confirmed synthetic result')['result']
        with core.store.connect() as c:
            c.execute("UPDATE jobs SET status='awaiting_review',result=? WHERE id=?",(encode(result),job_id))
            job=dict(c.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone())
            conversations.complete_job(core,c,job,result)
        dialog.poll();wait(app,lambda:bridge.pending==0)
        assert 'Confirmed synthetic result' in assistant_text(dialog)
        assert core.query('list',type='task')['total']==0
        dialog.apply_result();wait(app,lambda:bridge.pending==0)
        assert len(saved)==1
        assert core.query('list',type='task')['items'][0]['title']=='Confirmed synthetic result'
        assert core.query('job',id=job_id)['job']['status']=='applied'
        dialog.close()
        reopened=AssistanceDialog(bridge,scope={'kind':'daily_plan','date':'2030-01-07'})
        wait(app,lambda:bridge.pending==0)
        assert 'Create one synthetic task' in assistant_text(reopened)
        assert 'Confirmed synthetic result' in assistant_text(reopened)
        assert len([c for c in bridge.commands if c[0]=='send_message'])==1
    finally:
        dialog.close()
        if reopened:reopened.close()


def test_habit_child_save_advances_only_its_own_reminder_snapshot(settings_dialog):
    dialog, bridge = settings_dialog
    bridge.deliver('review_preferences', preference(revision=10))
    dialog.daily_time.setTime(QTime(23, 15))
    dialog.saved({'epoch': 'synthetic-epoch', 'revision': 11})
    assert dialog.preferences_revision == 11
    assert dialog.daily_time.time().toString('HH:mm') == '23:15'
    dialog.saved({'epoch': 'synthetic-epoch', 'revision': 14})
    assert dialog.preferences_revision == 11
    dialog.save_review_times()
    assert bridge.commands[-1]['options']['expected_revision'] == 11


def test_standalone_habits_without_path_explains_assistant_settings(settings_dialog):
    dialog, bridge = settings_dialog
    assert dialog.data_dir is None
    assert dialog.habits.open_provider_settings() is None
    assert 'Codex 协助页' in dialog.habits.note.text()
