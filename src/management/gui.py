"""Three focused native workspaces sharing one durable business service."""
from __future__ import annotations
from pathlib import Path
import datetime as dt
from zoneinfo import ZoneInfo
from PySide6.QtCore import QDate, QSize, Qt, QTimer, QThread
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QScrollArea, QStackedWidget, QStatusBar, QVBoxLayout, QWidget,
)
from .gui_async import ServiceBridge
from .gui_gc import install_gui_gc
from .gui_codex_connection import CodexConnectionController
from .gui_forms import EntityForm
from .gui_workflows import AssistanceDialog, PlanDialog, SettingsDialog
from .gui_today import TodayPage
from .gui_tasks import TasksPage
from .gui_dashboard import DashboardPage
from .gui_workspace import BASE_TYPES, TREE_TYPES, WorkspacePage, TaskDetailDialog, make_button, plain_label
from .gui_review import ReviewPage
from .gui_calendar import install_calendar
from .branding import APP_NAME

NAVIGATION = [('today','今天'), ('plan','计划'), ('progress','进度')]
PARENTS = {'plan':'plan', 'today':'today', 'tasks':'plan', 'dashboard':'progress', 'projects':'progress', 'reviews':'today'}
TITLES = {
    'today': ('今天','核对当天安排、执行反馈和截止风险'),
    'plan': ('计划','调整顺序、日期和估时，核对两天的负荷'),
    'tasks': ('全部任务','筛选、录入和拆分任务'),
    'dashboard': ('进度','从汇总查看项目、课程和每周回顾'),
    'projects': ('项目与课程','查看所属任务、资料、笔记与历史'),
    'reviews': ('复盘','补录反馈并查看一周的变化'),
}
from .appearance import normalize_appearance, assistants_visible
from .gui_theme import apply_appearance, current_appearance, stylesheet, bind_theme
from .gui_materials import AppCanvas, GlassPanel, NavigationButton, PageTransition
from .gui_icons import symbol_icon

# Kept as an import-compatible light default for embedders and tests.
STYLESHEET = stylesheet()


def clock_snapshot(timezone=None):
    instant=dt.datetime.now(dt.timezone.utc)
    local_day=instant.astimezone(ZoneInfo(timezone)).date() if timezone else instant.astimezone().date()
    return QDate(local_day.year,local_day.month,local_day.day),int(instant.timestamp())//60


def configure_palette(app):
    apply_appearance(app, current_appearance())


class SearchDialog(QDialog):
    def __init__(self, bridge, parent, on_selected, *, initial_text=''):
        super().__init__(parent)
        self.bridge, self.on_selected, self.generation = bridge, on_selected, 0
        self.offset, self.next_offset = 0, None
        self.page_history = []
        self.loading, self._closed = False, False
        self._loaded_text = None
        self.visible_types = list(TREE_TYPES) + [key for key, definition in getattr(parent, "type_map", {}).items() if definition.get("module") not in (None, "builtin")]
        self.setWindowTitle("查找事项")
        self.resize(620, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(23, 20, 23, 20)
        layout.addWidget(plain_label("查找事项", "DialogHeading"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("输入任务、项目或课程名称")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.results = QListWidget()
        self.results.itemActivated.connect(self.choose)
        layout.addWidget(self.results, 1)
        self.hint = plain_label("输入名称后开始查找。", "Quiet")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        actions = QHBoxLayout()
        self.previous = make_button('上一页', self.previous_page)
        self.next = make_button('下一页', lambda: self.set_page(self.next_offset))
        self.open_button = make_button('打开所选事项', self.choose, True)
        self.cancel_button = make_button('关闭', self.reject)
        for button in (self.previous, self.next, self.open_button, self.cancel_button):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.results.currentItemChanged.connect(self.update_actions)
        self.update_actions()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.load)
        self.search.textChanged.connect(self.search_changed)
        self.search.returnPressed.connect(self.search_or_open)
        if initial_text:
            self.search.setText(initial_text)
            self.load()

    def search_changed(self, *_):
        self.generation += 1
        self.offset, self.next_offset, self._loaded_text = 0, None, None
        self.page_history.clear()
        self.results.clear()
        self.hint.setText('正在查找…' if self.search.text().strip() else '输入名称后开始查找。')
        self.update_actions()
        self.timer.start()

    def update_actions(self, *_):
        available = not self.loading and not self._closed
        self.previous.setEnabled(available and bool(self.page_history))
        self.next.setEnabled(available and self.next_offset is not None)
        self.open_button.setEnabled(available and self.results.currentItem() is not None)

    def set_page(self, offset):
        if offset is not None and not self.loading:
            if offset > self.offset:
                self.page_history.append(self.offset)
            self.offset = offset
            self.load()

    def previous_page(self):
        if self.page_history and not self.loading:
            self.offset = self.page_history.pop()
            self.load()

    def search_or_open(self):
        if self.timer.isActive() or self._loaded_text != self.search.text().strip():
            self.load()
        elif not self.loading:
            self.choose()

    def load(self):
        if self._closed:
            return
        self.timer.stop()
        self.generation += 1
        generation = self.generation
        text = self.search.text().strip()
        self._loaded_text = None
        self.results.clear()
        self.next_offset = None
        self.loading = bool(text)
        self.update_actions()
        if not text:
            self.hint.setText("输入名称后开始查找。")
            return
        self.hint.setText('正在查找…')
        def loaded(result):
            if self._closed or generation != self.generation:
                return
            self.loading, self._loaded_text = False, text
            self.next_offset = result.get('next_offset')
            self.results.clear()
            for entity in result.get("items", []):
                item = QListWidgetItem(entity["title"])
                item.setData(Qt.ItemDataRole.UserRole, entity)
                self.results.addItem(item)
            if self.results.count():
                self.results.setCurrentRow(0)
                self.hint.setText(f"找到 {result.get('total', 0)} 项 · 当前第 {self.offset + 1}–{self.offset + self.results.count()} 项。选中后点击打开，或按 Enter。")
            else:
                self.hint.setText('没有找到匹配事项，请换一个关键词。')
            self.update_actions()
        def failed(error):
            if self._closed or generation != self.generation:
                return
            self.loading = False
            self.hint.setText(error.get('message', str(error)))
            self.update_actions()
        self.bridge.query("list", loaded, failed, types=self.visible_types, search=text, limit=30, offset=self.offset)

    def choose(self, *_):
        if self._closed or self.loading or self._loaded_text != self.search.text().strip():
            return
        item = self.results.currentItem()
        if item:
            entity = item.data(Qt.ItemDataRole.UserRole)
            self.accept()
            self.on_selected(entity)

    def done(self, result):
        self._closed = True
        self.generation += 1
        self.timer.stop()
        super().done(result)


class MainWindow(QMainWindow):
    def __init__(self, data_dir, client_factory=None, desktop_step=None):
        install_gui_gc()
        super().__init__()
        from .branding import configure_application
        configure_application(QApplication.instance())
        configure_palette(QApplication.instance())
        self.data_dir = Path(data_dir)
        from . import __version__
        self.setWindowTitle(f"{APP_NAME} · {__version__}")
        self.resize(1290, 850)
        self.setMinimumSize(1050, 720)
        self.bridge = ServiceBridge(data_dir, self, client_factory=client_factory)
        self.bridge.failed.connect(self.show_error)
        self.bridge.activity.connect(self.activity_changed)
        self.type_map, self.capabilities = {}, {"types": []}
        self.section = "today"
        self.route_history = []
        self._returning = False
        self.change_cursor = None
        self.change_epoch = None
        self.poll_pending = self.closed = self.close_requested = False
        self._stopping_workers = False
        self._close_timer = QTimer(self)
        self._close_timer.setInterval(100)
        self._close_timer.timeout.connect(self._retry_close)
        self.review_pending = False
        self._business_timezone = None
        self._calendar_day, self._clock_minute = clock_snapshot()
        self.review_attention = False
        self.dialogs = set()
        self.search_dialog = None
        self._display_generation = 0
        self._onboarding_display_loaded = False
        self._display_epoch = self._display_revision = None
        self._saved_appearance = normalize_appearance()
        self._sidebar_pending = False
        self._sidebar_desired = False
        self._assistants_visible = False
        self._assistant_activity_pending = False
        self._assistant_activity_again = False
        self._assistant_work_pending = False
        self.codex_connection = CodexConnectionController(data_dir, self, bridge=self.bridge,
            step=desktop_step, automatic=client_factory is None)
        self._build()
        from .gui_onboarding import OnboardingManager
        from .gui_tutorials import install_main_tutorials
        self.onboarding = OnboardingManager(self, self.data_dir)
        self.onboarding.error.connect(lambda message: self.statusBar().showMessage(message, 10000))
        self.guide_current.triggered.connect(self.onboarding.show_current)
        self.guide_intro.triggered.connect(self.show_intro)
        self.guide_automatic.setChecked(self.onboarding.automatic)
        self.guide_automatic.toggled.connect(self.onboarding.set_automatic)
        self.onboarding.automatic_changed.connect(self.guide_automatic.setChecked)
        install_main_tutorials(self)
        self.codex_connection.changed.connect(self.show_codex_connection)
        bind_theme(self, self.refresh_global_metrics)
        self.poll = QTimer(self)
        self.poll.setInterval(1000)
        self.poll.timeout.connect(self._poll_tick)
        self.load_capabilities()
        self.poll.start()

    def _build(self):
        central = AppCanvas()
        central.setObjectName('AppCanvas')
        outer = self.shell_layout = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        sidebar = self.navigation_sidebar = GlassPanel(role='sidebar')
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(182)
        side = self.sidebar_layout = QVBoxLayout(sidebar)
        side.setContentsMargins(15, 25, 15, 19)
        side.setSpacing(8)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(7)
        self.brand_icon = QLabel()
        self.brand_icon.setObjectName("AppMark")
        brand_row.addWidget(self.brand_icon)
        brand = plain_label("个人事务", "Brand")
        brand.setAccessibleName(APP_NAME)
        brand.setToolTip(APP_NAME)
        brand_row.addWidget(brand, 1)
        side.addLayout(brand_row)
        side.addSpacing(14)
        self.nav_buttons = {}
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        routes = QScrollArea()
        routes.setFrameShape(QFrame.Shape.NoFrame)
        routes.setWidgetResizable(True)
        routes.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        routes.setAccessibleName('页面导航')
        nav_panel = QWidget()
        nav_layout = QVBoxLayout(nav_panel)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(3)
        routes.setWidget(nav_panel)
        side.addWidget(routes, 1)
        self.nav_scroll = routes
        for key, label in NAVIGATION:
            widget = NavigationButton(label)
            widget.clicked.connect(lambda _, k=key: self.navigate_day(k))
            widget.setObjectName("Nav")
            widget.setCheckable(True)
            self.nav_group.addButton(widget)
            self.nav_buttons[key] = widget
            nav_layout.addWidget(widget)
        self.direct_buttons = {}
        for key, label, callback in (
            ('daily','每日复盘',lambda:self.open_review(self.selected_date())),
            ('weekly','每周回顾',lambda:self.open_review(self.selected_date(),'weekly')),
            ('tasks','全部任务',lambda:self.navigate('tasks')),
            ('projects','项目与课程',self.open_project),
            ('week','每周课表',lambda:self.open_timetable(self.selected_date())),
            ('habits','日常习惯',self.open_habits),
        ):
            if key in ('daily','tasks'):
                nav_layout.addSpacing(10)
            button = NavigationButton(label)
            button.clicked.connect(lambda checked=False, action=callback: action())
            if key not in ('week','habits'):
                button.setCheckable(True)
                self.nav_group.addButton(button)
            nav_layout.addWidget(button)
            self.direct_buttons[key] = button
        nav_layout.addStretch()
        from .gui_menu import MenuButton
        self.tools_button = MenuButton('更多工具')
        self.tools_button.setAccessibleName('更多操作与使用指南')
        self.tools_menu = QMenu(self.tools_button)
        self.tools_button.setMenu(self.tools_menu)
        self.create_menu = self.tools_menu.addMenu('新建')
        self.tools_menu.addAction('全部任务',lambda: self.navigate('tasks'))
        self.tools_menu.addAction('日常习惯',self.open_habits)
        self.tools_menu.addAction('助手处理记录',self.open_jobs)
        self.tools_menu.addAction('Codex 协助',lambda:self.open_settings(page='Codex 协助'))
        self.tools_menu.addSeparator()
        self.tools_menu.addAction('数据与备份',lambda:self.open_settings(page='数据与高级'))
        self.tools_menu.addAction('版本与更新',self.open_update)
        self.guide_menu = self.tools_menu.addMenu('使用指南')
        self.guide_current = self.guide_menu.addAction("重看当前面板介绍")
        self.guide_intro = self.guide_menu.addAction("查看入门导览")
        self.guide_menu.addSeparator()
        self.guide_automatic = self.guide_menu.addAction("自动介绍新面板")
        self.guide_automatic.setCheckable(True)
        side.addWidget(self.tools_button)
        self.settings_button = make_button("设置", self.open_settings)
        self.settings_button.setObjectName("QuietButton")
        side.addWidget(self.settings_button)
        self.route_shortcuts=[]
        for i,(key,label) in enumerate(NAVIGATION,1):
            shortcut=QShortcut(QKeySequence(f'Ctrl+{i}'),self)
            shortcut.activated.connect(lambda k=key:self.navigate_day(k))
            self.route_shortcuts.append(shortcut)
            self.nav_buttons[key].setToolTip(f'{label}  Ctrl+{i}')
        side.addWidget(plain_label("本地保存 · 同一份记录", "SidebarHint"))
        outer.addWidget(sidebar)
        main = QWidget()
        main_layout = self.main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(31, 26, 30, 17)
        main_layout.setSpacing(20)
        self.header_panel = GlassPanel(role='toolbar')
        header = self.header_layout = QHBoxLayout(self.header_panel)
        heading = QVBoxLayout()
        heading.setSpacing(0)
        self.page_title = plain_label("今天", "PageTitle")
        self.page_subtitle = plain_label(TITLES["today"][1], "PageSubtitle")
        heading.addWidget(self.page_title)
        self.page_subtitle.setParent(self.header_panel)
        self.page_subtitle.hide()
        self.page_title.setToolTip(self.page_subtitle.text())
        header.addLayout(heading, 1)
        self.search_input = QLineEdit()
        self.search_input.setObjectName('GlobalSearch')
        self.search_input.setPlaceholderText('搜索事项  Ctrl+K')
        self.search_input.setToolTip('输入名称后按 Enter 搜索')
        self.search_input.setAccessibleName('搜索事项')
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(190)
        self.search_input.setMaximumWidth(320)
        self.search_input.returnPressed.connect(self.search)
        self.search_symbol = self.search_input.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        self.search_shortcut = QShortcut(QKeySequence('Ctrl+K'), self)
        self.search_shortcut.activated.connect(self.focus_search)
        self.context_actions = dict(self.direct_buttons)
        self.context_actions['library'] = self.direct_buttons['tasks']
        back = make_button('返回', self.return_to_main)
        back.setToolTip('返回上一个页面  Alt+←')
        self.context_actions['back'] = back
        header.insertWidget(0, back)
        self.back_shortcut = QShortcut(QKeySequence('Alt+Left'), self)
        self.back_shortcut.activated.connect(self.return_to_main)
        header.addWidget(self.search_input)
        self.jobs_button = make_button('助手处理记录', self.open_jobs)
        self.jobs_button.hide()
        main_layout.addWidget(self.header_panel)
        self.notice = plain_label("", "Notice")
        self.notice.hide()
        main_layout.addWidget(self.notice)
        self.background_notice = plain_label("", "Notice")
        self.background_notice.setWordWrap(True)
        self.background_notice.hide()
        main_layout.addWidget(self.background_notice)
        self.codex_connection_panel = QWidget()
        connection_row = QHBoxLayout(self.codex_connection_panel)
        connection_row.setContentsMargins(0, 0, 0, 0)
        connection_row.addWidget(plain_label('Codex 连接', 'SectionTitle'))
        self.codex_connection_note = plain_label('正在检查连接…', 'Hint')
        self.codex_connection_note.setWordWrap(True)
        self.codex_connection_retry = make_button('连接 Codex', self.codex_connection.request_connect)
        connection_row.addWidget(self.codex_connection_note, 1)
        connection_row.addWidget(self.codex_connection_retry)
        self.codex_connection_panel.hide()
        main_layout.addWidget(self.codex_connection_panel)
        self.pages = QStackedWidget()
        self.today_page = TodayPage(self.bridge, self, on_plan=self.plan_with_codex, on_manual=self.edit_day, on_review=self.open_review, on_task=self.open_task, on_changed=self.saved, on_timetable=self.open_timetable, on_habits=self.open_habits)
        install_calendar(self.today_page.date)
        self.today_page.date.dateChanged.connect(self.update_day_title)
        self.today_page.on_owner=self.open_owner
        self.today_page.error.connect(self.show_error)
        self.today_page.review_attention.connect(self.review_attention_changed)
        self.tasks_page = TasksPage(self.bridge, self, on_task=self.open_task, on_edit=self.edit_entity,
                                    on_changed=lambda r:self.saved(r, refreshed='tasks'), on_plan=self.manual_plan)
        self.tasks_page.error.connect(self.show_error)
        self.workspace_page = WorkspacePage(self.bridge, self, on_create=self.create_entity, on_edit=self.edit_entity, on_changed=self.workspace_changed, on_codex=self.workspace_assistance)
        self.workspace_page.error.connect(self.show_error)
        if hasattr(self.workspace_page, 'sidebar_collapsed_changed'):
            self.workspace_page.sidebar_collapsed_changed.connect(self.save_workspace_sidebar)
        self.review_page = ReviewPage(self.bridge, self, on_changed=lambda r:self.saved(r, refreshed='reviews'),
                                      on_codex=self.review_handoff)
        self.review_page.has_pending.connect(self.pending_review_changed)
        self.review_page.tabs.currentChanged.connect(self.review_section_changed)
        self.dashboard_page = DashboardPage(self.bridge, self, on_today=self.open_today, on_timetable=self.open_timetable, on_projects=self.open_project, on_task=self.open_task)
        self.dashboard_page.error.connect(self.show_error)
        self.dashboard_page.on_all_tasks=self.open_all_tasks
        self.dashboard_page.review_attention.connect(self.review_attention_changed)
        for page in (self.dashboard_page, self.review_page):
            page.chart_settings_requested.connect(lambda key: self.open_settings(page='显示', chart_key=key))
        from .gui_plan_board import PlanBoard
        self.plan_page=PlanBoard(self.bridge,self)
        self.context_actions['manual'] = self.plan_page.editor
        self.pages.addWidget(self.today_page)
        self.pages.addWidget(self.plan_page)
        self.pages.addWidget(self.dashboard_page)
        self.pages.addWidget(self.tasks_page)
        self.pages.addWidget(self.workspace_page)
        self.pages.addWidget(self.review_page)
        self.page_transition = PageTransition(self.pages, self)
        main_layout.addWidget(self.pages, 1)
        outer.addWidget(main, 1)
        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.connection_label = QLabel("正在连接本地记录…")
        self.activity_label = QLabel()
        self.statusBar().addWidget(self.connection_label, 1)
        self.statusBar().addPermanentWidget(self.activity_label)
        self.statusBar().addPermanentWidget(self.jobs_button)
        self.backup_notice = make_button('', lambda: self.open_settings(page='数据与高级'))
        self.backup_notice.setObjectName('QuietButton')
        self.backup_notice.hide()
        self.statusBar().addPermanentWidget(self.backup_notice)
        self._backup_check = QTimer(self)
        self._backup_check.setInterval(300000)
        self._backup_check.timeout.connect(self.check_backup_health)
        self._backup_check.start()
        self._backup_generation = 0
        self._select_route("today")

    def refresh_global_metrics(self):
        self.navigation_sidebar.setObjectName('GlassSidebar')
        self.header_panel.setObjectName('GlassToolbar')
        self.shell_layout.setContentsMargins(12, 12, 12, 0)
        self.shell_layout.setSpacing(10)
        self.sidebar_layout.setContentsMargins(12, 17, 12, 12)
        self.sidebar_layout.setSpacing(5)
        self.main_layout.setContentsMargins(4, 0, 0, 10)
        self.main_layout.setSpacing(12)
        self.header_layout.setContentsMargins(16, 10, 14, 10)
        self.header_layout.setSpacing(8)
        self.navigation_sidebar.style().unpolish(self.navigation_sidebar)
        self.navigation_sidebar.style().polish(self.navigation_sidebar)
        self.header_panel.style().unpolish(self.header_panel)
        self.header_panel.style().polish(self.header_panel)
        brand = self.navigation_sidebar.findChild(QLabel, 'Brand')
        scale = current_appearance()['font_size'] / 13
        widths = [max(176,round(145*scale)), *(button.fontMetrics().horizontalAdvance(button.text()) + 76
                         for button in (*self.nav_buttons.values(), *self.direct_buttons.values()))]
        if brand is not None:
            widths.append(brand.fontMetrics().horizontalAdvance(brand.text()) + 80)
        widths.extend(button.fontMetrics().horizontalAdvance(button.text()) + 80 + round(12*scale)
                      for button in (self.tools_button, self.settings_button))
        self.navigation_sidebar.setFixedWidth(max(widths))
        self.refresh_navigation_icons()

    def refresh_navigation_icons(self):
        from .gui_theme import color
        size = max(18, round(19 * current_appearance()['font_size'] / 13))
        mark = size + 2
        self.brand_icon.setPixmap(symbol_icon('check', color('primary_text'), mark).pixmap(mark, mark))
        icons = {'plan':'edit', 'progress':'reviews', 'daily':'check', 'weekly':'weekly', 'week':'week'}
        for key, button in (self.nav_buttons | self.direct_buttons).items():
            button.setIcon(symbol_icon(icons.get(key,key), color('primary') if button.isChecked() else color('muted'), size))
            button.setIconSize(QSize(size, size))
        self.tools_button.setIcon(symbol_icon('more',color('muted'),size))
        self.settings_button.setIcon(symbol_icon('settings',color('muted'),size))
        self.search_symbol.setVisible(True)
        self.search_symbol.setIcon(symbol_icon('search', color('muted'), 16))

    def apply_visual_style(self, selected=None):
        """Refresh presentation in place without replacing open editors."""
        apply_appearance(QApplication.instance(), current_appearance())
        for page in (self.today_page,self.review_page):
            if hasattr(page,'apply_visual_style'):
                page.apply_visual_style()
        if self.onboarding.overlay is not None:
            self.onboarding.overlay.update()

    def activity_changed(self, busy):
        if self._stopping_workers:
            return
        self.activity_label.setText("处理中…" if busy else "")
        if not busy and self.close_requested and not self._close_timer.isActive():
            self._close_timer.start()

    def _retry_close(self):
        if self.bridge.callbacks:
            return
        if self._stopping_workers:
            if not self.bridge.close(timeout_ms=0) or not self.codex_connection.close(timeout_ms=0):
                return
        self._close_timer.stop()
        self.close()

    def show_error(self, error):
        self.notice.setText(error.get("message", str(error)))
        self.notice.show()

    def show_codex_connection(self, value):
        if self.closed:
            return
        self.codex_connection_panel.setVisible(value['required'] and self._assistants_visible and not value.get("ready"))
        self.codex_connection_note.setText(value['message'])
        self.codex_connection_retry.setVisible(True)
        self.codex_connection_retry.setText('检查连接' if value.get('ready') else '连接 Codex')
        self.codex_connection_retry.setEnabled(not value.get('connect_pending'))

    def check_backup_health(self):
        if self.closed or self.close_requested:
            return
        from .gui_storage import BACKUP_STATUS
        self._backup_generation += 1
        generation = self._backup_generation
        def display(result):
            if self.closed or generation != self._backup_generation:
                return
            status = result.get('health','failed')
            title, help_text = BACKUP_STATUS.get(status, BACKUP_STATUS['failed'])
            self.backup_notice.setText(title + ' ›')
            self.backup_notice.setToolTip(help_text)
            self.backup_notice.setVisible(status != 'verified')
        self.bridge.query('backup_health',display,lambda error: display({}))

    def load_capabilities(self):
        def loaded(result):
            # Capture the boundary before the first page reads. A write during
            # loading must still be visible to the first poll.
            if self.change_cursor is None:
                self.change_cursor = result.get("change_cursor", 0)
                self.change_epoch = result.get("epoch", self.bridge.epoch)
            self.capabilities = result
            values = result.get("types", [])
            self.type_map = {value["id"]: value for value in values} if isinstance(values, list) else values
            self.create_menu.clear()
            for kind in BASE_TYPES:
                definition = self.type_map.get(kind)
                if definition and not definition.get("read_only"):
                    self.create_menu.addAction(definition.get("label", kind), lambda checked=False, k=kind: self.create_entity(k))
            self.workspace_page.set_types(self.type_map)
            self.load_display_preferences()
            self.connection_label.setText("本地记录已连接")
            self.check_backup_health()
            self.refresh()
        self.bridge.query("capabilities", loaded, self.show_error)

    def onboarding_ready(self):
        # Initial structure and display preferences determine tutorial targets.
        # Unrelated polls and later refreshes need not drain the entire bridge.
        if not self.type_map or not self._onboarding_display_loaded or self.closed:
            return False
        return self.section != 'dashboard' or bool(self.dashboard_page.result)

    def _apply_display_preferences(self, settings, epoch=None, revision=None):
        if epoch == self._display_epoch and revision is not None and self._display_revision is not None and revision < self._display_revision:
            return
        if self._display_epoch is not None and epoch is not None and self._display_epoch != epoch:
            self.workspace_page.reset_location()
        self._display_epoch, self._display_revision = epoch, revision
        self._assistants_visible = assistants_visible(settings)
        for page in (self.today_page, self.workspace_page, self.review_page):
            page.set_assistants_visible(self._assistants_visible)
        for dialog in self.dialogs:
            if hasattr(dialog, 'set_assistants_visible'):
                dialog.set_assistants_visible(self._assistants_visible)
        self.codex_connection.configure(settings)
        self.show_codex_connection(self.codex_connection.snapshot())
        self.jobs_button.setVisible(self._assistant_work_pending)
        self.refresh_assistant_activity()
        self._business_timezone = settings.get("timezone")
        self.today_page.business_timezone = self._business_timezone
        previous = self._calendar_day
        self._calendar_day, self._clock_minute = clock_snapshot(self._business_timezone)
        if self.today_page.date.date() == previous and previous != self._calendar_day:
            self.today_page.date.setDate(self._calendar_day)
        if self.plan_page.day.date()==previous and previous!=self._calendar_day:
            self.plan_page.day.setDate(self._calendar_day)
        self._saved_appearance = normalize_appearance(settings.get('appearance'))
        apply_appearance(QApplication.instance(), self._saved_appearance)
        self.review_page.set_chart_preferences(settings.get('charts', {}))
        self.dashboard_page.set_chart_preferences(settings.get('charts', {}))
        if not self._sidebar_pending:
            self._sidebar_desired = self._saved_appearance['workspace_sidebar_collapsed']
            if hasattr(self.workspace_page, 'set_sidebar_collapsed'):
                self.workspace_page.set_sidebar_collapsed(self._sidebar_desired)
        self._onboarding_display_loaded = True

    def load_display_preferences(self):
        self._display_generation += 1
        generation = self._display_generation
        def loaded(result):
            if self.closed or generation != self._display_generation:
                return
            self._apply_display_preferences(result.get('settings', {}), result.get('epoch'), result.get('revision'))
        self.bridge.query('settings', loaded, self.show_error)

    def save_workspace_sidebar(self, collapsed):
        self._sidebar_desired = bool(collapsed)
        if self._sidebar_pending:
            return
        wanted = self._sidebar_desired
        self._sidebar_pending = True
        def saved(receipt):
            self._display_generation += 1
            settings = receipt.get('result', {}).get('settings', {})
            self._apply_display_preferences(settings, receipt.get('epoch'), receipt.get('revision'))
            self._sidebar_pending = False
            if self._sidebar_desired != wanted:
                self.save_workspace_sidebar(self._sidebar_desired)
            elif hasattr(self.workspace_page, 'set_sidebar_collapsed'):
                self.workspace_page.set_sidebar_collapsed(wanted)
        def failed(error):
            self._sidebar_pending = False
            self._sidebar_desired = self._saved_appearance['workspace_sidebar_collapsed']
            if hasattr(self.workspace_page, 'set_sidebar_collapsed'):
                self.workspace_page.set_sidebar_collapsed(self._sidebar_desired)
            self.show_error(error)
        self.bridge.command('settings', {'settings': {'appearance': {'workspace_sidebar_collapsed': wanted}}}, saved, failed)

    def _route_key(self):
        if self.section == 'reviews':
            return 'weekly' if self.review_page.tabs.currentIndex() == 1 else 'daily'
        return 'progress' if self.section == 'dashboard' else self.section

    def _route_scroll(self):
        return {'today': self.today_page.scroll, 'plan': self.plan_page.tasks,
                'dashboard': self.dashboard_page, 'tasks': self.tasks_page.items,
                'projects': self.workspace_page.scroll,
                'reviews': self.review_page.week_scroll if self.review_page.tabs.currentIndex()
                           else self.review_page.scroll}[self.section].verticalScrollBar()

    def _remember_route(self, key, scroll):
        if not self._returning:
            self.route_history.append((key, self.selected_date(), scroll.value()))
            del self.route_history[:-32]

    def _select_route(self,section):
        if section != self.section:
            self._remember_route(self._route_key(), self._route_scroll())
        self.section=section
        parent=PARENTS[section]
        if section=='reviews' and self.review_page.tabs.currentIndex()==1:
            parent='progress'
        self.main_section=parent
        routes = self.nav_buttons | self.direct_buttons
        current = routes[self._route_key()]
        current.setChecked(True)
        self.nav_scroll.ensureWidgetVisible(current, 0, 4)
        self.refresh_navigation_icons()
        back = self.context_actions['back']
        back.setVisible(bool(self.route_history))
        self.back_shortcut.setEnabled(bool(self.route_history))
        if self.route_history:
            previous = routes[self.route_history[-1][0]].text().split('  ')[0]
            back.setText('‹ 返回' + previous)
            back.setAccessibleName('返回' + previous)
        title,description=TITLES[section]
        if section == 'reviews':
            title = current.text().removesuffix('  ·')
        self.page_title.setText(title)
        self.update_day_title()
        self.page_subtitle.setText(description)
        self.page_title.setToolTip(description)
        self.page_title.setAccessibleDescription(description)
        self.pages.setCurrentWidget({'dashboard':self.dashboard_page,'today':self.today_page,
            'plan':self.plan_page,'tasks':self.tasks_page,'projects':self.workspace_page,'reviews':self.review_page}[section])

    def update_day_title(self, *_):
        if self.section == 'today':
            today = self.today_page.date.date() == self._calendar_day
            self.page_title.setText('今天的计划' if today else '当天计划')

    def selected_date(self):
        day = None
        if self.section == 'today':
            day = self.today_page.date_iso()
        elif self.section == 'plan':
            day = self.plan_page.day.date().toString('yyyy-MM-dd')
        elif self.section == 'dashboard':
            day = self.dashboard_page.requested_day or self.dashboard_page.day
        elif self.section == 'reviews':
            day = self.review_page.date_editor.date().toString('yyyy-MM-dd')
        elif self.route_history:
            day = self.route_history[-1][1]
        return day or self._calendar_day.toString('yyyy-MM-dd')

    def navigate_day(self, section):
        """Keep a date selected in one daily view when switching to another."""
        day = self.selected_date()
        if section == 'plan':
            return self.open_plan(day)
        if section == 'today':
            return self.open_today(day)
        if section == 'progress':
            self.dashboard_page.requested_day = None if day == self._calendar_day.toString('yyyy-MM-dd') else day
        self.navigate(section)

    def navigate(self, section):
        section={'progress':'dashboard'}.get(section,section)
        if section not in PARENTS:
            return
        if section=='tasks' and not self._returning:
            self.tasks_page.show_capture()
        self._select_route(section)
        self.notice.hide()
        self.refresh()

    def review_section_changed(self, index):
        if self.section=='reviews':
            # A date selected inside the weekly chart opens the daily tab.
            # Preserve the source week before its date editor is updated.
            previous = self.review_page.scroll if index else self.review_page.week_scroll
            self._remember_route('daily' if index else 'weekly', previous.verticalScrollBar())
            self._select_route('reviews')

    def return_to_main(self):
        if not self.route_history:
            return
        key, day, position = self.route_history.pop()
        self._returning = True
        try:
            if key in ('daily','weekly'):
                self.open_review(day,key)
            elif key=='today':
                self.open_today(day)
            elif key=='plan':
                self.open_plan(day)
            else:
                if key=='progress':
                    self.dashboard_page.requested_day = None if day==self._calendar_day.toString('yyyy-MM-dd') else day
                    self.dashboard_page.restore_scroll = position
                self.navigate(key)
        finally:
            self._returning = False
        bar = self._route_scroll()
        bar.setValue(position)
        # Rebuilt lists settle after the service response. Don't scroll a page
        # the user has since left, or override their next navigation.
        if key == 'plan':
            self.plan_page.restore_scroll = position
        elif key == 'today':
            self.today_page.restore_scroll = position

    def show_intro(self):
        self.navigate('today')
        self.onboarding.show('today')

    def refresh(self):
        if not self.type_map or self.closed:
            return
        if self.section == "dashboard":
            self.dashboard_page.refresh()
        elif self.section == "today":
            self.today_page.refresh()
        elif self.section == "plan":
            self.plan_page.refresh()
        elif self.section == "tasks":
            self.tasks_page.refresh()
        elif self.section == "projects":
            self.workspace_page.refresh()
        else:
            self.review_page.refresh()

    def restricted_capabilities(self, kinds):
        return {**self.capabilities, "types": [self.type_map[kind] for kind in kinds if kind in self.type_map]}

    def create_entity(self, kind="task", parent_entity=None):
        if kind not in self.type_map:
            self.show_error({"message": "此功能尚未连接，请稍后再试。"})
            return
        initial = {"data": {"owner_id": parent_entity["id"]}} if kind == "event" and parent_entity else None
        EntityForm(self.bridge, self.restricted_capabilities([kind]), self, default_type=kind, parent_entity=None if kind == "event" else parent_entity, initial_payload=initial, on_saved=self.saved).exec()

    def edit_entity(self, entity):
        EntityForm(self.bridge, self.restricted_capabilities([entity["type"]]), self, entity=entity, on_saved=self.saved).exec()

    def saved(self, receipt=None, *, refreshed=None):
        self.notice.hide()
        self.statusBar().showMessage("记录已更新。", 4500)
        summary = (receipt or {}).get("result", {}).get("summary")
        if self.section == "reviews" and summary:
            self.review_attention = summary.get("unreported", 0) > 0
            self.update_review_indicator()
        if self.section != refreshed:
            self.refresh()

    def workspace_changed(self, receipt=None):
        self.notice.hide()
        self.statusBar().showMessage("整理已保存。", 4500)

    def edit_day(self, date):
        if (self.today_page.review_result or {}).get('has_plan'):
            self.open_plan(date)
        else:
            self.manual_plan(date)

    def open_plan(self,date):
        selected = QDate.fromString(date,'yyyy-MM-dd')
        self._select_route('plan')
        self.notice.hide()
        if self.plan_page.day.date() != selected and not self.plan_page.pending_writes():
            self.plan_page.day.setDate(selected)  # changed_day issues the only read
        else:
            self.refresh()

    def open_today(self, date):
        self._select_route('today')
        self.notice.hide()
        self.today_page.set_date(date)

    def open_all_tasks(self):
        self.navigate('tasks')
        self.tasks_page.reset_filters()
        self.tasks_page.choose_group('all')
        self.tasks_page.open_library()

    def open_owner(self,identifier):
        scopes=self.workspace_page.period_filter
        scopes.setCurrentIndex(scopes.findData('all'))
        self.open_project(identifier)

    def open_project(self, identifier=None):
        if self.section=='dashboard':
            self.dashboard_page.restore_scroll=self.dashboard_page.verticalScrollBar().value()
            scopes=self.workspace_page.period_filter
            index=scopes.findData(self.dashboard_page.term_filter.currentData())
            if index>=0:scopes.setCurrentIndex(index)
        self.navigate('projects')
        if identifier:
            generation=self.workspace_page.generation
            def loaded(result):
                if self.section=='projects' and generation==self.workspace_page.generation:
                    self.workspace_page.open_object(result['entity'])
            self.bridge.query('get',loaded,self.show_error,id=identifier)

    def open_task(self, identifier):
        def loaded(result):
            day=(self.today_page.date_iso() if self.section=='today' else
                 self.plan_page.day.date().toString('yyyy-MM-dd') if self.section=='plan'
                 else self._calendar_day.toString('yyyy-MM-dd'))
            dialog = TaskDetailDialog(self.bridge, result["entity"], self, self.edit_entity, on_saved=self.saved, business_date=day, assistants_visible=self._assistants_visible)
            self.dialogs.add(dialog)
            dialog.finished.connect(lambda _: self.dialogs.discard(dialog))
            dialog.open()
        self.bridge.query("get", loaded, self.show_error, id=identifier)

    def open_review(self, date, mode="daily"):
        self.review_page.tabs.setCurrentIndex(1 if mode == "weekly" else 0)
        if self.section != 'reviews':
            self._select_route('reviews')
        self.notice.hide()
        self.review_page.set_date(date)

    def pending_review_changed(self, pending):
        self.review_pending = bool(pending)
        self.update_review_indicator()

    def review_attention_changed(self, pending):
        self.review_attention = bool(pending)
        self.update_review_indicator()

    def update_review_indicator(self):
        pending = self.review_pending or self.review_attention
        button=self.context_actions['daily']
        button.setText('每日复盘  ·' if pending else '每日复盘')
        button.setToolTip('有待保存的选择' if self.review_pending else '当天仍有待核对事项' if self.review_attention else '查看并更正结果')
        self.nav_buttons['today'].setText('今天  ·' if self.review_pending else '今天')

    def plan_with_codex(self, date, has_plan):
        verb = "调整" if has_plan else "生成"
        prompt = f"请为 {date} {verb}每日计划。请先使用已保存的任务和固定安排，直接给出可保存的计划。时间或精力不确定时先按先后顺序安排少量重点，不猜钟点；保留休息与缓冲。只有确实无法继续时才问一个必要问题，其他缺口作为提醒保留。"
        self.open_assistance(prompt=prompt, date=date, scope={"kind":"daily_plan","date":date}, intent="daily_plan")

    def open_timetable(self, day=None):
        from .gui_timetable import TimetableDialog
        dialog = TimetableDialog(self.bridge, self, on_saved=self.saved, business_date=day or self._calendar_day.toString('yyyy-MM-dd'))
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def manual_plan(self, date, task_ids=None):
        PlanDialog(self.bridge, self, self.saved, date=QDate.fromString(date, "yyyy-MM-dd"), task_ids=task_ids).exec()

    def review_handoff(self, prompt):
        import re
        match=re.search(r'\b\d{4}-\d{2}-\d{2}\b',prompt)
        day=match.group(0) if match else self._calendar_day.toString('yyyy-MM-dd')
        kind='weekly_review' if self.review_page.tabs.currentIndex()==1 else 'daily_review'
        self.open_assistance(prompt=prompt, date=day, scope={'kind':kind,'date':day})

    def workspace_assistance(self, entity, organize=False, intent=None, note_id=None):
        scope={'kind':'course' if entity['type']=='course' else 'object','entity_id':entity['id']}
        if note_id is not None:
            self.open_assistance(context_entities=[entity],scope=scope,intent='course_notes',note_id=note_id)
            return
        if not organize and intent != 'course_notes':
            self.open_assistance(context_entities=[entity],scope=scope)
            return
        prompt=(f"请整理“{entity['title']}”的当前资料。提取原文已写明的课程介绍、评分组成及百分权重、里程碑、固定日程、每周安排。"
                "列出依据的资料和页码，已有相同信息不要重复创建；变更请更新原记录。评分权重不是成绩。"
                "周次转日期必须有明确学期锚点；日期、时间和规则缺失时向我提问，不要猜。每条候选保留原文来源，先给我核对。")
        if intent == 'course_notes':
            prompt = f"请按课程笔记规范整理“{entity['title']}”本轮选定的课件，先给我看笔记草稿。"
        def loaded(result):
            if result.get('total',0)>12:
                self.open_assistance(prompt=prompt+' 当前资料较多，请先选择这次需要整理的附件。',context_entities=[entity],scope=scope,source_ids=[],intent=intent)
                return
            identifiers=[item['id'] for item in result.get('items',[]) if item['type'] in {'asset','artifact'}]
            if not identifiers:
                self.show_error({'message':'先在这个课程中添加课件、通知、邮件或截图，再整理课程信息。'})
                return
            self.open_assistance(prompt=prompt,context_entities=[entity],scope=scope,source_ids=identifiers,auto_send=True,intent=intent)
        self.bridge.query('sources',loaded,self.show_error,owner_id=entity['id'],limit=13)

    def open_assistance(self, prompt='', date=None, context_entities=None, intent=None, scope=None, source_ids=None, auto_send=False, note_id=None):
        dialog=AssistanceDialog(self.bridge,self,prompt=prompt,on_saved=self.saved,
            context_entities=context_entities or [],scope=scope or {'kind':'general'},
            business_date=date,source_ids=source_ids,auto_send=auto_send,intent=intent,note_id=note_id,
            on_open_settings=lambda:self.open_settings(page='Codex 协助'))
        dialog.exec()

    def open_settings(self, *_args, page=None, timetable_id=None, chart_key=None):
        if page in {'日常习惯', '复盘时间'}:
            return self.open_habits(reminders=page == '复盘时间')
        dialog=SettingsDialog(self.bridge,self.capabilities,self.data_dir,self,self.load_capabilities)
        if timetable_id:dialog.timetable_settings.select_timetable(timetable_id)
        if page:
            for index in range(dialog.tabs.count()):
                if dialog.tabs.tabText(index)==page:dialog.tabs.setCurrentIndex(index)
        if chart_key:
            dialog.focus_chart(chart_key)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            self.check_backup_health()

    def open_habits(self, *_args, reminders=False):
        from .gui_workflows import HabitsDialog
        dialog = HabitsDialog(self.bridge, self.capabilities, self, on_saved=lambda *_: self.load_capabilities())
        if reminders:
            dialog.habits.show_reminders()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def open_update(self):
        from .gui_update import UpdateDialog
        dialog = UpdateDialog(self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def open_jobs(self):
        from .gui_workflows import JobsDialog
        dialog = JobsDialog(self.bridge, self, on_changed=self.saved)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def refresh_assistant_activity(self):
        if self.closed:
            return
        if self._assistant_activity_pending:
            self._assistant_activity_again = True
            return
        self._assistant_activity_pending = True
        def finish():
            self._assistant_activity_pending = False
            if self._assistant_activity_again:
                self._assistant_activity_again = False
                self.refresh_assistant_activity()
        def loaded(result):
            if self.closed:
                finish()
                return
            active, awaiting = result['active'], result['awaiting_review']
            self.today_page.set_changes(result.get('changes',[]),self.open_change)
            self._assistant_work_pending = bool(active or awaiting)
            self.jobs_button.setText(f'助手：{active} 项处理中 · {awaiting} 项待核对' if active or awaiting else '助手处理记录')
            self.jobs_button.setVisible(self._assistant_work_pending)
            finish()
        def failed(_error):
            # An optional status read must not interrupt manual work.
            finish()
        self.bridge.query('assistant_activity', loaded, failed)

    def open_change(self, identifier):
        from .gui_changes import ChangeDialog
        def saved(receipt):
            self.saved(receipt)
            self.refresh_assistant_activity()
        dialog=ChangeDialog(self.bridge,identifier,self,on_saved=saved,on_jobs=self.open_jobs)
        self.dialogs.add(dialog)
        dialog.finished.connect(lambda _:self.dialogs.discard(dialog))
        dialog.open()

    def activate_from_tray(self, command='show'):
        if self.closed:
            return
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        if command == 'update':
            self.open_update()
        elif command == 'exit':
            from .gui_shutdown import request_exit
            request_exit(self)

    def focus_search(self):
        self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_input.selectAll()

    def search(self):
        if self.search_dialog is not None and self.search_dialog.isVisible():
            self.search_dialog.search.setText(self.search_input.text())
            self.search_dialog.load()
            self.search_dialog.raise_()
            self.search_dialog.activateWindow()
            return
        def selected(entity):
            if entity["type"] in {"task", "note", "milestone", "topic"}:
                self.open_task(entity["id"])
            else:
                self.navigate("projects")
                self.workspace_page.open_object(entity)
        dialog = SearchDialog(self.bridge, self, selected, initial_text=self.search_input.text())
        self.search_dialog = dialog
        self.dialogs.add(dialog)
        def finished(_result):
            self.search_input.setText(dialog.search.text())
            self.dialogs.discard(dialog)
            if self.search_dialog is dialog:
                self.search_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(finished)
        dialog.open()

    def show_background_health(self, health):
        messages = []
        for name, label in (('worker', '后台任务'), ('scheduler', '提醒调度')):
            state = health.get(name, {})
            failures = state.get('consecutive_failures', 0)
            if failures < 3:
                continue
            stamp = state.get('last_success')
            last = (dt.datetime.fromisoformat(stamp).astimezone().strftime('%m-%d %H:%M:%S')
                    if stamp else '尚无成功记录')
            messages.append(f"{label}连续失败 {failures} 次，正在重试。上次正常时间 {last}（{state['last_error']}）")
        self.background_notice.setText('\n'.join(messages))
        self.background_notice.setVisible(bool(messages))

    def _poll_tick(self):
        interval = 1000 if self.isVisible() and not self.isMinimized() else 5000
        if self.poll.interval() != interval:
            self.poll.setInterval(interval)
        self.poll_changes()

    def poll_changes(self):
        if self.closed or self.poll_pending or not self.type_map or self.change_cursor is None:
            return
        calendar_day, minute = clock_snapshot(self._business_timezone)
        clock_changed = minute != self._clock_minute
        self._clock_minute = minute
        if calendar_day != self._calendar_day:
            previous = self._calendar_day
            self._calendar_day = calendar_day
            if self.today_page.date.date() == previous:
                self.today_page.date.setDate(calendar_day)
            board=getattr(self,"plan_page",None)
            if board and board.day.date()==previous and not board.pending_writes():
                board.day.setDate(calendar_day)
            clock_changed = True
        self.poll_pending = True
        def loaded(result):
            self.poll_pending = False
            self.change_cursor = result.get("cursor", self.change_cursor)
            self.change_epoch = result.get("epoch", self.bridge.epoch)
            if "background" in result:
                self.show_background_health(result["background"])
            if result.get("items") or result.get("reset_required") or clock_changed and self.section in {"dashboard", "today", "tasks", "plan"}:
                if result.get("reset_required") or any(item.get("action")=="settings" for item in result.get("items",[])):
                    self.load_display_preferences()
                if (clock_changed or result.get('reset_required') or self.section != 'today'
                        or self.today_page.displayed_snapshot != (result.get('epoch'),result.get('revision'))):
                    self.refresh()
                self.refresh_assistant_activity()
        def failed(error):
            self.poll_pending = False
            self.show_error(error)
        self.bridge.query("changes", loaded, failed, after=self.change_cursor,
                          epoch=getattr(self, "change_epoch", self.bridge.epoch), limit=100)

    def _close_owned_dialogs(self):
        """Let each owned editor decide whether its work can be discarded.

        Qt closing a parent window does not consult each child dialog's custom
        reject guard. Keep the service usable until every dialog has consented.
        """
        from shiboken6 import isValid
        dialogs = [dialog for dialog in self.findChildren(QDialog)
                   if isValid(dialog) and dialog.isVisible() and dialog.isWindow()]
        confirmations = [dialog for dialog in dialogs if isinstance(dialog, QMessageBox)]
        if confirmations:
            confirmations[-1].raise_(); confirmations[-1].activateWindow()
            return False
        def depth(dialog):
            count, parent = 0, dialog.parentWidget()
            while parent is not None and parent is not self:
                count += 1; parent = parent.parentWidget()
            return count
        for dialog in sorted(dialogs, key=depth, reverse=True):
            if not isValid(dialog) or not dialog.isVisible(): continue
            dialog.close()
            if isValid(dialog) and dialog.isVisible():
                dialog.raise_(); dialog.activateWindow()
                return False
        return not any(isValid(dialog) and dialog.isVisible() and dialog.isWindow()
                       for dialog in self.findChildren(QDialog))

    def closeEvent(self, event):
        if self._stopping_workers:
            if self.bridge.close(timeout_ms=0) and self.codex_connection.close(timeout_ms=0):
                self._close_timer.stop()
                event.accept()
            else:
                event.ignore()
            return
        if self.plan_page.pending_writes() or self.tasks_page.pending_writes() or (hasattr(self.today_page, 'pending_writes') and self.today_page.pending_writes()):
            self.notice.setText('正在保存任务，请等待结果后再关闭；保存失败时会保留输入。')
            self.notice.show()
            event.ignore()
            return
        if not self._close_owned_dialogs():
            self.notice.setText('请先处理打开窗口中未保存的内容或待核对结果，再关闭主窗口。')
            self.notice.show(); event.ignore()
            return
        if hasattr(self.today_page, 'quick_input') and self.today_page.quick_input.text().strip() and not self.close_requested:
            answer = QMessageBox.question(self, '当天任务尚未保存', '要放弃当天快速输入中的文字并关闭吗？', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore(); return
            self.today_page.quick_input.clear()
        if self.tasks_page.quick_input.text().strip() and not self.tasks_page.quick_pending and not self.close_requested:
            choice = QMessageBox.question(self, '任务尚未保存', '快速记录中仍有文字。要放弃这些输入并关闭窗口吗？', QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if choice != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.tasks_page.quick_input.clear()
        if self.review_pending and not self.close_requested:
            choice = QMessageBox.question(self, "仍有未确认的复盘选择", "本次选择尚未保存。要关闭窗口并放弃这些选择吗？", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if choice != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.review_pending = False
        self.closed = True
        self.onboarding.stop()
        self.poll.stop()
        self.codex_connection.request_stop()
        if self.bridge.callbacks:
            self.close_requested = True
            self.notice.setText("等待本次读取或保存结束后自动关闭。")
            self.notice.show()
            event.ignore()
            return
        # Complete widget changes and signal registration before either worker
        # starts destroying its QObjects. Its destructor can need the Python GIL
        # while holding Qt's connection mutex.
        self.close_requested = self._stopping_workers = True
        self.notice.setText("正在等待后台连接退出，然后自动关闭。")
        self.notice.show()
        self._close_timer.start()
        if not self.bridge.close(timeout_ms=0) or not self.codex_connection.close(timeout_ms=0):
            event.ignore()
            return
        self._close_timer.stop()
        event.accept()


def run(data_dir, argv=None, *, show_update=False):
    from .branding import set_windows_identity, configure_application
    from .data_space import require_channel_dir
    data_dir = require_channel_dir(data_dir)
    set_windows_identity()
    app = QApplication.instance() or QApplication(argv or [])
    configure_application(app)
    from .gui_instance import WindowInstance, notify_window
    instance = WindowInstance(data_dir, app)
    if not instance.acquire():
        command = 'update' if show_update else 'show'
        if not notify_window(data_dir, command):
            QMessageBox.information(None, APP_NAME, '已有窗口正在启动或退出，请稍后重试。')
        return 0
    manager = install_gui_gc(app)
    app.setStyle("Fusion")
    configure_palette(app)
    window = MainWindow(data_dir)
    instance.requested.connect(window.activate_from_tray)
    window.show()
    if show_update:
        QTimer.singleShot(0, window.open_update)
    result = app.exec()
    # Direct application.exit() can bypass Quit events. Keep Qt objects alive
    # and continue owner-thread collection until bounded client calls finish.
    while not manager.shutdown():
        app.processEvents()
        manager.poll()
        QThread.msleep(10)
    instance.close()
    return result
