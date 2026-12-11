"""Hierarchy tree, progress and note presentation controls."""
from __future__ import annotations

from PySide6.QtCore import QDate, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QPushButton, QProxyStyle, QStyle,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QTextBrowser
)
from .gui_forms import label_type
from .gui_theme import color, bind_theme
from .gui_progress import AnimatedProgressBar


BASE_TYPES = ("task", "project", "course", "activity", "domain", "goal")
TREE_TYPES = (*BASE_TYPES, "phase", "milestone", "topic", "note")
CONTAINERS = {"domain", "project", "course", "activity", "phase", "task", "note"}
TYPE_MARKS = {"domain": "域", "project": "项", "course": "课", "activity": "活", "goal": "目", "phase": "阶", "milestone": "里", "topic": "知", "task": "·", "note": "记"}


def make_button(text, callback=None, primary=False, *, parent=None):
    result = QPushButton(text, parent)
    if callback:
        result.clicked.connect(callback)
    if primary:
        result.setObjectName("Primary")
    return result


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget:
            widget.hide()
            widget.deleteLater()
        elif item.layout():
            clear_layout(item.layout())


def plain_label(text, name=None):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(True)
    if name:
        result.setObjectName(name)
    return result


class CountProgress(QFrame):
    """A count of confirmed task outcomes; never a time or mastery percentage."""
    def __init__(self, parent=None, *, reveal_scope=None, reveal_key='progress'):
        super().__init__(parent)
        self.setObjectName("ProgressCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        top = QHBoxLayout()
        self.title = plain_label("任务进展", "SectionHeading")
        self.count = plain_label("尚无可计算进度", "Quiet")
        top.addWidget(self.title, 1)
        top.addWidget(self.count)
        layout.addLayout(top)
        self.bar = AnimatedProgressBar(reveal_scope=reveal_scope, reveal_key=reveal_key)
        self.bar.setFixedHeight(7)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.explanation = plain_label("", "Quiet")
        layout.addWidget(self.explanation)
        self.set_counts(None)

    def set_counts(self, summary):
        summary = summary or {}
        total = summary.get("total_tasks", summary.get("total"))
        done = summary.get("done_tasks", summary.get("done"))
        incomplete = summary.get("incomplete_tasks", summary.get("incomplete"))
        unknown = summary.get("unknown_tasks", summary.get("unreported", summary.get("unknown")))
        self.total, self.done, self.unknown = total, done, unknown
        if type(total) is not int or total < 0 or type(done) is not int or done < 0 or done > total:
            self.bar.hide()
            self.count.setText("尚无可计算进度")
            self.explanation.setText("有明确任务范围和完成记录后，在这里显示进展。")
            return
        if total == 0:
            self.bar.hide()
            self.count.setText("还没有任务")
            self.explanation.setText("添加第一项任务后，这里会显示任务条目的完成情况。")
            return
        if summary.get('fixed_scheduled'):
            reported=total-(unknown or 0)
            self.count.setText(f"已反馈 {reported} / {total} 项")
            self.bar.setRange(0,total);self.bar.setValue(reported);self.bar.show()
            self.explanation.setText(f"已参加 {summary.get('attended',0)} 次 · 未参加 {summary.get('absent',0)} 次 · 仍需补课 {summary.get('catchup_needed',0)} 次。出勤不等于学习完成。")
            return
        self.count.setText(f"明确完成 {done} / {total} 项")
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        self.bar.show()
        parts = []
        if type(incomplete) is int and incomplete:
            parts.append(f"{incomplete} 项明确未完成")
        if type(unknown) is int and unknown:
            parts.append(f"{unknown} 项尚未反馈")
        elif unknown is None:
            parts.append("其余任务的反馈覆盖情况待确认")
        self.explanation.setText(" · ".join(parts) or "全部任务均有明确完成记录")


class HierarchyBranchStyle(QProxyStyle):
    def __init__(self):
        super().__init__("Fusion")

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QStyle.PrimitiveElement.PE_IndicatorBranch:
            if option.state & QStyle.StateFlag.State_Children:
                center = option.rect.center()
                x, y = center.x(), center.y()
                path = QPainterPath()
                if option.state & QStyle.StateFlag.State_Open:
                    path.moveTo(x - 4, y - 2)
                    path.lineTo(x + 4, y - 2)
                    path.lineTo(x, y + 3)
                else:
                    path.moveTo(x - 2, y - 4)
                    path.lineTo(x + 3, y)
                    path.lineTo(x - 2, y + 4)
                path.closeSubpath()
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(color("muted")))
                painter.drawPath(path)
                painter.restore()
            return
        super().drawPrimitive(element, option, painter, widget)


class HierarchyTree(QTreeWidget):
    object_selected = Signal(object)
    changed = Signal(object)
    error = Signal(object)

    def __init__(self, bridge, parent=None):
        super().__init__(parent)
        self.bridge = bridge
        self.type_map = {}
        self.generation = 0
        self._loading = set()
        self._expanded = set()
        self._selected_id = None
        self.setObjectName("WorkspaceTree")
        self.branch_style = HierarchyBranchStyle()
        self.branch_style.setParent(self)
        self.setStyle(self.branch_style)
        self.setHeaderHidden(True)
        self.setColumnCount(1)
        self.setIndentation(18)
        self.setAnimated(True)
        self.setUniformRowHeights(True)
        self.setMinimumWidth(228)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.itemExpanded.connect(self._expanded_item)
        self.itemClicked.connect(self._clicked)
        bind_theme(self, self.resize_rows)

    def resize_rows(self):
        for item in self.iter_items(): item.setSizeHint(0, QSize(210, max(39, self.fontMetrics().height() + 20)))
        self.doItemsLayout()

    def set_types(self, type_map):
        self.type_map = type_map
        self.refresh()

    def refresh(self):
        self._expanded = {item.data(0, Qt.ItemDataRole.UserRole)["id"] for item in self.iter_items() if item.isExpanded() and item.data(0, Qt.ItemDataRole.UserRole) and "id" in item.data(0, Qt.ItemDataRole.UserRole)}
        current = self.currentItem()
        if current and current.data(0, Qt.ItemDataRole.UserRole):
            self._selected_id = current.data(0, Qt.ItemDataRole.UserRole).get("id")
        self.generation += 1
        self._loading.clear()
        self.clear()
        self.load_children(None)

    def iter_items(self, parent=None):
        count = parent.childCount() if parent else self.topLevelItemCount()
        for index in range(count):
            item = parent.child(index) if parent else self.topLevelItem(index)
            yield item
            yield from self.iter_items(item)

    def load_children(self, parent_item, offset=0):
        parent_entity = parent_item.data(0, Qt.ItemDataRole.UserRole) if parent_item else None
        identifier = parent_entity.get("id") if parent_entity else None
        key = (identifier, offset)
        if key in self._loading:
            return
        self._loading.add(key)
        generation = self.generation
        def loaded(result):
            self._loading.discard(key)
            if generation != self.generation:
                return
            if parent_item and offset == 0:
                parent_item.takeChildren()
                parent_item.setData(0, Qt.ItemDataRole.UserRole + 1, True)
            for entity in result.get("items", []):
                item = QTreeWidgetItem()
                definition = self.type_map.get(entity["type"], {})
                item.setText(0, f"{TYPE_MARKS.get(entity['type'], '·')}  {entity['title']}")
                item.setToolTip(0, definition.get("label", label_type(entity["type"])) + " · " + entity["title"])
                item.setData(0, Qt.ItemDataRole.UserRole, entity)
                item.setSizeHint(0, QSize(210, max(39, self.fontMetrics().height() + 20)))
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled
                if entity["type"] in CONTAINERS or any(entity["type"] in other.get("parent_types", []) for other in self.type_map.values()):
                    flags |= Qt.ItemFlag.ItemIsDropEnabled
                    item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                if definition.get("read_only"):
                    flags &= ~Qt.ItemFlag.ItemIsDragEnabled
                item.setFlags(flags)
                if parent_item:
                    parent_item.addChild(item)
                else:
                    self.addTopLevelItem(item)
                if entity["id"] == self._selected_id:
                    self.setCurrentItem(item)
                if entity["id"] in self._expanded:
                    item.setExpanded(True)
            next_offset = result.get("next_offset")
            if next_offset is not None:
                more = QTreeWidgetItem(["载入更多…"])
                more.setData(0, Qt.ItemDataRole.UserRole, {"_page": next_offset, "_parent_id": identifier})
                more.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                more.setSizeHint(0, QSize(210, max(37, self.fontMetrics().height() + 20)))
                (parent_item.addChild if parent_item else self.addTopLevelItem)(more)
            if parent_item and parent_item.childCount() == 0:
                parent_item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator)
        def failed(error):
            self._loading.discard(key)
            if generation == self.generation:
                self.error.emit(error)
        types = [kind for kind, definition in self.type_map.items() if kind in TREE_TYPES or definition.get("module") not in (None, "builtin")]
        self.bridge.query("list", loaded, failed, parent_id=identifier, types=types, limit=100, offset=offset, term_scope=getattr(self,"term_scope","current"))

    def _expanded_item(self, item):
        if not item.data(0, Qt.ItemDataRole.UserRole + 1):
            self.load_children(item)

    def _clicked(self, item, column):
        entity = item.data(0, Qt.ItemDataRole.UserRole)
        if not entity:
            return
        if "_page" in entity:
            parent = item.parent()
            index = parent.indexOfChild(item) if parent else self.indexOfTopLevelItem(item)
            if parent:
                parent.takeChild(index)
            else:
                self.takeTopLevelItem(index)
            self.load_children(parent, entity["_page"])
            return
        self._selected_id = entity["id"]
        self.object_selected.emit(entity)

    def breadcrumb(self, identifier):
        item = next((item for item in self.iter_items() if (item.data(0, Qt.ItemDataRole.UserRole) or {}).get("id") == identifier), None)
        names = []
        while item:
            entity = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if entity.get("title"):
                names.append(entity["title"])
            item = item.parent()
        return list(reversed(names))

    def request_move(self, source, target=None):
        """Move ownership through the core; Qt never mutates the tree optimistically."""
        if not source or "_page" in source:
            return False
        parent_id = target.get("id") if target else None
        if source.get("id") == parent_id:
            self.error.emit({"message": "不能把事项放入它自己。"})
            return False
        if source.get("parent_id") == parent_id:
            return False
        allowed = self.type_map.get(source["type"], {}).get("parent_types", [])
        target_type = target.get("type") if target else None
        if target_type not in allowed:
            self.error.emit({"message": "这种事项不能放在所选目录中，请选择项目、课程或其他合适的归属。"})
            return False
        def saved(receipt):
            self.refresh()
            self.changed.emit(receipt)
        self.bridge.command("move", {"id": source["id"], "version": source["version"], "parent_id": parent_id}, saved, self.error.emit)
        return True

    def dropEvent(self, event):
        source_item = self.currentItem()
        target_item = self.itemAt(event.position().toPoint())
        source = source_item.data(0, Qt.ItemDataRole.UserRole) if source_item else None
        if target_item and self.dropIndicatorPosition() in (QAbstractItemView.DropIndicatorPosition.AboveItem, QAbstractItemView.DropIndicatorPosition.BelowItem):
            target_item = target_item.parent()
        cursor = target_item
        while cursor:
            if cursor is source_item:
                self.error.emit({"message": "不能把事项放入自己或自己的下级中。"})
                event.ignore()
                return
            cursor = cursor.parent()
        target = target_item.data(0, Qt.ItemDataRole.UserRole) if target_item else None
        if target and "_page" in target:
            event.ignore()
            return
        self.request_move(source, target)
        event.ignore()


def has_preparation_date(entity):
    data = entity.get("data", {})
    value = data.get("date" if entity.get("type") == "event" else "due_date")
    return bool(isinstance(value, str) and QDate.fromString(value, "yyyy-MM-dd").isValid() and not entity.get("archived") and entity.get("status") not in {"done", "cancelled"})


def preparation_label(entity):
    if entity.get("type") == "event" and entity.get("data", {}).get("recurrence") in {"daily", "weekly", "monthly"}:
        return "每次日程前准备"
    return "提前准备（一次）"


class NoteReader(QTextBrowser):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)

    def set_note_text(self, text, content_format=None):
        if content_format == 'plain':
            self.setPlainText(text)
        else:
            self.setMarkdown(text)

    def loadResource(self, resource_type, url):
        return None
