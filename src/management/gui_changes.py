"""Read-only comparison until the user selects a version-bound decision."""
from html import escape
from PySide6.QtWidgets import QDialog, QTextBrowser, QVBoxLayout
from .gui_layout import ActionRow, ReadingLabel
from .gui_workspace_widgets import make_button
from .gui_write_state import ReceiptWrite
from .schemas import STATUSES


def show(value):
    if isinstance(value,list):
        return '<br>'.join(show(x) for x in value) or '无'
    if isinstance(value,dict):
        return ' · '.join(f'{escape(str(k))} {show(v)}' for k,v in value.items())
    return escape(str(value if value not in (None,'') else '未填写')).replace('\n','<br>')


def comparison(value):
    lines=['<h3>'+show(value['summary'])+'</h3>']
    for item in value['items']:
        lines.append('<h3>'+show(item['title'])+'</h3>')
        lines.append('<table width="100%" cellspacing="6"><tr><th>项目</th><th>当前值</th><th>建议值</th></tr>')
        for field in item['changes']:
            def format_value(k):
                v=field[k]
                return show(STATUSES.get(v,v) if field['field']=='status' and isinstance(v,str) else v)
            lines.append('<tr><td>'+show(field['label'])+'</td><td>'+format_value('current')+
                         '</td><td><b>'+format_value('proposed')+'</b></td></tr>')
        lines.append('</table>')
        dates='、'.join(row['date'] for row in item['plans'])
        lines.append('<p>涉及计划　'+show(dates or '尚未排入计划')+'。保留原计划、完成和提交记录。</p>')
        if item['reason']:lines.append('<p>变更理由　'+show(item['reason'])+'</p>')
    lines.append('<p>来源　'+show(value.get('sources') or '未附独立来源')+'</p>')
    if value.get('unknowns'):lines.append('<p>待确认　'+show(value['unknowns'])+'</p>')
    return ''.join(lines)


class ChangeDialog(QDialog):
    def __init__(self,bridge,identifier,parent=None,*,on_saved=None,on_jobs=None):
        super().__init__(parent)
        self.bridge=bridge
        self.identifier=identifier
        self.on_saved=on_saved
        self.on_jobs=on_jobs
        self.write=ReceiptWrite(bridge)
        self.closed=False
        self.generation=0
        self.value=None
        self.receipt=None
        self.finished.connect(self.finish)
        self.setWindowTitle('核对助手建议')
        self.resize(690,520)
        layout=QVBoxLayout(self)
        self.message=ReadingLabel('正在核对最新记录…','SectionHeading')
        layout.addWidget(self.message)
        self.detail=QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.setOpenExternalLinks(False)
        layout.addWidget(self.detail,1)
        buttons=ActionRow()
        self.confirm=make_button('确认变更',lambda:self.decide('apply'),True)
        self.keep=make_button('保留原值',lambda:self.decide('keep'))
        self.reload=make_button('刷新对比',self.load)
        self.undo=make_button('撤销本次变更',self.revert)
        self.jobs=make_button('查看处理记录',lambda:(self.accept(),on_jobs and on_jobs()))
        self.retry=make_button('核对上次结果',self.send)
        self.dismiss=make_button('关闭',self.reject)
        for button in (self.confirm,self.keep,self.reload,self.undo,self.jobs,self.retry,self.dismiss):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        layout.addWidget(buttons)
        self.load()

    def finish(self,*_):
        self.closed=True
        self.generation+=1

    def buttons(self):
        busy=bool(self.write.request)
        available=bool(self.value and self.value.get('complete') and not self.receipt)
        self.keep.setVisible(available and not busy)
        self.confirm.setVisible(available and not busy)
        self.confirm.setEnabled(available and not self.value.get('conflict'))
        self.reload.setVisible(not busy and not self.receipt)
        self.dismiss.setEnabled(not busy)
        self.jobs.setVisible(bool(self.on_jobs and self.value and not self.value.get('complete') and not busy))
        self.retry.setVisible(busy and not self.write.busy)
        self.undo.setVisible(bool(self.receipt and self.receipt['result'].get('decision')=='apply' and not busy))

    def load(self,*_,problem=''):
        if self.closed or self.write.request or self.receipt:return
        self.value=None
        self.generation+=1
        generation=self.generation
        self.buttons()
        def loaded(value):
            if self.closed or generation!=self.generation:return
            self.value=value
            count=len(value['items'])
            self.detail.setHtml(comparison(value))
            self.message.setText(problem or value.get('conflict') or value.get('message') or
                                 f'共 {count} 项变更，将一起处理')
            self.buttons()
        def failed(error):
            if self.closed or generation!=self.generation:return
            self.message.setText(error['message'])
            self.detail.clear()
        self.bridge.query('change_review',loaded,failed,id=self.identifier)

    def decide(self,decision):
        if self.closed or not self.value or self.receipt or self.write.request:return
        if not self.value.get('complete') or decision=='apply' and self.value['conflict']:return
        self.write.begin('review_change',{'id':self.identifier,'decision':decision,'token':self.value['token']},self.value)
        self.send()

    def revert(self):
        if self.closed or not self.receipt or self.write.request or self.receipt['result'].get('decision')!='apply':return
        self.write.begin('undo',{'request_id':self.receipt['request_id']},self.receipt)
        self.send()

    def send(self):
        if self.closed or not self.write.request or self.write.busy:return
        self.message.setText('正在核对操作回执…')
        def saved(receipt):
            self.receipt=receipt
            decision=receipt['result'].get('decision')
            self.message.setText({'apply':'已确认并保存变更','keep':'已保留原值，未改动事项'}.get(decision,'已撤销本次变更'))
            self.buttons()
            if self.on_saved:self.on_saved(receipt)
        def failed(error):
            if self.write.request:self.message.setText('结果待核对。'+error['message'])
            elif not self.receipt:self.load(problem=error['message'])
            else:
                self.message.setText('未撤销。'+error['message'])
                self.undo.setEnabled(False)
            self.buttons()
        self.write.send(saved,failed)
        self.buttons()

    def reject(self):
        if not self.write.request:super().reject()
