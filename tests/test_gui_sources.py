"""Source capture, bounded attachment replacement and persistent composer checks."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage,QColor
from PySide6.QtWidgets import QApplication,QDialog
from management.gui_assistant import AssistanceDialog
from management.gui_sources import AddSourceDialog,SourcePickerDialog,SourceContentDialog,extraction_label
from gui_test_support import ControlledBridge, QueuedCoreBridge, wait
from test_ux_workflows import Core, cmd, ready_conversation, conversation_result

from gui_test_support import app


def choose_destination(bridge,dialog,subdir=''):
    bridge.deliver('library_destinations',{'owner_id':dialog.owner_id,'path':'D:/Synthetic originals',
        'root_relative_path':'课程/Synthetic','items':[{'subdir':subdir,'label':subdir or '根目录'}],
        'total':1,'next_offset':None,'requires_choice':bool(subdir)})
    dialog.destination.combo.setCurrentIndex(dialog.destination.combo.findData(subdir))


def test_unsupported_reference_and_storage_filters(app,tmp_path,monkeypatch):
    from management.gui_storage import StorageDialog
    from PySide6.QtWidgets import QInputDialog
    media=tmp_path/'test.mp4';media.write_bytes(b'synthetic')
    bridge=ControlledBridge();capture=AddSourceDialog(bridge,paths=[str(media)])
    monkeypatch.setattr(QInputDialog,'getItem',lambda *a:('仅保存原路径引用',True))
    try:
        choose_destination(bridge,capture)
        capture.save()
        assert bridge.commands[-1]['name']=='attach_local_file' and bridge.commands[-1]['payload']['path']==str(media)
        bridge.commands[-1]['callback']({'result':{'entity':{'id':'ref','title':'video'}}})
    finally:
        capture.pending=False;capture.close()
    bridge=ControlledBridge();dialog=StorageDialog(bridge)
    try:
        bridge.deliver('academic_terms',{'items':[]});bridge.deliver('list',{'items':[]})
        bridge.deliver('storage_files',{'items':[],'total':0,'next_offset':None})
        dialog.extension.setText('.mp4');dialog.search()
        result=bridge.take('storage_files')
        assert result['params']['extension']=='.mp4'
        result['callback']({'items':[{'entity_id':'a','version':1,'size':90,'relative_path':'videos/test.mp4'}],'total':1,'next_offset':None})
        assert dialog.files.count()==1 and 'test.mp4' in dialog.files.item(0).text()
        dialog.refresh_file.click()
        query=bridge.take('original_status')
        assert query['params']=={'id':'a','force':True}
        query['callback']({'state':'ok','path':'videos/test.mp4'})
        assert '一致' in dialog.status.text()
        confirmations=[]
        monkeypatch.setattr(dialog,'confirm',lambda *args:confirmations.append(args))
        dialog.preview()
        dialog.mode.setCurrentIndex(dialog.mode.findData('clear'))
        bridge.deliver('storage_file_preview',{})
        assert confirmations==[]
        dialog.preview()
        bridge.deliver('storage_file_preview',{'backed_up':False})
        assert '已停止清理' in dialog.status.text() and confirmations==[]
        dialog.preview()
        bridge.deliver('storage_file_preview',{'backed_up':True,'relative_path':'videos/test.mp4',
                       'links':[],'other_records':0,'releasable_bytes':90})
        assert '90 字节' in confirmations[0][1] and not bridge.commands
    finally:dialog.close()


def test_notice_email_and_url_payloads_keep_owner_and_original_text(app):
    bridge=ControlledBridge();dialog=AddSourceDialog(bridge,'course-a')
    try:
        choose_destination(bridge,dialog,'通知')
        dialog.tabs.setCurrentIndex(1);dialog.text_kind.setCurrentIndex(1);dialog.text.setPlainText('From: synthetic\nExam date pending');dialog.title.setText('Course mail')
        assert dialog.build_payloads()==[{'owner_id':'course-a','library_subdir':'通知','kind':'email','text':'From: synthetic\nExam date pending','title':'Course mail'}]
        dialog.tabs.setCurrentIndex(3);dialog.url.setText('file:///C:/private')
        with pytest.raises(ValueError):dialog.build_payloads()
        dialog.url.setText('https://example.org/course')
        assert dialog.build_payloads()[0]['kind']=='web' and dialog.build_payloads()[0]['library_subdir']=='通知'
    finally:dialog.close()

def test_clipboard_is_only_read_on_click_and_png_survives_uncertain_save(app):
    bridge=ControlledBridge();image=QImage(32,24,QImage.Format.Format_RGB32);image.fill(QColor('green'));old=app.clipboard().image();app.clipboard().setImage(image)
    dialog=AddSourceDialog(bridge)
    try:
        choose_destination(bridge,dialog,'截图')
        assert dialog.temp_path is None
        dialog.tabs.setCurrentIndex(2);dialog.paste_image();path=Path(dialog.temp_path);assert path.exists()
        dialog.save();assert bridge.commands[0]['payload']['kind']=='image'
        bridge.commands[0]['error']({'code':'connection_lost','message':'Checking receipt'})
        assert path.exists() and not dialog.tabs.isEnabled() and not dialog.destination.isEnabled()
        dialog.save();assert bridge.commands[-1]['payload']==bridge.commands[0]['payload']
        assert bridge.commands[-1]['options']==bridge.commands[0]['options']
        assert bridge.commands[-1]['payload']['library_subdir']=='截图'
        bridge.commands[-1]['callback']({'result':{'entity':{'id':'image-source','title':'Screenshot'}}})
        assert not path.exists() and dialog.completed and '归档位置尚未确认' in dialog.locations.toPlainText()
        dialog.save();assert dialog.result()==QDialog.DialogCode.Accepted
    finally:
        app.clipboard().setImage(old);dialog.pending=False;dialog.uncertain=False;dialog.close()

def test_mixed_file_batch_infers_email_and_retains_success_on_later_failure(app,tmp_path):
    bridge=ControlledBridge();a=tmp_path/'one.txt';b=tmp_path/'two.eml';a.write_text('one');b.write_text('Subject: two')
    saved=[];dialog=AddSourceDialog(bridge,'owner',on_saved=saved.append,paths=[str(a),str(b)])
    try:
        choose_destination(bridge,dialog,'课件')
        dialog.save();assert bridge.commands[0]['payload']['kind']=='file'
        bridge.commands[0]['callback']({'result':{'entity':{'id':'one'},'library':{'path':'D:/Synthetic originals/课件/one.txt','exists':True}}})
        assert bridge.commands[-1]['payload']['kind']=='email'
        bridge.commands[-1]['error']({'code':'source_error','message':'Retry second file'})
        assert len(saved)==1 and dialog.files.count()==1
        dialog.save();assert bridge.commands[-1]['payload']['path']==str(b)
        assert bridge.commands[-1]['payload']['library_subdir']=='课件'
        assert '课件/one.txt' in dialog.locations.toPlainText()
    finally:
        dialog.pending=False;dialog.close()

def test_attachment_omission_reuses_but_removal_explicitly_clears(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge,prompt='Continue')
    try:
        bridge.deliver('settings',{'settings':{'ai':{'enabled':True}}})
        result=conversation_result();result['conversation'].update(source_ids=['source-a'],sources=[{'id':'source-a','title':'Saved notice'}]);result['messages']=[]
        bridge.deliver('conversation',result)
        dialog.start_job();assert 'source_ids' not in bridge.commands[-1]['payload']
        bridge.commands[-1]['error']({'code':'input','message':'Synthetic controlled rejection'})
        dialog.remove_source('source-a');dialog.start_job();assert bridge.commands[-1]['payload']['source_ids']==[]
    finally:dialog.close()

def test_explicit_organize_sources_replace_history_and_send_once_after_ready(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge,prompt='Organize',source_ids=['new-a'],auto_send=True)
    try:
        bridge.deliver('settings',{'settings':{'ai':{'enabled':True}}});assert not bridge.commands
        result=conversation_result();result['conversation']['source_ids']=['old-a'];result['messages']=[]
        bridge.deliver('conversation',result)
        assert len(bridge.commands)==1 and bridge.commands[0]['payload']['source_ids']==['new-a']
        bridge.commands[0]['callback']({'result':{'job':{'id':'active'}}})
        bridge.deliver('conversation',conversation_result(active='active'))
        dialog.maybe_auto_send();assert len(bridge.commands)==1
        assert dialog.send.text()=='停止';dialog.send.click();assert bridge.commands[-1]['name']=='cancel_job'
    finally:dialog.close()

def test_too_many_explicit_sources_are_not_silently_truncated(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge,prompt='Organize',source_ids=[str(i) for i in range(13)])
    try:
        ready_conversation(dialog,bridge);dialog.start_job();assert bridge.commands
        assert len(dialog.selected_ids)==13
        assert len(bridge.commands[-1]['payload']['source_ids'])==13
    finally:dialog.close()

def test_picker_preserves_selection_over_source_pages(app):
    bridge=ControlledBridge();dialog=SourcePickerDialog(bridge,'course-a',selected=[{'id':'prior','title':'Prior source'}])
    try:
        bridge.deliver('sources',{'items':[{'id':'one','title':'One','data':{'extraction':{'status':'partial'}}}],'next_offset':30})
        dialog.items.item(0).setCheckState(Qt.CheckState.Checked);dialog.load()
        bridge.deliver('sources',{'items':[{'id':'two','title':'Two'}],'next_offset':None})
        assert set(dialog.selected)=={'prior','one'} and dialog.items.count()==2
    finally:dialog.close()

def test_real_saved_notice_content_and_source_kind_roundtrip(app,tmp_path):
    core=Core(tmp_path/'source-ui');course=cmd(core,'create',{'type':'course','title':'Synthetic course','data':{}})['result']['entity'];bridge=QueuedCoreBridge(core)
    dialog=AddSourceDialog(bridge,course['id']);viewer=None
    try:
        wait(app,lambda:bridge.pending==0);dialog.destination.combo.setCurrentIndex(dialog.destination.combo.findData(''))
        dialog.tabs.setCurrentIndex(1);dialog.text.setPlainText('Synthetic announcement: deadline remains unknown.');dialog.save();wait(app,lambda:bridge.pending==0)
        assert dialog.completed and dialog.save_button.text()=='完成'
        source=core.query('sources',owner_id=course['id'])['items'][0]
        assert source['data']['managed_copy'] and source['data']['source_kind']=='notice'
        assert str(core.root/'原文件') in dialog.locations.toPlainText()
        assert '待核对' in extraction_label(source)
        viewer=SourceContentDialog(bridge,source);wait(app,lambda:bridge.pending==0)
        assert 'deadline remains unknown' in viewer.output.toPlainText()
    finally:
        dialog.close()
        if viewer:viewer.close()


def test_import_requires_explicit_destination_and_preserves_location_conflict(app,tmp_path):
    source=tmp_path/'lesson.txt';source.write_text('Synthetic lesson')
    bridge=ControlledBridge();dialog=AddSourceDialog(bridge,'course-a',paths=[str(source)])
    try:
        bridge.deliver('library_destinations',{'path':'D:/Synthetic','items':[{'subdir':'课件','label':'课件'}],
            'total':1,'next_offset':None,'requires_choice':True})
        dialog.save();assert not bridge.commands and '请选择具体文件夹' in dialog.status.text()
        dialog.destination.combo.setEditText('课件/补充资料');dialog.save()
        assert bridge.commands[-1]['payload']['library_subdir']=='课件/补充资料'
        bridge.commands[-1]['error']({'code':'library_location_conflict','message':'资料已有归档位置',
            'details':{'entity_id':'existing-source','current_relative_path':'课程/Synthetic/课件/lesson.txt'}})
        assert not dialog.completed and not dialog.saved_sources
        assert '课程/Synthetic/课件/lesson.txt' in dialog.status.text() and '移动原件' in dialog.status.text()
    finally:dialog.close()


@pytest.mark.parametrize('first_error',['connection_lost','operation_pending','connection_error',
    'protocol_error','response_limit','internal_error','storage_error'])
def test_unknown_import_preserves_identity_after_later_failures_and_blocks_close(app,first_error):
    bridge=ControlledBridge();saved=[];dialog=AddSourceDialog(bridge,'original-owner',on_saved=saved.append)
    dialog.show()
    try:
        choose_destination(bridge,dialog,'通知');dialog.tabs.setCurrentIndex(1);dialog.text.setPlainText('Original synthetic notice')
        dialog.save();original=bridge.commands[-1]
        original['error']({'code':first_error,'message':'Initial result unknown'})
        assert dialog.uncertain and dialog.command_options==original['options']
        assert not dialog.close() and dialog.isVisible()
        dialog.reject();assert dialog.isVisible() and '不能关闭' in dialog.status.text()
        # Later view/data-space changes must not become a new request while the
        # previous write is still unresolved, even after a definite later error.
        dialog.owner_id='changed-owner';dialog.epoch='changed-epoch';bridge.epoch='changed-epoch';bridge.revision=99
        dialog.destination.combo.setEditText('Changed folder');dialog.text.setPlainText('Changed text')
        for code in ('unauthorized','revision_conflict','epoch_conflict','service_version_mismatch'):
            dialog.save();retry=bridge.commands[-1]
            assert retry['payload']==original['payload'] and retry['options']==original['options']
            retry['error']({'code':code,'message':'Later failure'})
            assert dialog.uncertain and not dialog.tabs.isEnabled() and not dialog.destination.isEnabled()
            assert not dialog.close() and not saved
        dialog.save();bridge.commands[-1]['callback']({'result':{'entity':{'id':'saved-source','title':'Original synthetic notice'},
            'library':{'path':'D:/Synthetic originals/通知/notice.txt','exists':True}}})
        assert dialog.completed and not dialog.uncertain and len(saved)==1
        dialog.save();assert dialog.result()==QDialog.DialogCode.Accepted
    finally:
        dialog.pending=False;dialog.uncertain=False;dialog.close()


def test_history_window_is_bounded_and_old_pages_remain_reachable(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge)
    try:
        ready_conversation(dialog,bridge)
        for batch in range(5):
            dialog.poll()
            messages=[{'id':str(i),'seq':i,'role':'user','text':'Synthetic '+str(i),'proposal_state':'none'} for i in range(batch*50+1,batch*50+51)]
            bridge.deliver('conversation',{'conversation':None,'messages':messages,'has_more':True,'next_before':messages[0]['seq']})
        assert len(dialog.messages)==200
        dialog.poll(before=51)
        old=[{'id':str(i),'seq':i,'role':'user','text':'Old '+str(i)} for i in range(1,51)]
        bridge.deliver('conversation',{'conversation':None,'messages':old,'has_more':False})
        assert len(dialog.messages)==200 and dialog.showing_older and '1' in dialog.messages
        dialog.poll();bridge.deliver('conversation',{'conversation':None,'messages':[{'id':'new','seq':251,'role':'user','text':'New latest'}],'has_more':True,'next_before':251})
        assert 'new' not in dialog.messages and '1' in dialog.messages
        dialog.return_latest();bridge.deliver('conversation',{'conversation':None,'messages':[{'id':'new','seq':251,'role':'user','text':'New latest'}],'has_more':True,'next_before':251})
        assert list(dialog.messages)==['new'] and not dialog.showing_older
    finally:dialog.close()


def test_candidate_does_not_repeat_unknowns_already_in_assistant_reply(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge)
    try:
        dialog.job_id='candidate';dialog.messages={'reply':{'id':'reply','role':'assistant','job_id':'candidate','text':'待确认：考试日期未公布。'}}
        dialog.full_job={'result':{'unknowns':['考试日期未公布。','地点待确认。'],'actions':[]}}
        text=dialog.proposal_text();assert '考试日期未公布' not in text and '地点待确认' in text
    finally:dialog.close()


def test_recurring_candidate_preview_uses_reviewable_chinese_fields(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge)
    try:
        payload={'anchor_id':'internal-anchor-id','title':'课前练习','content':'完成章节练习','completion_gate':'完成三题并核对','estimated_minutes':None,'days_before':2,'enabled':False,'effective_from':'2030-01-07','effective_until':None,'source_text':'课程通知第2页'}
        dialog.full_job={'result':{'actions':[{'command':'set_recurring_rule','payload':payload,'reason':'依据用户明确要求'}]}}
        text=dialog.proposal_text()
        for phrase in ('固定准备事项 · 课前练习','提前出现：2 天','任务内容：完成章节练习','完成条件：完成三题并核对','预计用时：未知','生效起始：2030-01-07','生效结束：不额外限制','启用状态：停用','来源：课程通知第2页'):
            assert phrase in text
        for raw in ('anchor_id','internal-anchor-id','days_before','completion_gate','estimated_minutes','effective_until','source_text'):
            assert raw not in text
        assert bridge.commands==[]
    finally:dialog.close()


def test_recurring_candidate_update_does_not_invent_omitted_existing_settings(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge)
    try:
        dialog.full_job={'result':{'actions':[{'command':'set_recurring_rule','payload':{'id':'existing','version':2,'anchor_id':'anchor','content':'修订任务内容','days_before':0,'estimated_minutes':0,'source_text':'确认消息'}}]}}
        text=dialog.proposal_text()
        assert '提前出现：安排当天' in text and '预计用时：0 分钟' in text
        assert '完成条件：保持原设置' in text and '启用状态：保持原设置' in text
        assert '生效起始：保持原设置' in text
    finally:dialog.close()


def test_confirmed_unbound_reset_is_limited_to_the_displayed_job(app,monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    bridge = ControlledBridge()
    dialog = AssistanceDialog(bridge)
    try:
        bridge.deliver('settings',{'settings':{'ai':{'enabled':True}}})
        result = conversation_result()
        result['conversation'].update(version=3,reset_delivery_job_id='lost-creation')
        result['latest_progress']={'job_id':'lost-creation','status':'failed'}
        bridge.deliver('conversation',result)
        assert not dialog.reset_delivery_button.isHidden()
        monkeypatch.setattr(QMessageBox,'question',lambda *_:QMessageBox.StandardButton.No)
        dialog.reset_delivery_button.click()
        assert bridge.commands==[]
        monkeypatch.setattr(QMessageBox,'question',lambda *_:QMessageBox.StandardButton.Yes)
        dialog.reset_delivery_button.click()
        assert bridge.commands[-1]['name']=='reset_conversation_delivery'
        assert bridge.commands[-1]['payload']=={'conversation_id':'conversation-a','version':3,
                                               'job_id':'lost-creation','confirm':True}
        bridge.commands[-1]['callback']({})
        assert not dialog.mutating
    finally:
        dialog.close()


def test_notes_shortcut_does_not_lock_later_discussion_into_skill(app):
    bridge=ControlledBridge();dialog=AssistanceDialog(bridge,intent='course_notes')
    try:
        ready_conversation(dialog,bridge);dialog.prompt.setPlainText('这是课件，整理笔记');dialog.start_job()
        assert bridge.commands[-1]['payload']['skill_id']=='course-notes'
        bridge.commands[-1]['callback']({'result':{'job':{'id':'notes-job'}}})
        bridge.deliver('conversation',conversation_result())
        dialog.prompt.setPlainText('现在请登记我落下的课程');dialog.start_job()
        assert 'skill_id' not in bridge.commands[-1]['payload']
        assert bridge.commands[-1]['payload']['text']=='现在请登记我落下的课程'
    finally:dialog.close()


def test_bound_note_uses_one_full_markdown_preview_after_paging(app, monkeypatch):
    import json
    from management.gui_workspace import NoteReader
    bridge=ControlledBridge()
    dialog=AssistanceDialog(bridge,intent='course_notes',note_id='original-note',
                            scope={'kind':'course','entity_id':'selected-course'})
    try:
        ready_conversation(dialog,bridge)
        dialog.prompt.setPlainText('只改 Topic 3')
        dialog.start_job()
        assert bridge.commands[-1]['payload']['note_id']=='original-note'
        bridge.commands[-1]['callback']({'result':{'job':{'id':'notes-job'}}})
        bridge.deliver('conversation',conversation_result('notes-job',text='只改了 Topic 3。'))
        bridge.deliver('job',{'job':{'id':'notes-job','status':'awaiting_review',
            'input':{'note_workflow':{'target':{'id':'original-note','title':'位移笔记'}}},
            'result':{'summary':'只改了 Topic 3。','actions':[{'large_candidate':True}],
                      'actions_total':1,'action_reader':{'operation_id':'synthetic-op'}}}},id='notes-job')
        assert not dialog.all_changes.isHidden() and dialog.all_changes.text()=='查看完整笔记'
        assert '查看完整笔记' in dialog.proposal_text()
        content='# Topic 3\n\n'+('正文保留关键推导。\n\n'*5000)+'最终一行。'
        received=[]
        real=NoteReader.set_note_text
        def capture(self,text,fmt=None):
            received.append(text)
            real(self,text,fmt)
        monkeypatch.setattr(NoteReader,'set_note_text',capture)
        dialog.show_all_changes()
        payload=json.dumps({'command':'update','payload':{'id':'original-note','version':1,
                    'patch':{'data':{'content':content,'source_text':'位移讲义 p. 2'}}},'reason':'指定修订'},ensure_ascii=False)
        split=10000
        assert received==[]
        bridge.deliver('candidate_actions',{'json_fragment':payload[:split],'next_offset':split,'next_after':0},
                       offset=0)
        assert received==[]
        bridge.deliver('candidate_actions',{'json_fragment':payload[split:],'next_offset':None,'next_after':None},
                       offset=split)
        assert received==[content]
        reader=dialog.dialogs[-1].findChild(NoteReader)
        assert '最终一行。' in reader.toPlainText() and '位移讲义' not in reader.toPlainText()
        assert [call['name'] for call in bridge.commands]==['send_message']
    finally:
        # The test does not show the parent dialog. Explicitly close the preview
        # so its visible Qt window cannot affect later shutdown-guard tests.
        for preview in list(dialog.dialogs):
            preview.close()
        dialog.close()
        app.processEvents()

def test_storage_reload_all_course_pages_for_term_and_ignore_late_page(app):
    from management.gui_storage import StorageDialog
    bridge=ControlledBridge()
    dialog=StorageDialog(bridge)
    try:
        bridge.deliver('academic_terms',{'items':[{'title':'First','id':'old'},{'title':'Current','id':'now'}]})
        stale=bridge.take('list')
        assert stale['params']['term_scope']=='all'
        dialog.term.setCurrentIndex(1)
        query=bridge.take('list')
        assert query['params']['term_scope']=='old'
        query['callback']({'items':[{'title':'A','id':'a'}],'next_offset':1})
        second=bridge.take('list')
        assert second['params']['offset']==1 and second['params']['term_scope']=='old'
        second['callback']({'items':[{'title':'B','id':'b'}],'next_offset':None})
        stale['callback']({'items':[{'title':'X','id':'x'}]})
        assert dialog.course.isEnabled() and [dialog.course.itemData(i) for i in range(3)]==[None,'a','b']
        assert dialog.course.count()==3
        dialog.course.setCurrentIndex(2)
        dialog.term.setCurrentIndex(2)
        assert dialog.course.count()==1 and dialog.course.currentData() is None
        assert bridge.take('list')['params']['term_scope']=='now'
    finally:dialog.close()
