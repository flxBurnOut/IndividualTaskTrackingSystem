"""Storage filters, reversible removal and explicit cleanup previews."""
from pathlib import Path
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDialog,QFileDialog,QFormLayout,QHBoxLayout,QLabel,
    QLineEdit,QListWidget,QListWidgetItem,QMessageBox,QPushButton,QTabWidget,QVBoxLayout,QWidget)


BACKUP_STATUS = {
    'unconfigured': ('尚未关联备份', '请创建增量备份或选择已有快照，完成恢复演练后关联。'),
    'offline': ('备份介质离线', '请连接磁盘或网络位置，再刷新备份状态。'),
    'invalid_path': ('备份路径失效', '请检查快照目录。若已移动，请重新关联。'),
    'wrong_space': ('备份数据空间不符', '请选择本数据空间的快照重新关联。'),
    'busy': ('备份目录使用中', '等待操作结束后刷新，系统也会自动重查。'),
    'failed': ('备份核验失败', '请核对内容池和演练回执，重新执行恢复演练。'),
    'verified': ('已验证关联', '演练回执与快照清单匹配。清理时仍需逐件核验。'),
}


def overview_text(result):
    from datetime import datetime
    def stamp(value):
        try:
            date = datetime.fromisoformat(value) if isinstance(value,str) else datetime.fromtimestamp(value)
            return date.astimezone().strftime('%Y-%m-%d %H:%M')
        except (ValueError, TypeError, OverflowError, OSError):
            return '待核验'
    if not result:
        return '备份记录读取失败。原件覆盖和可释放空间待核验，请刷新重试。'
    status = result.get('health', 'verified' if result.get('rehearsal') else 'failed')
    lines = ['  ·  '.join(BACKUP_STATUS[status])]
    created = result.get('created_at')
    lines.append('最近创建回执  ' + (stamp(created) if created else '暂无本库记录'))
    proof = result.get('rehearsal')
    if proof:
        lines.append('最近恢复演练  ' + stamp(proof['verified_at']) + '  ·  备份时间 ' + stamp(proof['created_at']))
        lines.append('数据库  ' + ('演练所用备份之后有新操作，最近一次 ' + stamp(proof['newer_at'])
                                  if proof.get('newer_at') else '未发现演练所用备份之后的新操作（不计备份和演练）'))
    else:
        lines.append('最近恢复演练  ' + ('暂无回执' if result.get('state') == 'missing' else '回执或备份待核验') + '  ·  数据库更新待核验')
    for key, label in [('originals','已登记原件'), ('trash','回收站')]:
        row = result[key]
        coverage = f"覆盖 {row['covered']}/{row['count']} 份" if row['covered'] is not None else '覆盖待核验'
        lines.append(f"{label}  {row['count']} 份，{row['bytes']:,} 字节  ·  {coverage}")
    lines.append('以上按内容去重，与演练快照的清单比对。可释放空间待逐件预览。')
    upgrade = result.get('upgrade')
    info = '待核验' if not upgrade else f"{upgrade['count']} 份，保留最近 {upgrade['keep']} 份"
    if upgrade and upgrade.get('last'):
        info += '  ·  最近 ' + stamp(upgrade['last'])
    lines.append('升级快照（仅数据库）  ' + info)
    return '\n'.join(lines)


def button(label,callback):
    widget=QPushButton(label)
    widget.clicked.connect(callback)
    return widget


def choices(items):
    field=QComboBox()
    for title,value in items:field.addItem(title,value)
    return field


def fill(widget,rows):
    widget.clear()
    for row in rows:
        label=row.get('relative_path') or row['path']
        item=QListWidgetItem(f"{row.get('size',row.get('bytes',0))/1024**2:,.1f} MiB   {label}")
        item.setData(Qt.ItemDataRole.UserRole,row)
        widget.addItem(item)
    if widget.count():widget.setCurrentRow(0)


class StorageDialog(QDialog):
    def __init__(self,bridge,parent=None):
        super().__init__(parent)
        self.bridge=bridge
        self.setWindowTitle('存储与清理')
        self.resize(800,630)
        self.offset=0
        self.next_offset=None
        self.serial=0
        self.closed=False
        self.finished.connect(lambda _:setattr(self,'closed',True))
        self.snapshot=''
        outer=QVBoxLayout(self);tabs=QTabWidget();outer.addWidget(tabs,1)
        page=QWidget();panel=QVBoxLayout(page);tabs.addTab(page,'已登记资料与回收站')
        self.view=choices([('已登记资料',False),('回收站',True)])
        self.extension=QLineEdit();self.extension.setPlaceholderText('例如 .mp4')
        self.term=choices([('全部学期',None)]);self.course=choices([('全部课程',None)])
        self.course_state=choices([('全部结课状态',None),('已结课',True),('未结课',False)])
        self.readable=choices([('全部格式',None),('可解析',True),('不可解析',False)])
        self.duplicates=QCheckBox('重复内容');self.orphan=QCheckBox('无归属')
        form=QFormLayout();panel.addLayout(form);form.addRow('范围',self.view);form.addRow('扩展名',self.extension)
        courses=QHBoxLayout()
        for field in (self.term,self.course,self.course_state):courses.addWidget(field)
        form.addRow('课程',courses)
        filters=QHBoxLayout()
        for field in (self.readable,self.duplicates,self.orphan,button('筛选',self.search)):filters.addWidget(field)
        form.addRow('条件',filters)
        self.files=QListWidget();panel.addWidget(self.files,1)
        self.prev=button('上一页',lambda:self.load(max(0,self.offset-40)))
        self.follow=button('下一页',lambda:self.load(self.next_offset))
        self.count=QLabel();pager=QHBoxLayout();panel.addLayout(pager)
        self.refresh_file=button('刷新所选状态',self.refresh_selected)
        for field in (self.prev,self.follow,self.count,self.refresh_file):pager.addWidget(field)
        self.mode=choices([('移入回收站','trash'),('仅清理本地文件，保留记录','clear'),('转为外部路径引用','reference'),
                           ('从回收站恢复','restore'),('永久删除文件与记录','purge')])
        actions=QHBoxLayout();panel.addLayout(actions)
        for field in (self.mode,button('预览并处理',self.preview),button('选择已验证备份',self.choose_backup)):actions.addWidget(field)
        page=QWidget();panel=QVBoxLayout(page);tabs.addTab(page,'缓存与未登记文件')
        self.cache_note=QLabel();self.cache_note.setWordWrap(True);panel.addWidget(self.cache_note)
        actions=QHBoxLayout();panel.addLayout(actions)
        for label,slot in [('扫描本地存储',self.scan),('清理可重建缓存',self.clean_cache),('清理旧升级快照',self.clean_upgrades)]:
            actions.addWidget(button(label,slot))
        self.residual=QListWidget();panel.addWidget(self.residual,1)
        actions=QHBoxLayout();panel.addLayout(actions)
        for label,slot in [('打开位置',self.open_location),('选择文件补充导入',self.import_files),('删除所选残留',self.clean_selected)]:
            actions.addWidget(button(label,slot))
        self.status=QLabel();self.status.setWordWrap(True);outer.addWidget(self.status);outer.addWidget(button('关闭',self.accept))
        self.view.currentIndexChanged.connect(self.change_view)
        self.course_serial=0
        self.term.currentIndexChanged.connect(self.term_changed)
        def terms(result):
            if not self.closed:
                for row in result['items']:self.term.addItem(row['title'],row['id'])
        bridge.query('academic_terms',terms,self.error)
        self.term_changed()

    def term_changed(self):
        self.course_serial+=1
        serial=self.course_serial
        scope=self.term.currentData() or 'all'
        self.course.clear()
        self.course.addItem('全部课程',None)
        self.course.setEnabled(False)
        def page(offset):
            def loaded(result):
                if self.closed or serial!=self.course_serial:return
                for row in result['items']:self.course.addItem(row['title'],row['id'])
                following=result.get('next_offset')
                if following is not None and following>offset:
                    page(following)
                else:self.course.setEnabled(True)
            def failed(error):
                if not self.closed and serial==self.course_serial:
                    self.course.setEnabled(True)
                    self.error(error)
            self.bridge.query('list',loaded,failed,type='course',limit=100,offset=offset,term_scope=scope)
        page(0)
        self.search()

    def refresh_selected(self):
        item=self.files.currentItem()
        if not item or self.view.currentData():return
        row=item.data(Qt.ItemDataRole.UserRole)
        serial=self.serial
        def loaded(info):
            if self.closed or serial!=self.serial or self.files.currentItem()!=item:return
            label={'ok':'一致','missing':'原件缺失','modified':'已被外部修改'}[info['state']]
            self.status.setText(info['path']+' · '+label+('，可在原文件对账中处理。' if info['state']!='ok' else ''))
        self.bridge.query('original_status',loaded,self.error,id=row['entity_id'],force=True)

    def change_view(self):
        self.refresh_file.setEnabled(not self.view.currentData())
        self.mode.setCurrentIndex(3 if self.view.currentData() else 0)
        self.search()

    def choose_backup(self):
        path=QFileDialog.getExistingDirectory(self,'选择通过恢复演练的快照')
        if path:self.snapshot=path;self.status.setText('已选择快照 '+Path(path).name)

    def error(self,error):
        if not self.closed:self.status.setText(error.get('message',str(error)))

    def search(self):self.load(0)

    def load(self,offset):
        if offset is None:return
        self.serial+=1;serial=self.serial
        def loaded(result):
            if self.closed or serial!=self.serial:return
            self.offset=offset;self.next_offset=result['next_offset'];fill(self.files,result['items'])
            self.prev.setEnabled(bool(offset));self.follow.setEnabled(self.next_offset is not None)
            self.count.setText(f"共 {result['total']} 项，按文件大小降序")
        self.bridge.query('storage_files',loaded,self.error,offset=offset,limit=40,trash=self.view.currentData(),
            extension=self.extension.text(),term=self.term.currentData(),course=self.course.currentData(),
            closed=self.course_state.currentData(),readable=self.readable.currentData(),
            duplicates=self.duplicates.isChecked(),orphan=self.orphan.isChecked())

    def confirm(self,title,body,permanent=False,details=''):
        box=QMessageBox(self)
        box.setWindowTitle(title);box.setTextFormat(Qt.TextFormat.PlainText);box.setText(body)
        if details:box.setDetailedText(details)
        box.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if permanent:
            check=QCheckBox('确认永久删除并释放磁盘空间');box.setCheckBox(check)
            box.button(QMessageBox.StandardButton.Yes).setEnabled(False)
            check.toggled.connect(box.button(QMessageBox.StandardButton.Yes).setEnabled)
        return box.exec()==QMessageBox.StandardButton.Yes

    def preview(self):
        item=self.files.currentItem()
        if not item:return
        row=item.data(Qt.ItemDataRole.UserRole);mode=self.mode.currentData();label=self.mode.currentText()
        serial, snapshot = self.serial, self.snapshot
        args={'id':row['entity_id'],'version':row['version'],'mode':mode,'confirm':True}
        if self.snapshot:args['snapshot']=self.snapshot
        def loaded(info):
            if (self.closed or self.serial != serial or self.files.currentItem() != item
                    or self.snapshot != snapshot or self.mode.currentData() != mode):
                return
            if mode in ('clear','purge') and not info['backed_up']:
                self.status.setText('已停止清理。请选择覆盖这份原件且通过恢复演练的完整备份，或先移入回收站。')
                return
            links='\n'.join(r['title']+' · '+r['type'] for r in info['links'])
            coverage={True:'是', False:'否', None:'待核验'}[info['backed_up']]
            message=(f"{info['relative_path']}\n关联记录 {len(info['links'])} 项，其他内容引用 {info['other_records']} 项。\n"
                     f"演练清单覆盖此文件：{coverage}。")
            if mode in ('clear','purge'):
                estimate = info.get('releasable_bytes')
                message += f"\n预计可释放 {estimate:,} 字节。" if estimate is not None else "\n可释放空间待核验。"
                message += "\n保留业务记录，仅清理本地文件。" if mode=='clear' else "\n将永久删除文件和记录。"
            if mode=='reference':
                args['path']=QFileDialog.getOpenFileName(self,'选择内容一致的外部原文件')[0]
                if not args['path']:return
            if self.confirm(label,message,mode=='purge',links):
                args['permanent']=mode=='purge'
                args['preview_token']=info['preview_token']
                self.bridge.command('storage_file',args,self.saved,self.error)
        self.bridge.query('storage_file_preview',loaded,self.error,id=row['entity_id'],snapshot=self.snapshot or None)

    def saved(self,receipt):
        if self.closed:return
        result=receipt.get('file_cleanup') or receipt.get('result',receipt)
        self.status.setText(result.get('message') or f"已完成。释放 {result.get('released_bytes',result.get('removed_bytes',0)):,} 字节。")
        self.search();self.scan()

    def scan(self):
        def cache(info):
            if not self.closed:self.cache_note.setText(f"解析缓存 {info['chunks']['bytes']/1024**2:.1f} MiB，旧版派生文件 {info['derived']['bytes']/1024**2:.1f} MiB。")
        def residual(result):
            if not self.closed:fill(self.residual,result['items'])
        self.bridge.query('storage_cache',cache,self.error);self.bridge.query('storage_residuals',residual,self.error)

    def clean_cache(self):
        def loaded(info):
            if not self.closed and self.confirm('清理可重建缓存',f"清理 {info['chunks']['objects']} 个缓存内容及 {info['derived']['objects']} 个旧版派生内容？再次读取资料时会重新解析。"):
                self.bridge.command('clear_material_cache',{'confirm':True},self.saved,self.error)
        self.bridge.query('storage_cache',loaded,self.error)

    def clean_upgrades(self):
        def loaded(info):
            if not self.closed and self.confirm('清理旧升级快照',f"保留最近 {info['keep']} 份，清理较旧的 {info['count']} 份已完成快照？"):
                self.bridge.command('clean_residual',{'category':'upgrade','confirm':True},self.saved,self.error)
        self.bridge.query('upgrade_cleanup_preview',loaded,self.error)

    def selected(self):
        item=self.residual.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def open_location(self):
        row=self.selected()
        if row:
            path=Path(row['path']);QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent)))

    def import_files(self):
        from .gui_sources import AddSourceDialog
        row=self.selected()
        if not row:return
        path=Path(row['path'])
        paths=QFileDialog.getOpenFileNames(self,'选择要补充导入的文件',str(path))[0] if path.is_dir() else [str(path)]
        if paths:AddSourceDialog(self.bridge,parent=self,paths=paths).exec();self.scan()

    def clean_selected(self):
        row=self.selected()
        if row and self.confirm('删除已核对的残留',f"{row['path']}\n{row['files']} 个文件，{row['bytes']:,} 字节。",True):
            self.bridge.command('clean_residual',{k:row[k] for k in ('name','category','fingerprint')}|
                                {'confirm':True,'snapshot':self.snapshot or None},self.saved,self.error)
