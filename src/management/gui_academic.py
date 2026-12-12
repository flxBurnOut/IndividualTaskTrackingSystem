"""Semester preparation, closure preview and link browsing."""
from PySide6.QtCore import Qt
from shiboken6 import isValid
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QInputDialog,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QTabWidget, QVBoxLayout, QWidget)

from .gui_forms import EntityPicker


def button(text, callback):
    result=QPushButton(text)
    result.clicked.connect(callback)
    return result


class AcademicDialog(QDialog):
    def __init__(self,bridge,parent,on_changed):
        super().__init__(parent)
        self.bridge,self.on_changed=bridge,on_changed
        self.setWindowTitle('学期管理')
        self.resize(660,660)
        self.generation=0
        self.ready_revision=None
        self.kept_ids = set()
        self.last_switch=None
        self.saving=False
        self.closed=False
        self.finished.connect(lambda *_:setattr(self,'closed',True))
        panel=QVBoxLayout(self)
        self.current=QLabel()
        panel.addWidget(self.current)
        tabs=QTabWidget()
        panel.addWidget(tabs,1)
        setup=QWidget()
        form=QFormLayout(setup)
        self.period = QComboBox()
        self.period.currentIndexChanged.connect(self.edit_period)
        form.addRow('新建或编辑', self.period)
        self.title=QLineEdit()
        self.start=QLineEdit()
        self.end=QLineEdit()
        for widget in (self.start,self.end):widget.setPlaceholderText('YYYY-MM-DD，可留空')
        form.addRow('学期名称',self.title)
        form.addRow('学期开始日',self.start)
        form.addRow('学期结束日',self.end)
        self.save_period = button('建立学期', self.create)
        self.delete_period = button('删除空学期', self.remove_period)
        self.delete_period.setEnabled(False)
        form.addRow(self.save_period, self.delete_period)
        self.assign_to=QComboBox()
        form.addRow('课程或课表归属',self.assign_to)
        form.addRow(button('选择已有课程或课表并归入此学期',self.assign))
        tabs.addTab(setup,'准备学期')
        switch=QWidget()
        layout=QVBoxLayout(switch)
        choices=QFormLayout()
        self.source,self.target=QComboBox(),QComboBox()
        choices.addRow('要结课的学期',self.source)
        choices.addRow('切换后显示的学期',self.target)
        layout.addLayout(choices)
        self.courses=QListWidget()
        self.courses.setMaximumHeight(145)
        layout.addWidget(QLabel('本次结课的课程'))
        layout.addWidget(self.courses)
        self.info=QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.keep=QListWidget()
        self.keep.itemChanged.connect(self.keep_changed)
        layout.addWidget(QLabel('勾选仍需提醒的事项，其余旧待办留在课程历史'))
        layout.addWidget(self.keep,1)
        self.more=button('载入更多待办',self.next_page)
        layout.addWidget(self.more)
        row=QHBoxLayout()
        row.addWidget(button('刷新预览',self.preview))
        self.apply=button('确认本次切换',self.commit)
        row.addWidget(self.apply)
        self.undo=button('撤销最近一次切换',self.revert)
        row.addWidget(self.undo)
        layout.addLayout(row)
        tabs.addTab(switch,'结课与切换')
        self.message=QLabel()
        self.message.setWordWrap(True)
        panel.addWidget(self.message)
        panel.addWidget(button('关闭',self.close))
        self.source.currentIndexChanged.connect(self.load_courses)
        self.target.currentIndexChanged.connect(self.preview)
        self.courses.itemChanged.connect(self.preview)
        self.reload()

    def error(self,error):
        if self.closed:return
        self.saving=False
        self.message.setText(str(error.get('message',error)))
        self.ready_revision=None
        self.apply.setEnabled(False)

    def reload(self):
        self.bridge.query('academic_terms',self.loaded,self.error)

    def loaded(self,result):
        if self.closed:return
        self.period_revision, self.period_epoch = result['revision'], result['epoch']
        self.periods = {row['id']:row for row in result['items']}
        self.period.blockSignals(True)
        self.period.clear()
        self.period.addItem('新建学期', None)
        for row in result['items']:
            self.period.addItem(row['title'], row['id'])
        self.period.blockSignals(False)
        self.edit_period()
        self.last_switch=result['last_switch_id']
        self.undo.setEnabled(bool(self.last_switch))
        self.current.setText('当前学期 · '+next((s['title'] for s in result['items'] if s['id']==result['current_id']),'尚未选择'))
        for box in (self.source,self.target,self.assign_to):
            box.blockSignals(True)
            box.clear()
            if box is self.source:box.addItem('只切换当前学期',None)
            if box is self.target:box.addItem('暂不设当前学期',None)
            for row in result['items']:box.addItem(row['title'],row['id'])
            index=box.findData(result['current_id'])
            if index>=0:box.setCurrentIndex(index)
            box.blockSignals(False)
        self.load_courses()

    def write(self,name,payload,**options):
        if self.saving:return
        self.saving=True
        self.apply.setEnabled(False)
        def saved(_):
            if self.closed:return
            self.saving=False
            self.message.setText('已保存。')
            self.on_changed()
            self.reload()
        self.bridge.command(name,payload,saved,self.error,**options)

    def edit_period(self):
        row = self.periods.get(self.period.currentData(), {})
        self.title.setText(row.get('title', ''))
        self.start.setText(row.get('start') or '')
        self.end.setText(row.get('end') or '')
        self.save_period.setText('保存修改' if row else '建立学期')
        self.delete_period.setEnabled(bool(row))

    def create(self):
        payload = {'title':self.title.text(),'start':self.start.text().strip(),'end':self.end.text().strip()}
        identifier = self.period.currentData()
        if identifier:
            self.write('update_academic_term', dict(payload, id=identifier),
                       expected_revision=self.period_revision, epoch=self.period_epoch)
        else:
            self.write('create_academic_term', payload)

    def remove_period(self):
        identifier = self.period.currentData()
        if identifier and QMessageBox.question(self, '删除空学期',
                f'确认删除空学期「{self.period.currentText()}」？') == QMessageBox.StandardButton.Yes:
            self.write('delete_academic_term', {'id':identifier},
                       expected_revision=self.period_revision, epoch=self.period_epoch)

    def keep_changed(self, item):
        identifier = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.kept_ids.add(identifier)
        else:
            self.kept_ids.discard(identifier)

    def assign(self):
        if not self.assign_to.currentData():return
        picker=EntityPicker(self.bridge,self,allowed_types=['course','timetable'],term_scope='all')
        if picker.exec() and picker.selected:
            e=picker.selected
            self.write('assign_academic_term',{'id':e['id'],'version':e['version'],'term_id':self.assign_to.currentData()})

    @staticmethod
    def checked(box):
        return [box.item(i).data(Qt.ItemDataRole.UserRole) for i in range(box.count()) if box.item(i).checkState()==Qt.CheckState.Checked]

    @staticmethod
    def item(box,row,checked,course_title=None):
        title = course_title+' · '+row['title'] if course_title else row['title']
        item=QListWidgetItem(title)
        item.setData(Qt.ItemDataRole.UserRole,row['id'])
        item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        box.addItem(item)

    def load_courses(self,*_):
        self.generation+=1
        self.kept_ids.clear()
        token=self.generation
        self.ready_revision=None
        self.apply.setEnabled(False)
        def loaded(result):
            if self.closed or token!=self.generation:return
            self.courses.blockSignals(True)
            self.courses.clear()
            for course in result['courses']:self.item(self.courses,course,True)
            self.courses.blockSignals(False)
            self.preview()
        self.bridge.query('academic_preview',loaded,self.error,from_term_id=self.source.currentData(),course_ids=[],limit=1)

    def preview(self,*_):
        self.generation+=1
        self.ready_revision=None
        self.apply.setEnabled(False)
        self.keep.clear()
        self.next_offset=0
        self.next_page()

    def next_page(self):
        token=self.generation
        offset=getattr(self,'next_offset',None)
        if offset is None:return
        self.more.setEnabled(False)
        def loaded(result):
            if self.closed or token!=self.generation:return
            if offset and (self.ready_revision != result['revision'] or self.ready_epoch != result['epoch']):
                self.ready_revision = None
                self.apply.setEnabled(False)
                self.message.setText('资料已更新，勾选已保留。请刷新预览后再确认。')
                if QMessageBox.question(self, '结课清单已更新', '保留仍有效的勾选并刷新预览？') == QMessageBox.StandardButton.Yes:
                    self.preview()
                return
            self.ready_revision=result['revision']
            self.ready_epoch=result['epoch']
            course_titles = {row['id']:row['title'] for row in result['courses']}
            for row in result['items']:
                self.item(self.keep,row,row['id'] in self.kept_ids,course_titles.get(row['course_id']))
            self.next_offset=result['next_offset']
            self.more.setVisible(self.next_offset is not None)
            self.more.setEnabled(True)
            self.info.setText(f"待处理事项已显示 {self.keep.count()} / {result['total']} 项，往期资料 {result['asset_count']} 份，其中跨范围引用 {result['shared_asset_count']} 份。另有 {result['unassigned_count']} 项课程或课表尚未分配学期。")
            self.message.setText('请载入剩余事项，核对全部跟进选择后再确认。' if self.next_offset is not None else '')
            self.apply.setEnabled(not self.saving and self.next_offset is None)
        self.bridge.query('academic_preview',loaded,self.error,from_term_id=self.source.currentData(),course_ids=self.checked(self.courses),limit=100,offset=offset)

    def commit(self):
        if self.ready_revision is None or self.next_offset is not None:return
        ids=self.checked(self.courses)
        keep=self.checked(self.keep)
        target=self.target.currentText()
        if QMessageBox.question(self,'确认学期切换',f'将 {len(ids)} 门课标为已结课，继续提醒 {len(keep)} 项。切换后显示「{target}」。')!=QMessageBox.StandardButton.Yes:return
        self.write('switch_academic_term',{'from_term_id':self.source.currentData(),'target_term_id':self.target.currentData(),
                   'course_ids':ids,'keep_ids':keep,'preview_revision':self.ready_revision},
                   expected_revision=self.ready_revision,epoch=self.ready_epoch)

    def revert(self):
        if self.last_switch and QMessageBox.question(self,'撤销学期切换','恢复上一次学期选择和课程状态？已录入的资料和成绩会保留。')==QMessageBox.StandardButton.Yes:
            self.write('undo_academic_switch',{'switch_id':self.last_switch})


class _QueryDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.closed = False
        self.finished.connect(lambda *_: setattr(self, 'closed', True))

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            self.closed = True


class OriginalsDialog(_QueryDialog):
    def __init__(self,bridge,parent):
        super().__init__(parent)
        self.setWindowTitle('原文件状态与对账')
        self.resize(690,400)
        self.bridge=bridge
        panel=QVBoxLayout(self)
        self.info=QLabel()
        self.info.setWordWrap(True)
        self.files=QListWidget()
        panel.addWidget(self.info)
        panel.addWidget(self.files,1)
        self.save=button('处理所选原件',self.register)
        panel.addWidget(self.save)
        refresh=QHBoxLayout()
        refresh.addWidget(button('刷新所选状态',self.refresh_selected))
        refresh.addWidget(button('全目录对账刷新',lambda:self.reload(True)))
        panel.addLayout(refresh)
        panel.addWidget(button('关闭',self.close))
        self.reload()

    def reload(self,force=False):
        if self.closed or not isValid(self):return
        self.save.setEnabled(False)
        self.bridge.query('original_review',self.loaded,self.failed,force=force)

    def failed(self,error):
        if self.closed or not isValid(self):return
        self.info.setText(error.get('message',str(error)))
        self.save.setEnabled(self.files.currentItem() is not None)

    def loaded(self,result):
        if self.closed or not isValid(self):return
        self.files.clear()
        for row in result['items']:
            item=QListWidgetItem(row['path']+' · '+('已有相同内容' if row['duplicate_count'] else '独有内容'))
            item.setData(Qt.ItemDataRole.UserRole,row)
            self.files.addItem(item)
        for row in result.get('issues',[]):
            label='原件缺失' if row['state']=='missing' else '已被外部修改'
            item=QListWidgetItem(row['path']+' · '+label)
            item.setData(Qt.ItemDataRole.UserRole,row)
            self.files.addItem(item)
        self.info.setText(f"已登记 {result['registered_count']} 个路径，未登记 {len(result['items'])} 个，已登记但文件缺失 {len(result['missing'])} 个。")
        if self.files.count():self.files.setCurrentRow(0)
        self.save.setEnabled(bool(self.files.count()))

    def refresh_selected(self):
        item=self.files.currentItem()
        if not item:
            return
        row=item.data(Qt.ItemDataRole.UserRole)
        if not row.get('id'):
            self.reload()
            return
        def loaded(value):
            if self.closed or not isValid(self) or not isValid(item):return
            item.setData(Qt.ItemDataRole.UserRole,value)
            label={'ok':'一致','missing':'原件缺失','modified':'已被外部修改'}[value['state']]
            item.setText(value['path']+' · '+label)
        self.bridge.query('original_status',loaded,self.failed,id=row['id'],force=True)

    def remove(self,row):
        loose=not row.get('state')
        snapshot=QFileDialog.getExistingDirectory(self,'选择已通过恢复演练的完整备份快照')
        if not snapshot:return
        def confirm(info):
            if self.closed or not isValid(self):return
            if loose:
                title='永久清理未登记文件'
                details=f"未登记文件，{row['size']:,} 字节。仅在备份覆盖且没有登记或引用时清理。"
                command='clean_residual'
                args={k:row[k] for k in ('path','sha256','size')}
                args['category']='unregistered'
            else:
                if not info['missing'] or info['version']!=row['version']:
                    self.failed({'message':'原件状态已变化，请重新对账。'})
                    return
                if not info['backed_up']:
                    self.failed({'message':'备份未覆盖此原件，已停止删除。'})
                    return
                title='永久删除缺失原件的记录'
                details='将删除记录和关联。关联项共 '+str(len(info['links']))+' 个。'
                details+=''.join('\n'+link['title'] for link in info['links'])
                command='storage_file'
                args={'id':row['id'],'version':row['version'],'mode':'purge','missing_only':True,
                      'preview_token':info['preview_token']}
            result=QMessageBox.warning(self,title,row['path']+'\n'+details+'\n确认继续？',
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Cancel)
            if result!=QMessageBox.StandardButton.Yes:return
            self.save.setEnabled(False)
            self.bridge.command(command,dict(args,snapshot=snapshot,confirm=True,permanent=True),lambda _:self.reload(),self.failed)
        if loose:confirm(None)
        else:self.bridge.query('storage_file_preview',confirm,self.failed,id=row['id'],snapshot=snapshot)

    def register(self):
        item=self.files.currentItem()
        if item is None:return
        row=item.data(Qt.ItemDataRole.UserRole)
        if row.get('state'):
            if row['state']=='ok':
                return
            actions = {'保留当前状态':'keep','从备份恢复':'restore'}
            if row['state']=='missing':
                actions['重新指定文件']='relink'
                actions['确认删除该记录']='remove'
            else:
                actions['登记为新版本']='register_version'
            choice,ok=QInputDialog.getItem(self,'处理原件',row['path'],list(actions),0,False)
            if not ok or actions[choice]=='keep':
                return
            args={k:v for k,v in row.items() if k in ('id','version','observed_sha256')}
            args['action']=actions[choice]
            if args['action']=='remove':return self.remove(row)
            if args['action']=='restore':
                args['snapshot']=QFileDialog.getExistingDirectory(self,'选择含此版本的备份快照')
                if not args['snapshot']:return
            if args['action']=='relink':
                args['path']=QFileDialog.getOpenFileName(self,'选择原内容文件')[0]
                if not args['path']:return
            if QMessageBox.question(self,'确认处理',f"{choice}：{row['path']}？")!=QMessageBox.StandardButton.Yes:
                return
            self.bridge.command('resolve_original',args,lambda _:self.reload(),self.failed)
            return
        owner=row.get('owner_title') or '未归类'
        choice,ok=QInputDialog.getItem(self,'未登记文件',row['path'],['保留','补登记','清理未登记文件'],0,False)
        if not ok or choice=='保留':return
        if choice=='清理未登记文件':return self.remove(row)
        if QMessageBox.question(self,'登记原件',f"保留原路径并将「{row['path']}」登记到「{owner}」？")!=QMessageBox.StandardButton.Yes:return
        self.save.setEnabled(False)
        self.bridge.command('register_original',{k:row[k] for k in ('path','sha256','owner_id')},lambda _:self.reload(),self.failed)


class LinksDialog(_QueryDialog):
    def __init__(self,bridge,identifier,parent):
        super().__init__(parent)
        self.setWindowTitle('关联记录')
        self.resize(550,430)
        self.bridge,self.identifier=bridge,identifier
        self.offset,self.revision=0,None
        panel=QVBoxLayout(self)
        self.label=QLabel()
        self.list=QListWidget()
        panel.addWidget(self.label)
        panel.addWidget(self.list)
        self.more=button('载入下一页',self.load)
        panel.addWidget(self.more)
        panel.addWidget(button('关闭',self.close))
        self.load()

    def load(self):
        self.more.setEnabled(False)
        def fail(error):
            if self.closed or not isValid(self):return
            self.label.setText(error.get('message',str(error)))
            self.list.clear()
            self.offset,self.revision=0,None
            self.more.setEnabled(True)
        def done(result):
            if self.closed or not isValid(self):return
            self.revision=result['links_revision']
            for row in result['items']:self.list.addItem(row['other_title']+' · '+row['kind'])
            self.label.setText(f"已显示 {self.list.count()} / {result['total']} 条关联")
            self.offset=result['next_offset']
            self.more.setEnabled(self.offset is not None)
        self.bridge.query('entity_links',done,fail,id=self.identifier,limit=100,offset=self.offset,
                          **({'links_revision':self.revision} if self.revision is not None else {}))
