"""Short, read-only tours anchored to the real controls of each workspace."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QHBoxLayout, QLabel, QMenu, QPushButton
from shiboken6 import isValid

from .gui_onboarding_overlay import TourStep


def first_visible(*widgets):
    return next((widget for widget in widgets
                 if widget is not None and isValid(widget) and widget.isVisible()), None)


def visible_button(container, *labels):
    """Resolve rebuilt page controls at each step, without activating them."""
    buttons = container.findChildren(QPushButton)
    for text in labels:
        target = first_visible(*(button for button in buttons if button.text() == text))
        if target is not None:
            return target
    return None


def discussion_result_target(dialog):
    cards = list(dialog.cards.values())
    return first_visible(dialog.apply,
                         *(card.proposal_heading for card in reversed(cards)),
                         *(card.author for card in reversed(cards)),
                         *dialog.empty_history.findChildren(QLabel), dialog.status)


def editor_information_target(dialog):
    properties = getattr(dialog, 'task_properties', None)
    buttons = properties.findChildren(QPushButton) if properties is not None and isValid(properties) else []
    return first_visible(*buttons, *(getattr(field, 'enabled', None) for field in dialog.fields.values()),
                         *(getattr(field, 'editor', None) for field in dialog.fields.values()), dialog.more_fields)


def install_main_tutorials(window):
    manager = window.onboarding
    ready = window.onboarding_ready
    page = window.dashboard_page
    manager.watch('dashboard', page, lambda: [
        TourStep(page.date, '查看进度', '这里按当天和本周汇总已保存的进展。未反馈与未完成分开统计。'),
        TourStep(window.context_actions['projects'], '从进展到资料', '查看各学期的课程与项目，打开任务、笔记和原件。'),
        TourStep(window.context_actions['weekly'], '回看一周', '打开每周回顾，再点具体日期查看记录。'),
        TourStep(window.search_input, '按名称查找', 'Ctrl+K 聚焦搜索，输入名称后按 Enter。'),
    ], host=window, ready=ready)
    today = window.today_page
    manager.watch('today', today, lambda: [
        TourStep(today.date, '先确认要安排的日期', '切换日期后，这里会显示那一天的计划与固定安排。可以补记过去，也可以提前安排。'),
        TourStep(today.pick_button, '加入已有任务', '选择已记录的任务即可加入当天。需要手动录入时，在当天操作里展开输入框。'),
        TourStep(lambda: first_visible(*today.plan_box.findChildren(QPushButton, 'ReviewChoice'), today.manual_button), '跟进当天计划', '没有计划时点“创建计划”。按实际情况点“完成”或“未完成”，保存后当天数字和周图会一起更新。点“每日复盘”可补录或更正。'),
        TourStep(window.nav_buttons['plan'], '调整计划', '点“编辑计划”安排任务，或直接调整顺序、日期和估时。点“查看与跟进”回到当天。'),
        TourStep(window.nav_buttons['progress'], '查看进度', '点“每日完成进度”中的日期可查看当天计划。这里也能进入项目、课程和每周回顾。'),
        TourStep(window.settings_button, '切换页面与返回', '复盘、回顾、任务、课程、课表和习惯都在左侧。点左上角的返回按钮或按 Alt+← 回到上一页。打开设置可查看使用指南、Codex 协助、备份和版本信息。'),
    ], host=window, ready=ready)
    board=window.plan_page
    manager.watch('schedule',board,lambda:[
        TourStep(board.day,'按天核对负荷','切换日期查看当天的固定安排、估时与剩余容量。未估时任务单独标出。'),
        TourStep(board.tasks,'调整已安排的任务','点选任务再调整日期、顺序或预计用时。查看前后负荷后确认，保留已有反馈。'),
        TourStep(board.waiting,'从已有任务中选择','选择未排入这天的任务并点加入当天。全部任务中可以筛选、拆分和批量录入。'),
    ],host=window,ready=ready)
    tasks = window.tasks_page
    manager.watch('tasks', tasks, lambda: [
        TourStep(lambda: first_visible(tasks.quick_input, tasks.search_input), '先记下来，再按需查找', '输入标题即可记录。下方任务库可以查找任务，记录后需手动加入今天。'),
        TourStep(lambda: first_visible(tasks.group_picker, tasks.library_button), '筛选和安排任务', '直接点任务行的“加入今天”。用“展开筛选与排序”集中整理，返回后保留筛选条件。'),
        TourStep(lambda: first_visible(tasks.batch_button, tasks.open_button), '一次记多项或拆分大任务', '一次添加多个任务只建立任务记录，保存后再选择是否安排到某天。拆分会创建可单独处理的子任务，两种窗口都有独立使用说明。'),
    ], host=window, ready=ready)
    workspace = window.workspace_page
    manager.watch('projects', workspace, lambda: [
        TourStep(lambda: first_visible(workspace.expand_directory_button, *workspace.directory_panel.findChildren(QLabel, 'SectionHeading')), '按归属整理事项', '在标题下方展开目录，选择项目或课程；目录收起时先点击“展开目录”。拖动事项会修改真实归属。'),
        TourStep(lambda: visible_button(workspace.content, '＋ 添加', '新建项目', '新建课程'), '任务和资料放在所属事项里', '打开项目或课程后，通过“＋ 添加”加入任务、资料、笔记或日程。还没有所属事项时，可以先新建；各列表底部支持翻页。'),
        TourStep(window.create_button, '新建项目或课程', '从侧栏直接点新建，选择项目或课程，再进入详情补充任务和资料。'),
    ], host=window, ready=ready)
    review = window.review_page
    manager.watch('review.daily', review.daily_tab, lambda: [
        TourStep(review.date_editor, '按日期复盘', '选择要复盘的日期。这里使用已保存的计划、固定安排和执行反馈。'),
        TourStep(lambda: first_visible(*review.rows.findChildren(QPushButton, 'ReviewChoice'), review.feedback_button), '只填写已知的实际情况', '列表中有事项时，按实际情况选择结果；没有选择的项目仍是未反馈。没有当天计划时，可用“记录实际情况”补充已知事实。'),
        TourStep(review.feedback_button, '没有计划也能记录', '选择已有事项记录真实情况，或写下当天小结；不会自动补造计划。'),
        TourStep(lambda: first_visible(review.confirm_button, review.feedback_button), '核对后保存实际结果', '有计划事项时，本页选择需点击“确认所选结果”才会保存；没有计划时，先打开“记录实际情况”，在记录窗口核对并保存。切到“每周回顾”可查看已保存的变化。'),
    ], host=window, ready=ready)
    manager.watch('review.weekly', review.weekly_tab, lambda: [
        TourStep(review.date_editor, '查看所选日期所在的一周', '每周回顾汇总已保存的反馈，不会把未反馈自动算作失败。'),
        TourStep(lambda: first_visible(*review.week_days.findChildren(QPushButton), review.date_editor), '从每周回顾回到某一天', '图表中的日期按钮可以打开那一天的每日复盘；尚未读取图表时也可先选择日期。图表形式可通过旁边的“图表样式”调整。'),
    ], host=window, ready=ready)


def install_dialog_tutorial(dialog, kind):
    """Also works for dialogs opened by nested workspace controls."""
    ancestor = dialog.parentWidget()
    while ancestor is not None and not hasattr(ancestor, 'onboarding'):
        ancestor = ancestor.parentWidget()
    if ancestor is None:
        return
    manager = ancestor.onboarding
    if kind == 'settings':
        _settings_tutorials(dialog, manager)
    else:
        steps = _dialog_steps(dialog, kind)
        if steps is None:
            return
        manager.watch(kind, dialog, steps, host=dialog)
    _add_dialog_help(dialog, manager, ancestor if kind == 'settings' else None)


def _add_dialog_help(dialog, manager, main=None):
    if main is not None:
        from .gui_menu import MenuButton
        guide = MenuButton('使用指南', dialog)
        menu = QMenu('使用指南', guide)
        guide.setMenu(menu)
        menu.addAction('介绍当前设置页', manager.show_current)
        menu.addAction('重看主窗口当前页', lambda: dialog.leave_for(manager.show_current))
        menu.addAction('查看入门导览', lambda: dialog.leave_for(main.show_intro))
        menu.addSeparator()
        automatic = menu.addAction('自动介绍新面板')
        automatic.setCheckable(True)
        automatic.setChecked(manager.automatic)
        automatic.toggled.connect(manager.set_automatic)
        manager.automatic_changed.connect(automatic.setChecked)
    else:
        guide = QPushButton('使用指南', dialog)
        guide.setToolTip('重新查看当前面板的介绍')
        guide.clicked.connect(manager.show_current)
    guide.setObjectName('QuietButton')
    guide.setAutoDefault(False)
    dialog.guide_button = guide
    layout = dialog.layout()
    first = layout.itemAt(0)
    if first and isinstance(first.layout(), QHBoxLayout):
        first.layout().addWidget(guide)
    else:
        row = QHBoxLayout()
        if first and isinstance(first.widget(), QLabel):
            heading = layout.takeAt(0).widget()
            row.addWidget(heading, 1)
        else:
            row.addStretch()
        row.addWidget(guide, alignment=Qt.AlignmentFlag.AlignRight)
        layout.insertLayout(0, row)


def _dialog_steps(dialog, kind):
    if kind == 'habits':
        return lambda: [
            TourStep(dialog.habits.reminder_toggle, '安排复盘提醒', '设置每日复盘和每周回顾提醒。保存后在后台运行时提示；电脑关闭期间不会执行。'),
            TourStep(dialog.habits.prep_toggle, '按需要设置准备工作', '课前或截止前的准备规则先预览日期再保存；不需要这些规则时可以留空。'),
            TourStep(dialog.habits.new_kind, '你想设置什么？', '选择安排习惯、每天最多安排多久、不排任务的时段或日期提醒。选中后，下方会解释用途并给出例子，再点“填写这项设置”。'),
        ]
    if kind == 'plan':
        return lambda: [
            TourStep(dialog.mode, '选择这一天的安排方式', '先核对日期，再选择常规、低精力、只排先后或休息。具体时间可以留空。'),
            TourStep(dialog.add_candidate_button, '从已有任务中挑选', '先在上方列表勾选任务，再点击“加入勾选任务”。没有任务时可先使用“新建任务”；安排已有任务不会重复新建一份。'),
            TourStep(lambda: dialog.table.horizontalHeader(), '一行是一项具体安排', '下方每一行是一项安排，可调整先后和时间；完成标准只读，需要修改时编辑源任务。草稿按日期保留，保存时核对原计划版本。'),
            TourStep(dialog.buttons.button(QDialogButtonBox.StandardButton.Save), '核对后保存当天计划', '保存会更新所选日期的安排；已有完成记录会保留。退出引导不会替你保存，也不会清空草稿。'),
        ]
    if kind == 'discussion':
        return lambda: [
            TourStep(dialog.scope_label, '每次讨论有对应的事项', '这里显示日期或事项范围。从同一入口回来，可以继续这次讨论。调整计划时请说清楚要改变的内容。'),
            TourStep(dialog.prompt, '补充要求和实际情况', '在这里输入消息。Enter 发送，Shift + Enter 换行；“＋ 附件”可选择要参考的资料。'),
            TourStep(lambda: discussion_result_target(dialog), '区分回复与已保存的结果', '对话会显示回复和候选变更；还没有消息时会显示开始讨论的提示。收到候选不代表已修改计划，请核对具体变更后再保存。'),
            TourStep(lambda: first_visible(dialog.open_codex, dialog.desktop_connection_note, dialog.status), '查看连接和同一次讨论', '连接状态会显示在讨论窗口。“在 Codex 查看”出现后，可以打开关联会话；打开会话本身不会再次发送任务。'),
        ]
    if kind == 'timetable':
        return lambda: [
            TourStep(dialog.week_date, '先选择要查看的一周', '按日期和课表筛选已经登记的固定安排。'),
            TourStep(dialog.manage_button, '导入并核对课表', '导入课表资料，核对课程时段后保存。需要时也可以手动维护课程时段。'),
            TourStep(lambda: first_visible(*dialog.grid.blocks, dialog.selector), '固定安排提供每周框架', '选择课表后查看固定时段；有课程格子时可点击修改原日程，重复安排的修改可能作用于整个系列。每日计划另行安排。'),
        ]
    if kind == 'editor':
        return lambda: [
            TourStep(dialog.title_edit, '给事项一个明确的名称', '任务最好写成可以执行和检查的具体动作。项目、课程等则用便于查找的名称。'),
            TourStep(lambda: editor_information_target(dialog), '按需补充信息', '任务的日期、用时可点击展开填写，留空表示未知。完成标准直接填写；其他字段在“更多信息”中查看。' if dialog.type_box.currentData() == 'task' else '勾选字段旁的小方框后填写已知信息，其他字段可直接填写。更多信息可以按需展开。'),
            TourStep(dialog.buttons.button(QDialogButtonBox.StandardButton.Save), '确认内容后保存', '点击保存才会写入记录。教程不会填写字段、提交表单或修改你的草稿。'),
        ]
    return None


def _settings_tutorials(dialog, manager):
    tours = {
        '显示': ('display', lambda: [
            TourStep(dialog.theme_picker, '选适合自己的显示方式', '明暗模式与强调色可以分别选择，下方提供外观预览；也可以调整字体和字号。'),
            TourStep(lambda: dialog.chart_pickers.get(dialog._chart_preview_key, dialog.weekly_chart_style), '每处图表单独选择', '每个下拉框对应一个位置，选择后会显示虚构预览。进度、反馈和每周回顾可分别设置；保存不会改变业务数据。'),
            TourStep(dialog.chart_save, '保存后应用显示偏好', '明暗、强调色、字号和各处图表形式在保存后应用到已经打开的窗口。'),
        ]),
        '课表': ('timetable', lambda: [
            TourStep(dialog.timetable_settings.scope, '先选择要维护的课表', '这里可选择新课表的默认设置，或已有课表。下方维护时区和教学周规则；未明确的信息先保留待核对，再根据依据补充。'),
        ]),
        'Codex 协助': ('codex', lambda: [
            TourStep(dialog.show_assistants, '按需显示助手入口', '可以单独控制各面板的助手操作入口；保存入口显示不会启用或调用 Codex。'),
            TourStep(dialog.ai_enabled, '启用本机 Codex 协助', '先在本机 Codex 完成登录，再启用协助、选择处理方式并保存设置。'),
            TourStep(dialog.ai_mode, '选择在哪里处理', '“在 Codex 桌面同步显示”关联桌面会话；“仅在管理软件中处理”使用独立处理方式。'),
            TourStep(lambda: first_visible(dialog.codex_bridge_start, dialog.ai_save), '保存设置，再核对实际连接', '先保存所选处理方式。在 Codex 桌面同步显示时，可点击“连接 Codex”并核对实时状态；仅在管理软件中处理时，从讨论窗口发送，回复不保证同步到 Codex 桌面。'),
        ]),
        '数据与高级': ('data', lambda: [
            TourStep(dialog.backup_button, '保留和备份自己的资料', '点击“创建增量备份”并选择备份目录。同一目录会复用已保存的文件。查看演练时间和覆盖情况，再按需核验或恢复到新目录。'),
        ]),
    }
    for index in range(dialog.tabs.count()):
        title = dialog.tabs.tabText(index)
        if title in tours:
            suffix, factory = tours[title]
            manager.watch('settings.' + suffix, dialog.tabs.widget(index), factory, host=dialog)
