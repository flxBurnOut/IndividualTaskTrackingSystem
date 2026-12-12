"""Project and course workspace."""
from __future__ import annotations

import re
from pathlib import Path
from PySide6.QtCore import Qt, Signal, QUrl, QTimer
from .gui_icons import symbol_icon
from .gui_theme import bind_theme, color
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGridLayout, QHBoxLayout, QMenu, QPushButton, QScrollArea, QSplitter,
    QVBoxLayout, QWidget
)
from .gui_forms import label_type, label_status, EntityForm
from .gui_layout import ActionRow
from .gui_sources import (
    AddSourceDialog, RefileSourceDialog, SourceContentDialog, extraction_label, source_origin
)
from .gui_workspace_widgets import (
    BASE_TYPES, TREE_TYPES, CONTAINERS, TYPE_MARKS, CountProgress, HierarchyBranchStyle, HierarchyTree,
    NoteReader, make_button, plain_label, clear_layout, has_preparation_date, preparation_label,
)
from .gui_task_details import TaskDetailDialog, TaskDependenciesDialog


class WorkspacePage(QWidget):
    error = Signal(object)
    sidebar_collapsed_changed = Signal(bool)

    def __init__(self, bridge, parent=None, on_create=None, on_edit=None, on_changed=None, on_codex=None):
        super().__init__(parent)
        self.bridge, self.on_create, self.on_edit, self.on_changed, self.on_codex = bridge, on_create, on_edit, on_changed, on_codex
        self.type_map = {}
        self.setAcceptDrops(True)
        self.dialogs = set()
        self.current_entity = None
        self.assistants_visible = True
        self.assistant_buttons = []
        self.last_result = None
        self._positions = {}
        self._scope_selection = {}
        self._term_generation = 0
        self.files_offset, self.files_history = 0, []
        self.content_offsets = {'children': 0, 'assessments': 0, 'events': 0}
        self.content_history = {key: [] for key in self.content_offsets}
        self.generation = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.sidebar_collapsed = False
        self.expand_directory_button = make_button("展开目录", lambda: self.toggle_sidebar(False))
        self.expand_directory_button.hide(); layout.addWidget(self.expand_directory_button, alignment=Qt.AlignmentFlag.AlignTop)
        split = QSplitter()
        self.directory_splitter = split
        directory = QFrame()
        self.directory_panel = directory
        directory.setObjectName("DirectoryPanel")
        directory_layout = QVBoxLayout(directory)
        directory_layout.setContentsMargins(15, 17, 15, 14)
        top = QHBoxLayout()
        top.addWidget(plain_label("项目目录", "SectionHeading"), 1)
        self.refresh_button = refresh = make_button("", self.refresh)
        refresh.setAccessibleName("刷新目录")
        bind_theme(self, self._update_refresh_icon)
        refresh.setToolTip("刷新目录")
        refresh.setFixedWidth(36)
        top.addWidget(refresh)
        collapse = make_button("收起", lambda: self.toggle_sidebar(True)); collapse.setToolTip("收起项目目录，保留当前选择"); top.addWidget(collapse)
        directory_layout.addLayout(top)
        period_actions=QHBoxLayout()
        self.period_filter=QComboBox()
        for text,value in (('当前学期','current'),('其他学期未结课','other_open'),('往期课程','history'),('全部学期','all'),('未分配学期','unassigned')):
            self.period_filter.addItem(text,value)
        period_actions.addWidget(self.period_filter,1)
        period_actions.addWidget(make_button('学期管理',self.manage_terms))
        directory_layout.addLayout(period_actions)
        self.tree = HierarchyTree(bridge)
        self.period_filter.currentIndexChanged.connect(self.change_period)
        self.tree.object_selected.connect(self.open_object)
        self.tree.changed.connect(self.saved)
        self.tree.error.connect(self.show_error)
        directory_layout.addWidget(self.tree, 1)
        directory_layout.addWidget(plain_label("展开查看下级；拖动可调整归属。", "Quiet"))
        split.addWidget(directory)
        self.scroll = scroll = QScrollArea()
        self._pending_scroll = None
        scroll.verticalScrollBar().rangeChanged.connect(self._restore_scroll)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(24, 8, 10, 20)
        self.content_layout.setSpacing(22)
        scroll.setWidget(self.content)
        split.addWidget(scroll)
        split.setSizes([270, 820])
        split.setStretchFactor(1, 1)
        layout.addWidget(split)
        self.empty()

    def _update_refresh_icon(self):
        self.refresh_button.setIcon(symbol_icon('update', color('muted')))

    def _restore_scroll(self, *_):
        if self._pending_scroll is None:
            return
        bar = self.scroll.verticalScrollBar()
        bar.setValue(self._pending_scroll)

    def _remember_scroll(self):
        if self.last_result:
            self._positions[self.last_result["entity"]["id"]] = self.scroll.verticalScrollBar().value()

    def _clear_selection(self, *, keep_tree=False):
        self.generation += 1
        self._pending_scroll = None
        self.current_entity = self.last_result = None
        self.assistant_buttons = []
        if not keep_tree:
            self.tree.setCurrentItem(None)
            self.tree._selected_id = None
        self.empty()

    def reset_location(self):
        self._scope_selection.clear()
        self._positions.clear()
        self._clear_selection()

    def change_period(self,*_):
        self._remember_scroll()
        self._clear_selection()
        self.tree.term_scope = scope = self.period_filter.currentData()
        self.tree._selected_id = identifier = self._scope_selection.get(scope)
        self.tree.refresh()
        if identifier:
            self._reset_pages()
            self.load_workspace(identifier)

    def manage_terms(self):
        from .gui_academic import AcademicDialog
        dialog=AcademicDialog(self.bridge,self,self.saved)
        dialog.exec()
        self.reload_periods()

    def set_assistants_visible(self, visible):
        self.assistants_visible = bool(visible)
        for button in self.assistant_buttons:
            button.setVisible(self.assistants_visible)
        for dialog in self.dialogs:
            if hasattr(dialog, 'set_assistants_visible'):
                dialog.set_assistants_visible(self.assistants_visible)

    def assistant_action(self, text, callback):
        # The action row may not yet be attached to the page. Parenting before
        # setVisible prevents Qt from briefly showing a native button window.
        button = make_button(text, callback, parent=self.content)
        button.setVisible(self.assistants_visible)
        self.assistant_buttons.append(button)
        return button

    def set_sidebar_collapsed(self, collapsed):
        self.sidebar_collapsed = bool(collapsed)
        self.directory_panel.setVisible(not self.sidebar_collapsed)
        self.expand_directory_button.setVisible(self.sidebar_collapsed)

    def toggle_sidebar(self, collapsed):
        self.set_sidebar_collapsed(collapsed)
        self.sidebar_collapsed_changed.emit(self.sidebar_collapsed)

    def reload_periods(self):
        self._term_generation += 1
        generation = self._term_generation
        def loaded(result):
            if self._term_generation != generation:
                return
            selected = self.period_filter.currentData()
            self.period_filter.blockSignals(True)
            while self.period_filter.count()>5:
                self.period_filter.removeItem(5)
            for term in result.get('items', []):
                self.period_filter.addItem(term['title'],term['id'])
            self.period_filter.setCurrentIndex(max(0,self.period_filter.findData(selected)))
            self.period_filter.blockSignals(False)
            if self.period_filter.currentData() != selected:
                self.change_period()
        self.bridge.query('academic_terms',loaded,self.show_error)

    def set_types(self, types):
        self.type_map = types
        self.tree.set_types(types)
        self.reload_periods()

    def show_error(self, error):
        message = error.get("message", str(error))
        self.error.emit({"message": message})

    def empty(self):
        clear_layout(self.content_layout)
        self.content_layout.addSpacing(60)
        self.content_layout.addWidget(plain_label("让每件事各有所属", "PageTitle"))
        self.content_layout.addWidget(plain_label("从左侧选择一个项目或课程，查看任务和资料。\n也可以先建立一个项目，之后再逐步整理。", "Quiet"))
        row = QHBoxLayout()
        row.addWidget(make_button("新建项目", lambda: self.on_create("project", None), True))
        row.addWidget(make_button("新建课程", lambda: self.on_create("course", None)))
        row.addStretch()
        self.content_layout.addLayout(row)
        self.content_layout.addStretch()

    def refresh(self):
        self.tree.refresh()
        if self.current_entity:
            self.load_workspace(self.current_entity["id"])

    def open_object(self, entity):
        if entity.get("type") in {"task", "note", "milestone", "topic"}:
            def loaded(result):
                dialog = TaskDetailDialog(self.bridge, result["entity"], self, self.on_edit, on_saved=self.saved, on_codex=self.discuss_note if self.on_codex else None, assistants_visible=self.assistants_visible)
                self.dialogs.add(dialog)
                dialog.finished.connect(lambda _: self.dialogs.discard(dialog))
                dialog.open()
            self.bridge.query("get", loaded, self.show_error, id=entity["id"])
            return
        if not self.current_entity or self.current_entity["id"] != entity["id"]:
            self._remember_scroll()
            self._clear_selection(keep_tree=True)
            self._reset_pages()
        self.tree._selected_id = entity["id"]
        self.current_entity = entity
        self.load_workspace(entity["id"])

    def _reset_pages(self):
        self.files_offset, self.files_history = 0, []
        self.content_offsets = {key: 0 for key in self.content_offsets}
        self.content_history = {key: [] for key in self.content_offsets}
        self.completed_tasks_expanded = False

    def load_workspace(self, identifier):
        self.generation += 1
        generation = self.generation
        scope = self.period_filter.currentData()
        def loaded(result):
            if generation != self.generation:
                return
            if result.get('outside_scope') or result['entity'].get('archived'):
                self._scope_selection.pop(scope, None)
                self._positions.pop(identifier, None)
                self._clear_selection()
                return
            self._scope_selection[scope] = identifier
            self.render(result)
        def failed(error):
            if generation == self.generation:
                self.show_error(error)
        self.bridge.query("object_workspace", loaded, failed, id=identifier, term_scope=scope,
                          files_offset=self.files_offset, separate_tasks=True,
                          offset=self.content_offsets['children'], assessments_offset=self.content_offsets['assessments'], events_offset=self.content_offsets['events'])

    def section_header(self, title, action=None, label=None):
        row = QHBoxLayout()
        row.addWidget(plain_label(title, "SectionHeading"), 1)
        if action and label:
            row.addWidget(make_button(label, action))
        self.content_layout.addLayout(row)

    def render(self, result):
        self._remember_scroll()
        self.last_result = result
        entity = result["entity"]
        self.current_entity = entity
        self.assistant_buttons = []
        clear_layout(self.content_layout)
        names = self.tree.breadcrumb(entity["id"])
        self.content_layout.addWidget(plain_label(" / ".join(names[:-1]) or "项目与课程", "Eyebrow"))
        header = QVBoxLayout()
        heading = QVBoxLayout()
        heading.addWidget(plain_label(entity["title"], "PageTitle"))
        if entity.get("academic_term_title"):
            heading.addWidget(plain_label(entity["academic_term_title"]+(" · 已结课" if entity.get("course_closed") else ""), "Quiet"))
        heading.addWidget(plain_label(self.type_map.get(entity["type"], {}).get("label", label_type(entity["type"])), "Quiet"))
        header.addLayout(heading)
        header_actions = ActionRow()
        header.addWidget(header_actions)
        edit_button = make_button("编辑", lambda: self.on_edit(entity))
        edit_button.setEnabled(not self.type_map.get(entity["type"], {}).get("read_only", False))
        header_actions.addWidget(edit_button)
        from .gui_academic import LinksDialog
        header_actions.addWidget(make_button("查看关联",lambda:LinksDialog(self.bridge,entity["id"],self).exec()))
        if entity['type'] in {'domain','project','course','activity','phase','task','goal'}:
            from .gui_library import open_library
            folder=make_button('打开文件夹')
            folder.clicked.connect(lambda _,b=folder,i=entity['id']:open_library(self.bridge,self,b,i,self.show_error))
            header_actions.addWidget(folder)
        if entity["type"] == "event" and has_preparation_date(entity): header_actions.addWidget(make_button(preparation_label(entity), lambda: self.open_recurring(entity)))
        add = make_button("＋ 添加")
        menu = QMenu(add)
        kinds = ["task", "project", "activity", "goal", "note"]
        if entity["type"] in {"project", "phase"}:
            kinds += ["phase", "milestone"]
        if entity["type"] == "course":
            kinds += ["topic", "milestone", "assessment"]
        if entity["type"] == "domain":
            kinds += ["domain", "course"]
        for kind in dict.fromkeys(kinds):
            definition = self.type_map.get(kind, {})
            if entity["type"] in definition.get("parent_types", []):
                menu.addAction("新建交付 / 检查点" if kind == "milestone" else definition.get("label", label_type(kind)), lambda checked=False, k=kind: self.on_create(k, entity))
        if entity["type"] in {"domain", "project", "course", "activity", "phase"} and "event" in self.type_map:
            menu.addAction("固定日程", lambda: self.on_create("event", entity))
        extensions = [(kind, definition) for kind, definition in self.type_map.items() if definition.get("module") not in (None, "builtin") and not definition.get("read_only") and entity["type"] in definition.get("parent_types", [])]
        if extensions:
            menu.addSeparator()
            for kind, definition in extensions:
                menu.addAction(definition.get("label", kind), lambda checked=False, k=kind: self.on_create(k, entity))
        if entity["type"] in {"domain", "project", "course", "activity", "phase", "task", "goal"}:
            menu.addSeparator()
            menu.addAction("添加资料或通知…", self.attach_file)
        add.setMenu(menu)
        header_actions.addWidget(add)
        self.content_layout.addLayout(header)
        description = entity.get("data", {}).get("purpose") or entity.get("data", {}).get("notes") or entity.get("data", {}).get("description")
        if description:
            self.content_layout.addWidget(plain_label(str(description), "Body"))
        if self.type_map.get(entity["type"], {}).get("module") not in (None, "builtin"):
            self.section_header("记录内容")
            for field in self.type_map[entity["type"]].get("fields", []):
                value = entity.get("data", {}).get(field["id"])
                if value is not None:
                    row = QHBoxLayout()
                    row.addWidget(plain_label(field.get("label", field["id"]), "Quiet"))
                    row.addWidget(plain_label("、".join(str(item) for item in value) if isinstance(value, list) else str(value)), 1)
                    self.content_layout.addLayout(row)
        if result.get("summary", {}).get("total_tasks", 0) or entity["type"] in CONTAINERS:
            progress = CountProgress(reveal_scope=self, reveal_key=('workspace', entity['id']))
            progress.set_counts(result.get("summary", {}))
            self.progress = progress
            self.content_layout.addWidget(progress)
        children = result.get("children", [])
        folders = [child for child in children if child.get("type") in {"domain", "project", "course", "activity", "phase", "goal"} or self.type_map.get(child.get("type"), {}).get("module") not in (None, "builtin")]
        tasks = [child for child in children if child.get("type") == "task"]
        milestones = [child for child in children if child.get("type") == "milestone"]
        records = [child for child in children if child.get("type") in {"topic", "note"}]
        if folders:
            self.section_header("组成")
            grid = QGridLayout()
            grid.setSpacing(12)
            for index, child in enumerate(folders):
                card = QPushButton(f"{self.type_map.get(child['type'], {}).get('label', label_type(child['type']))}\n{child['title']}")
                card.setObjectName("FolderCard")
                card.setMinimumHeight(86)
                card.clicked.connect(lambda _, item=child: self.open_object(item))
                grid.addWidget(card, index // 2, index % 2)
            self.content_layout.addLayout(grid)
        if entity["type"] == "course":
            from .gui_recovery import RecoveryPanel
            self.recovery_panel = RecoveryPanel(self.bridge, entity, self, on_saved=self.saved)
            self.content_layout.addWidget(self.recovery_panel)
        can_add_task = entity["type"] in self.type_map.get("task", {}).get("parent_types", [])
        self.section_header("实际任务", (lambda: self.on_create("task", entity)) if can_add_task else None, "＋ 添加任务")
        self.content_layout.addWidget(plain_label("点击任务左侧圆圈即可标记完成；补课与补欠使用同一项任务，进度和完成记录会同步。", "Quiet"))
        from .gui_task_list import TaskListPanel
        self.task_panel=TaskListPanel(self.bridge,entity,self,on_open=self.open_object,on_edit=self.on_edit,
            initial=None if result.get('tasks_separated') else result,expanded=getattr(self,'completed_tasks_expanded',False),on_saved=self.saved)
        self.task_panel.expanded_changed.connect(lambda value:setattr(self,'completed_tasks_expanded',value))
        self.content_layout.addWidget(self.task_panel)
        if milestones or entity["type"] in {"course", "project"}:
            allowed_node = entity["type"] in self.type_map.get("milestone", {}).get("parent_types", [])
            self.section_header("交付与重要日期", (lambda: self.on_create("milestone", entity)) if allowed_node else None, "＋ 新建交付 / 检查点")
            self.content_layout.addWidget(plain_label("记录报告提交、考试或阶段检查点。未定日期的旧记录先保留并核对来源，不会自动生成准备任务。", "Quiet"))
            if not milestones: self.content_layout.addWidget(plain_label("尚未登记交付或检查点。长期要求可放在笔记，实际行动请建立任务。", "Quiet"))
            for milestone in milestones:
                row = QFrame(); row.setObjectName("FileRow"); inner = QHBoxLayout(row)
                words = QVBoxLayout(); title = make_button(milestone["title"], lambda _, item=milestone: self.open_object(item)); title.setObjectName("TextLink"); words.addWidget(title)
                data = milestone.get("data", {}); dated = has_preparation_date(milestone)
                words.addWidget(plain_label("截止 " + data["due_date"] if data.get("due_date") else "尚未定日期 · 请核对这项记录是交付要求还是一般说明", "Quiet"))
                source = str(data.get("source_text") or data.get("source") or "来源尚待核对")
                source_label = plain_label("来源：" + source[:240] + ("…" if len(source)>240 else ""), "Quiet"); source_label.setToolTip(source); words.addWidget(source_label)
                inner.addLayout(words, 1)
                actions = QVBoxLayout()
                if self.on_edit: actions.addWidget(make_button("编辑说明与日期", lambda _, item=milestone: self.on_edit(item)))
                if dated: actions.addWidget(make_button(preparation_label(milestone), lambda _, item=milestone: self.open_recurring(item)))
                inner.addLayout(actions); self.content_layout.addWidget(row)
        topics = [record for record in records if record["type"] == "topic"]
        if topics:
            self.section_header("知识点")
            for record in topics:self.content_layout.addWidget(make_button(record["title"], lambda _, item=record: self.open_object(item)))
        notes = [record for record in records if record["type"] == "note"]
        if notes or entity["type"] == "course":
            self.section_header("课程笔记" if entity["type"] == "course" else "笔记", (lambda: self.on_create('note', entity)) if self.on_create else None, "＋ 新建笔记")
            if self.on_codex: self.content_layout.addWidget(self.assistant_action('请助手整理课件笔记', lambda: self.on_codex(entity, intent='course_notes')), alignment=Qt.AlignmentFlag.AlignLeft)
            if not notes:self.content_layout.addWidget(plain_label("可以直接新建笔记，记录正文与来源；添加课件后可打开资料边读边整理。", "Quiet"))
            for note in notes:
                card = QFrame(); card.setObjectName("FileRow"); inner = QHBoxLayout(card); words = QVBoxLayout()
                title = make_button(note["title"], lambda _, item=note: self.open_object(item)); title.setObjectName("TextLink"); words.addWidget(title)
                excerpt_source = str(note.get("data", {}).get("summary") or note.get("data", {}).get("content") or "尚无正文")
                excerpt = " ".join(re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", excerpt_source).split())
                words.addWidget(plain_label(excerpt[:150] + ("…" if len(excerpt)>150 else ""), "Quiet")); inner.addLayout(words, 1)
                if self.on_edit:inner.addWidget(make_button("编辑笔记", lambda _, item=note: self.on_edit(item)))
                self.content_layout.addWidget(card)
        self.content_pager('children', result.get('children_total', len(children)), len(children), result.get('next_offset'), '下级内容')
        if entity["type"] == "course":
            self.course_information(result.get("course_info", {}))
        can_attach = entity["type"] in {"domain", "project", "course", "activity", "phase", "task", "goal"}
        self.section_header("资料与通知", self.attach_file if can_attach else None, "＋ 添加资料或通知")
        files = result.get("files", [])
        if not files:
            self.content_layout.addWidget(plain_label("拖入课件，或添加通知、邮件、截图和网页。软件会保存副本，提取内容单独核对。", "Quiet"))
        for file in files:
            row = QFrame()
            row.setObjectName("FileRow")
            inner = QHBoxLayout(row)
            inner.setContentsMargins(14, 12, 14, 12)
            suffix = Path(file.get("title", "")).suffix.lstrip(".").upper() or "文件"
            badge = plain_label(suffix[:7], "FileBadge")
            badge.setFixedWidth(64)
            inner.addWidget(badge)
            name = QVBoxLayout()
            name.addWidget(plain_label(file.get("title", "资料")))
            data = file.get("data", {})
            missing = file.get("missing", False) or file.get("exists") is False
            is_reference = file.get("reference_only") or file.get("type") == "file_reference"
            name.addWidget(plain_label(("原文件位置需要核对" if missing else "旧本地引用 · 原文件移动后可能无法打开") if is_reference else source_origin(file) + " · " + extraction_label(file), "Quiet"))
            if data.get('library_relative_path'):
                name.addWidget(plain_label('归档位置：'+data['library_relative_path'], 'Quiet'))
            inner.addLayout(name, 1)
            if is_reference and data.get("local_path") and not missing:
                inner.addWidget(make_button("保存到软件", lambda _, path=data["local_path"]: self.attach_paths([path])))
            if data.get("source_kind"):
                inner.addWidget(make_button("查看提取", lambda _, item=file: self.view_source(item)))
            inner.addWidget(make_button("打开" if is_reference else "打开原文件", lambda _, identifier=file["id"]: self.open_file(identifier)))
            create = make_button('从资料建立…')
            create_menu = QMenu(create)
            for kind, title in [('task', '任务'), ('event', '日程')]:
                if kind in self.type_map:
                    create_menu.addAction(title, lambda checked=False, k=kind, item=file: self.create_from_source(item, k))
            create.setMenu(create_menu); inner.addWidget(create)
            if file.get('type')=='asset' and data.get('sha256') and not is_reference:
                inner.addWidget(make_button('移动原件…', lambda _, item=file: self.refile_source(item)))
                cleanup=bool(file.get('cleanup_marked'))
                create_menu.addAction('取消待清理标记' if cleanup else '标记为待清理',lambda _=False,item=file,marked=not cleanup:self.bridge.command(
                    'mark_academic_cleanup',{'id':item['id'],'version':item['version'],'marked':marked},self.saved,self.show_error))
            self.content_layout.addWidget(row)
        file_next = result.get("files_next_offset")
        if self.files_offset or file_next is not None:
            pages = QHBoxLayout()
            pages.addWidget(plain_label(f"当前显示第 {self.files_offset + 1} 至 {self.files_offset + len(files)} 个文件", "Quiet"), 1)
            previous = make_button("上一页文件", self.previous_files)
            previous.setEnabled(bool(self.files_history))
            pages.addWidget(previous)
            following = make_button("下一页文件", lambda: self.next_files(file_next))
            following.setEnabled(file_next is not None)
            pages.addWidget(following)
            self.content_layout.addLayout(pages)
        elif result.get("files_has_more"):
            self.content_layout.addWidget(plain_label("还有文件未显示，请稍后刷新以继续读取。", "Quiet"))
        self.content_layout.addSpacing(4)
        footer = ActionRow()
        if self.on_codex:
            if entity["type"] == "course":
                footer.addWidget(self.assistant_action("请助手整理课程信息", lambda: self.on_codex(entity, organize=True)))
            footer.addWidget(self.assistant_action("与助手讨论", lambda: self.on_codex(entity)))
        archive = make_button("归档这个" + self.type_map.get(entity["type"], {}).get("label", label_type(entity["type"])), lambda: self.archive(entity))
        archive.setObjectName("QuietButton")
        footer.addStretch()
        footer.addWidget(archive)
        self.content_layout.addWidget(footer)
        self.content_layout.addStretch()
        self._pending_scroll = self._positions.get(entity["id"], 0)
        self._restore_scroll()
        if self._pending_scroll:
            # The final range is reported after the new children become visible.
            def finish_scroll():
                if self.last_result is result:
                    self._restore_scroll()
                    self._pending_scroll = None
            QTimer.singleShot(0, self, lambda: QTimer.singleShot(0, self, finish_scroll))
        else:
            self._pending_scroll = None

    def content_pager(self, key, total, count, next_offset, label):
        offset = self.content_offsets[key]
        if not offset and next_offset is None: return
        row = QHBoxLayout()
        row.addWidget(plain_label(f'{label}：本页 {count} 项，共 {total} 项', 'Quiet'), 1)
        previous = make_button('上一页' + label, lambda: self.content_page(key, None))
        previous.setEnabled(bool(self.content_history[key])); row.addWidget(previous)
        following = make_button('下一页' + label, lambda: self.content_page(key, next_offset))
        following.setEnabled(next_offset is not None); row.addWidget(following)
        self.content_layout.addLayout(row)

    def content_page(self, key, offset):
        if offset is None:
            if not self.content_history[key]: return
            self.content_offsets[key] = self.content_history[key].pop()
        else:
            self.content_history[key].append(self.content_offsets[key]); self.content_offsets[key] = offset
        self.load_workspace(self.current_entity['id'])

    def create_from_source(self, source, kind):
        if not self.current_entity or kind not in self.type_map: return
        data = source.get('data', {})
        origin = data.get('source_url') or data.get('original_name') or data.get('local_path') or data.get('source_name')
        reference = f"来源资料：{source['title']}\n资料编号：{source['id']}"
        if origin: reference += '\n原始位置：' + str(origin)
        initial = {'data': {'source_text': reference}}
        owner = self.current_entity
        if kind == 'event': initial['data']['owner_id'] = owner['id']
        dialog = EntityForm(self.bridge, {'types': [self.type_map[kind]]}, self, default_type=kind,
                            parent_entity=None if kind == 'event' else owner, initial_payload=initial, on_saved=self.saved)
        dialog.form_hint.setText('已保留资料标题、编号和原始位置。请核对内容，补充页码或段落；只填写已经确认的任务或日程。')
        dialog.more_fields.setChecked(True)
        self.dialogs.add(dialog); dialog.finished.connect(lambda _: self.dialogs.discard(dialog)); dialog.open()

    def next_files(self, offset):
        if offset is not None:
            self.files_history.append(self.files_offset)
            self.files_offset = offset
            self.load_workspace(self.current_entity["id"])

    def previous_files(self):
        if self.files_history:
            self.files_offset = self.files_history.pop()
            self.load_workspace(self.current_entity["id"])

    def course_information(self, info):
        for key, title in [("assessments", "评分规则"), ("events", "固定与每周安排")]:
            kind = 'assessment' if key == 'assessments' else 'event'
            owner = self.current_entity
            self.section_header(title, (lambda _, k=kind, e=owner: self.on_create(k, e)) if self.on_create else None, '＋ 添加评分项目' if key == 'assessments' else '＋ 添加日程')
            if key == "assessments": self.content_layout.addWidget(plain_label("评分规则说明课程如何计分，不是待完成任务。实际备考或项目准备请放在上方「实际任务」。", "Quiet"))
            rows = info.get(key, [])
            if not rows:
                self.content_layout.addWidget(plain_label("尚未登记。可以直接添加已确认的信息，未知的日期或权重保留为空。", "Quiet"))
            for item in rows:
                data = item.get("data", {})
                row = QFrame(); row.setObjectName("FileRow"); inner = QHBoxLayout(row)
                words = QVBoxLayout(); words.addWidget(plain_label(item.get("title", title), "CardTitle"))
                if key == "assessments":
                    details = ["权重 " + str(data["weight"]) + "%" if data.get("weight") is not None else "权重待确认"]
                    if data.get("due_date"): details.append("截止 " + data["due_date"])
                else:
                    details = [data.get("date") or "日期待确认"]
                    if data.get("start"): details.append(data["start"] + (" — " + data["end"] if data.get("end") else ""))
                    if data.get("recurrence") not in (None, "none"): details.append(label_status(data["recurrence"]))
                    if data.get("until"): details.append("至 " + data["until"])
                words.addWidget(plain_label(" · ".join(details), "Quiet"))
                source = data.get("source_text") or data.get("source")
                words.addWidget(plain_label("来源：" + str(source) if source else "来源待确认", "Quiet"))
                inner.addLayout(words, 1)
                actions = QVBoxLayout()
                if self.on_edit: actions.addWidget(make_button("编辑日程" if key == "events" else "编辑评分", lambda _, e=item: self.on_edit(e)))
                if key == "events":
                    if has_preparation_date(item): actions.addWidget(make_button(preparation_label(item), lambda _, e=item: self.open_recurring(e)))
                    else: words.addWidget(plain_label("先确认日期，再设置提前准备。", "Quiet"))
                inner.addLayout(actions)
                self.content_layout.addWidget(row)
            total = info.get(key + "_total", len(rows))
            self.content_pager(key, total, len(rows), info.get(key + '_next_offset'), '评分项目' if key == 'assessments' else '日程')

    def discuss_note(self, note):
        if not self.on_codex: return
        visited = {note["id"]}
        def owner(record):
            if record.get("type") in {"course", "project", "activity", "domain"} or not record.get("parent_id"):
                self.on_codex(record, intent="course_notes", note_id=note["id"]); return
            parent_id = record["parent_id"]
            if parent_id in visited or len(visited) >= 20:
                self.show_error({"message": "笔记归属需要核对，请从相应课程打开整理入口。"}); return
            visited.add(parent_id)
            self.bridge.query("get", lambda result: owner(result["entity"]), self.show_error, id=parent_id)
        owner(note)

    def open_recurring(self, anchor):
        if not has_preparation_date(anchor):
            self.show_error({"message": "请先编辑这项记录，确认明确日期后再设置提前准备。"}); return
        from .gui_recurring import RecurringDialog
        dialog = RecurringDialog(self.bridge, anchor, self, self.saved)
        self.dialogs.add(dialog); dialog.finished.connect(lambda _: self.dialogs.discard(dialog)); dialog.open()

    def view_source(self, entity):
        dialog = SourceContentDialog(self.bridge, entity, self)
        self.dialogs.add(dialog); dialog.finished.connect(lambda _: self.dialogs.discard(dialog)); dialog.open()

    def attach_file(self):
        if not self.current_entity:
            return
        dialog = AddSourceDialog(self.bridge, self.current_entity["id"], self, self.saved)
        self.dialogs.add(dialog); dialog.finished.connect(lambda _: self.dialogs.discard(dialog)); dialog.open()

    def refile_source(self,entity):
        dialog = RefileSourceDialog(self.bridge,entity,self,self.saved)
        self.dialogs.add(dialog); dialog.finished.connect(lambda _: self.dialogs.discard(dialog)); dialog.open()

    def dragEnterEvent(self, event):
        if self.current_entity and event.mimeData().hasUrls() and all(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if not self.current_entity or not event.mimeData().hasUrls():
            event.ignore()
            return
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.attach_paths(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    def attach_paths(self, paths):
        if not self.current_entity:
            return
        owner_id = self.current_entity["id"]
        paths = list(dict.fromkeys(str(Path(path).resolve()) for path in paths))
        if len(paths) > 50:
            self.show_error({"message": "一次最多加入 50 个文件，请分批选择。"})
            return
        dialog = AddSourceDialog(self.bridge,owner_id,self,self.saved,paths=paths)
        self.dialogs.add(dialog); dialog.finished.connect(lambda _: self.dialogs.discard(dialog)); dialog.open()

    def open_file(self, identifier):
        def loaded(result):
            if not result.get("exists", False):
                self.show_error({"message": "原文件目前不在已记录的位置。请先确认文件是否移动，或重新选择文件。"})
                return
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(result["path"])):
                self.show_error({"message": "系统暂时无法打开这个文件，请检查是否安装了相应程序。"})
        self.bridge.query("open_resource", loaded, self.show_error, id=identifier)

    def archive(self, entity):
        self.bridge.command("archive", {"id": entity["id"], "version": entity["version"], "archived": True}, self.saved, self.show_error)

    def saved(self, receipt=None):
        self.refresh()
        if self.on_changed:
            self.on_changed(receipt)
