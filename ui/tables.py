from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QEvent
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtCore import QObject
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtGui import QPainter
from PySide6.QtGui import QPalette, QBrush
from PySide6.QtWidgets import QListWidget, QApplication, QTableView
from PySide6.QtWidgets import QStyledItemDelegate, QStyle, QStyleOptionViewItem
from ui.widgets import QTableWidget, paint_check_indicator
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QToolTip
from PySide6.QtWidgets import QWidget
from pathlib import Path
from core.reviewer_core import VIDEO_EXTENSIONS, IMAGE_EXTENSIONS
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
import json
import math
import pandas as pd
import re
import weakref
from shiboken6 import isValid
from functools import lru_cache


FILEISH_COLUMN_KEYWORDS = (
    "path",
    "file",
    "folder",
    "dir",
    "video",
    "output",
    "csv",
    "trk",
    "model",
    "boutlist",
)


TABLE_SOURCE_ROW_ROLE = int(Qt.ItemDataRole.UserRole) + 16


TABLE_ROW_PAYLOAD_ROLE = int(Qt.ItemDataRole.UserRole) + 20


TABLE_DUPLICATE_FRAME_ROLE = int(Qt.ItemDataRole.UserRole) + 21
TABLE_ANCHOR_ROW_ROLE = int(Qt.ItemDataRole.UserRole) + 22


@lru_cache(maxsize=256)
def _fileish_column(text: str) -> bool:
    return any(keyword in text for keyword in FILEISH_COLUMN_KEYWORDS)


def table_column_is_fileish(column_name: Any) -> bool:
    return _fileish_column(str(column_name or "").strip().lower())


def value_looks_fileish(value: Any) -> bool:
    text = str(value or "")
    if '/' not in text and '\\' not in text:return False
    return bool(re.search(r"(^[A-Za-z]:[\\/])|(^\\\\)|([\\/].+\.[A-Za-z0-9]{2,5}$)", text))


def apply_table_theme(table: QTableView) -> None:
    palette = QApplication.palette()
    key = (palette.cacheKey(), getattr(table, "_review_table_styled", False),
           isinstance(table.itemDelegate(), PreserveForegroundDelegate))
    if getattr(table, "_review_theme_key", None) == key:
        return
    palette = QPalette(palette)
    base = palette.color(QPalette.ColorRole.Base)
    dark = base.lightness() < 128
    palette.setColor(QPalette.ColorRole.AlternateBase, base.lighter(112) if dark else base.darker(104))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(210,184,76) if dark else QColor(255,230,0))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(0,0,0))
    if table.palette() != palette:
        table.setPalette(palette)
    if getattr(table, "_review_table_styled", False):
        selected_color = "" if isinstance(table.itemDelegate(), PreserveForegroundDelegate) else " color: black;"
        highlight = palette.color(QPalette.ColorRole.Highlight)
        gridline = "gridline-color: palette(mid);" if dark else ""
        style = (
            "QTableView { background: palette(base); alternate-background-color: palette(alternate-base); "
            + gridline + " } "
            "QTableView::item:selected, QTableView::item:selected:active, QTableView::item:selected:!active "
            f"{{ background: rgb({highlight.red()}, {highlight.green()}, {highlight.blue()});" + selected_color + " outline: none; }"
        )
        if table.styleSheet() != style:
            table.setStyleSheet(style)
    table._review_theme_key = key


class HorizontalScrollTable(QTableWidget):
    """A short table whose columns keep their defined order."""
    _review_header_sort_disabled = True
    scroll_vertically_with_alt = False

    def wheelEvent(self, event):
        vertical = self.scroll_vertically_with_alt and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        bar = self.verticalScrollBar() if vertical else self.horizontalScrollBar()
        pixels, angle = event.pixelDelta(), event.angleDelta()
        if vertical:
            delta = (pixels.y() or pixels.x()) if not pixels.isNull() else (angle.y() or angle.x()) / 120 * bar.singleStep() * 3
        else:
            delta = (pixels.x() or pixels.y()) if not pixels.isNull() else (angle.x() or angle.y()) / 120 * bar.singleStep() * 3
        bar.setValue(bar.value() - round(delta))
        event.accept()


class ToggleSelectionTable(HorizontalScrollTable):
    """A plain second click on a selected cell or column clears that selection."""

    def selectionCommand(self, index, event=None):
        if (index.isValid() and event is not None and event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            model = self.selectionModel()
            flags = QItemSelectionModel.SelectionFlag
            if self.selectionBehavior() == QTableWidget.SelectionBehavior.SelectColumns:
                action = flags.Deselect if model.isColumnSelected(index.column(), self.rootIndex()) else flags.ClearAndSelect
                return action | flags.Columns
            return flags.Deselect if model.isSelected(index) else flags.ClearAndSelect
        return super().selectionCommand(index, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.clearSelection()
            event.accept()
            return
        super().keyPressEvent(event)


def configure_table_headers(table: QTableWidget, *, enable_sort: bool = True) -> None:
    enable_sort = enable_sort and not getattr(table, "_review_header_sort_disabled", False)
    header = table.horizontalHeader()
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    if safe_int(getattr(table, "_review_sort_section", None), None) is None:
        header.setSortIndicatorShown(False)
    table.verticalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    table.setTextElideMode(Qt.TextElideMode.ElideNone)
    table.setWordWrap(False)
    table.setAlternatingRowColors(True)
    table._review_table_styled = True
    apply_table_theme(table)
    if not isinstance(table.itemDelegate(), ClipNoEllipsisDelegate):
        table.setItemDelegate(ClipNoEllipsisDelegate(table))
    if not getattr(table, "_review_tooltip_filters_installed", False):
        cell_filter = TableTooltipFilter(table, header=False)
        header_filter = TableTooltipFilter(table, header=True)
        table.viewport().installEventFilter(cell_filter)
        table.horizontalHeader().viewport().installEventFilter(header_filter)
        table._review_cell_tooltip_filter = cell_filter
        table._review_header_tooltip_filter = header_filter
        table._review_tooltip_filters_installed = True
    if enable_sort and not getattr(table, "_review_header_sort_connected", False):
        header.sectionDoubleClicked.connect(
            lambda section, source=table: toggle_configured_table_sort(source, int(section))
        )
        header.sectionClicked.connect(
            lambda _section, source=table: QTimer.singleShot(0, lambda: restore_configured_table_sort_indicator(source))
        )
        table._review_header_sort_connected = True
    if enable_sort:
        schedule_configured_table_sort(table)
    restore_callback = getattr(table, "_review_restore_widths_callback", None)
    if callable(restore_callback):
        QTimer.singleShot(0, restore_callback)


_TABLE_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_TABLE_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def id_text_outline(color: QColor, background: QColor) -> QColor | None:
    brightness=lambda c:(299*c.red()+587*c.green()+114*c.blue())/1000
    light=brightness(background)
    if abs(brightness(color)-light)>=110:return None
    return QColor(0,0,0,180) if light>=128 else QColor(255,255,255,180)


def apply_table_item_alignment(item: QTableWidgetItem, column_name: Any = "") -> None:
    item.setTextAlignment(_TABLE_RIGHT if (table_column_is_fileish(column_name) or value_looks_fileish(item.text())) else _TABLE_LEFT)


class DropVideoListWidget(QListWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.suffix.lower() in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS:
                self.addItem(str(path))
        event.acceptProposedAction()


class DropVideoTableWidget(QTableWidget):
    filesDropped = Signal(list)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self.filesDropped.emit([url.toLocalFile() for url in event.mimeData().urls()])
        event.acceptProposedAction()


class ClipNoEllipsisDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        option.textElideMode = Qt.TextElideMode.ElideNone
        if index.data(TABLE_ANCHOR_ROW_ROLE):
            base = option.palette.color(QPalette.ColorRole.Base)
            option.backgroundBrush = QBrush(base.lighter(145) if base.lightness() < 128 else QColor(232,232,232))
        if option.backgroundBrush.style() != Qt.BrushStyle.NoBrush and index.data(Qt.ItemDataRole.ForegroundRole) is None:
            background = option.backgroundBrush.color()
            if background.alpha() == 255:
                option.palette.setColor(QPalette.ColorRole.Text, QColor('black' if background.lightness() >= 128 else 'white'))

    def paint(self, painter: QPainter, option, index) -> None:
        if bool(index.data(TABLE_DUPLICATE_FRAME_ROLE)):
            duplicate_color = QColor(255, 220, 220)
            option.palette.setColor(QPalette.ColorRole.Highlight, duplicate_color)
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor(0, 0, 0))
        painter.save()
        painter.setClipRect(option.rect.adjusted(1, 0, -1, 0))
        super().paint(painter, option, index)
        check = index.data(Qt.ItemDataRole.CheckStateRole)
        if check is not None:
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            style = opt.widget.style() if opt.widget is not None else QApplication.style()
            rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, opt, opt.widget)
            paint_check_indicator(painter, rect, check, enabled=bool(opt.state & QStyle.StateFlag.State_Enabled))
        painter.restore()


class PreserveForegroundDelegate(ClipNoEllipsisDelegate):
    """Keep a cell's status color visible in the yellow selection."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        brush = index.data(Qt.ItemDataRole.ForegroundRole)
        color = brush.color() if hasattr(brush, 'color') else brush
        option.palette.setColor(QPalette.ColorRole.HighlightedText, color if color is not None else QColor('black'))


class TableTooltipFilter(QObject):
    def __init__(self, table: QTableWidget, *, header: bool):
        super().__init__(table)
        self.table = table
        self.header = bool(header)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if event.type() != QEvent.Type.ToolTip:
            return super().eventFilter(watched, event)
        try:
            position = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if self.header:
                section = self.table.horizontalHeader().logicalIndexAt(position)
                item = self.table.horizontalHeaderItem(section) if section >= 0 else None
            else:
                index = self.table.indexAt(position)
                item = self.table.item(index.row(), index.column()) if index.isValid() else None
            text = str(item.toolTip() or item.text()) if item is not None else ""
            if text:
                global_pos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
                QToolTip.showText(global_pos, text, watched)
                return True
        except RuntimeError:
            return False
        QToolTip.hideText()
        return True


def table_item_sort_key(item: QTableWidgetItem | None) -> tuple[Any, ...]:
    text = str(item.text() if item is not None else "").strip()
    if not text:
        return (2, ())
    number = safe_float(text, math.nan)
    if math.isfinite(number):
        return (0, float(number))
    chunks: list[tuple[int, Any]] = []
    for chunk in re.split(r"(\d+(?:\.\d+)?)", text.casefold()):
        if not chunk:
            continue
        parsed = safe_float(chunk, math.nan)
        chunks.append((0, float(parsed)) if math.isfinite(parsed) else (1, chunk))
    return (1, tuple(chunks))


def sort_table_rows(table: QTableWidget, section: int, order: Qt.SortOrder) -> None:
    if table.rowCount() <= 1 or section < 0 or section >= table.columnCount():
        return
    selected_rows = {index.row() for index in table.selectionModel().selectedRows()}
    current_item = table.currentItem()
    previous_blocked = table.blockSignals(True)
    selection_blocked = table.selectionModel().blockSignals(True)
    bundles: list[dict[str, Any]] = []
    for row in range(table.rowCount()):
        spans: list[tuple[int, int, int]] = []
        for column in range(table.columnCount()):
            row_span = int(table.rowSpan(row, column))
            column_span = int(table.columnSpan(row, column))
            if row_span > 1 or column_span > 1:
                spans.append((column, row_span, column_span))
        bundles.append(
            {
                "items": [table.takeItem(row, column) for column in range(table.columnCount())],
                "header": table.takeVerticalHeaderItem(row),
                "selected": row in selected_rows,
                "height": int(table.rowHeight(row)),
                "spans": spans,
            }
        )
    reverse = order == Qt.SortOrder.DescendingOrder
    bundles.sort(key=lambda bundle: table_item_sort_key(bundle["items"][section]), reverse=reverse)
    table.setUpdatesEnabled(False)
    try:
        table.clearSpans()
        table.setRowCount(0)
        table.setRowCount(len(bundles))
        for row, bundle in enumerate(bundles):
            if bundle["header"] is not None:
                table.setVerticalHeaderItem(row, bundle["header"])
            for column, item in enumerate(bundle["items"]):
                if item is not None:
                    table.setItem(row, column, item)
            for column, row_span, column_span in bundle["spans"]:
                table.setSpan(row, column, row_span, column_span)
            table.setRowHeight(row, max(1, int(bundle["height"])))
            if bundle["selected"]:
                table.selectionModel().select(
                    table.model().index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
        if current_item is not None and current_item.tableWidget() is table:
            table.setCurrentItem(current_item, QItemSelectionModel.SelectionFlag.NoUpdate)
    finally:
        table.setUpdatesEnabled(True)
        table.blockSignals(previous_blocked)
        table.selectionModel().blockSignals(selection_blocked)
    table.horizontalHeader().setSortIndicator(section, order)
    table.horizontalHeader().setSortIndicatorShown(True)
    table.viewport().update()


def sort_table_columns(table: QTableWidget, order: Qt.SortOrder) -> None:
    if table.columnCount() <= 1:
        return
    current_item = table.currentItem()
    previous_blocked = table.blockSignals(True)
    selection_blocked = table.selectionModel().blockSignals(True)
    bundles: list[dict[str, Any]] = []
    for column in range(table.columnCount()):
        bundles.append(
            {
                "items": [table.takeItem(row, column) for row in range(table.rowCount())],
                "header": table.takeHorizontalHeaderItem(column),
                "width": int(table.columnWidth(column)),
            }
        )
    reverse = order == Qt.SortOrder.DescendingOrder
    bundles.sort(key=lambda bundle: table_item_sort_key(bundle["items"][0] if bundle["items"] else None), reverse=reverse)
    table.setUpdatesEnabled(False)
    try:
        table.setColumnCount(0)
        table.setColumnCount(len(bundles))
        for column, bundle in enumerate(bundles):
            if bundle["header"] is not None:
                table.setHorizontalHeaderItem(column, bundle["header"])
            for row, item in enumerate(bundle["items"]):
                if item is not None:
                    table.setItem(row, column, item)
            table.setColumnWidth(column, max(1, int(bundle["width"])))
        if current_item is not None and current_item.tableWidget() is table:
            table.setCurrentItem(current_item, QItemSelectionModel.SelectionFlag.NoUpdate)
    finally:
        table.setUpdatesEnabled(True)
        table.blockSignals(previous_blocked)
        table.selectionModel().blockSignals(selection_blocked)
    table.horizontalHeader().setSortIndicator(0, order)
    table.horizontalHeader().setSortIndicatorShown(True)
    table.viewport().update()


def apply_configured_table_sort(table: QTableWidget) -> None:
    if getattr(table, "_review_sorting", False):
        return
    section = safe_int(getattr(table, "_review_sort_section", None), None)
    if section is None:
        return
    order = getattr(table, "_review_sort_order", Qt.SortOrder.AscendingOrder)
    table._review_sorting = True
    try:
        if str(getattr(table, "_review_sort_mode", "rows")) == "columns":
            sort_table_columns(table, order)
        elif callable(getattr(table, '_review_sort_rows', None)):
            # The generic row rebuild would delete persistent cell editors.
            table._review_sort_rows(int(section), order)
            restore_configured_table_sort_indicator(table)
        else:
            sort_table_rows(table, int(section), order)
    finally:
        table._review_sorting = False


def schedule_configured_table_sort(table: QTableWidget) -> None:
    if safe_int(getattr(table, "_review_sort_section", None), None) is None:
        return
    if getattr(table, "_review_sort_scheduled", False):
        return
    table._review_sort_scheduled = True

    def apply() -> None:
        try:
            table._review_sort_scheduled = False
            apply_configured_table_sort(table)
        except RuntimeError:
            return

    QTimer.singleShot(0, apply)


def toggle_configured_table_sort(table: QTableWidget, section: int) -> None:
    previous_section = safe_int(getattr(table, "_review_sort_section", None), None)
    previous_order = getattr(table, "_review_sort_order", Qt.SortOrder.AscendingOrder)
    if previous_section == int(section):
        order = (
            Qt.SortOrder.DescendingOrder
            if previous_order == Qt.SortOrder.AscendingOrder
            else Qt.SortOrder.AscendingOrder
        )
    else:
        order = Qt.SortOrder.AscendingOrder
    table._review_sort_section = int(section)
    table._review_sort_order = order
    apply_configured_table_sort(table)


def restore_configured_table_sort_indicator(table: QTableWidget) -> None:
    if not isValid(table):
        return
    section = safe_int(getattr(table, "_review_sort_section", None), None)
    header = table.horizontalHeader()
    if section is None:
        header.setSortIndicatorShown(False)
        return
    order = getattr(table, "_review_sort_order", Qt.SortOrder.AscendingOrder)
    header.setSortIndicator(int(section), order)
    header.setSortIndicatorShown(True)


def table_row_for_source_index(table: QTableWidget, source_index: int) -> int | None:
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and safe_int(item.data(TABLE_SOURCE_ROW_ROLE), None) == int(source_index):
            return row
    return None


class TablesMixin:
    def initialize_table_features(self) -> None:
        legacy_ids = [key for key in self.settings.allKeys()
                      if key.startswith('tables/ids_') and key.endswith('/column_widths')]
        shared_key = self.table_width_setting_key('ids')
        if not self.parse_table_widths(self.settings.value(shared_key,'')):
            preferred = [f'tables/ids_{name}/column_widths' for name in self.ids_tables]
            for key in dict.fromkeys(preferred+legacy_ids):
                widths = self.parse_table_widths(self.settings.value(key,''))
                if widths:
                    self.settings.setValue(shared_key,json.dumps(widths))
                    break
        for key in legacy_ids:
            self.settings.remove(key)
        table_specs = [
            ("current_frame_auto", getattr(self, "frame_table", None), "rows"),
            ("current_frame_manual", getattr(self, "manual_frame_table", None), "rows"),
            *[("ids_"+name,table,"rows") for name,table in self.ids_tables.items()],
            ("selected_id", getattr(self, "track_table", None), "rows"),
            ("manual_summary", getattr(self, "manual_summary_table", None), "rows"),
            ("manual_binding", getattr(self, "manual_binding_table", None), "rows"),
            ("history", getattr(self, "history_table", None), "rows"),
            ("camera_motion", getattr(self, "camera_motion_table", None), "columns"),
        ]
        for name, table, sort_mode in table_specs:
            if isinstance(table, QTableWidget):
                self.register_table_widget(table, name, sort_mode=sort_mode)

    def table_width_setting_key(self, name: str) -> str:
        return f"tables/{self.table_width_group(name)}/column_widths"

    def table_width_group(self, name: str) -> str:
        name = str(name).strip()
        return 'ids' if name.startswith('ids_') else name

    def parse_table_widths(self, raw: Any) -> list[int]:
        if isinstance(raw, (list, tuple)):
            values = list(raw)
        else:
            text = str(raw or "").strip()
            if not text:
                return []
            try:
                parsed = json.loads(text)
                values = list(parsed) if isinstance(parsed, list) else []
            except Exception:
                values = [part.strip() for part in text.split(",")]
        return [max(1, int(value)) for value in values if safe_int(value, None) is not None]

    def register_table_widget(self, table: QTableWidget, name: str, *, sort_mode: str = "rows") -> None:
        stable_name = str(name).strip()
        if not stable_name:
            return
        table._review_table_name = stable_name
        table._review_sort_mode = str(sort_mode or "rows")
        table.installEventFilter(self)
        self._registered_table_widgets[stable_name] = weakref.ref(table)
        owner_ref = weakref.ref(self)
        table_ref = weakref.ref(table)

        def restore() -> None:
            owner = owner_ref()
            source = table_ref()
            if owner is not None and source is not None and isValid(owner) and isValid(source):
                owner.restore_table_column_widths(source)

        table._review_restore_widths_callback = restore
        if not getattr(table, "_review_width_signal_connected", False):
            table.horizontalHeader().sectionResized.connect(
                lambda _section, _old, _new, source_ref=table_ref, owner_ref=owner_ref: (
                    owner_ref().capture_table_column_widths(source_ref())
                    if owner_ref() is not None and source_ref() is not None
                    else None
                )
            )
            table._review_width_signal_connected = True
        configure_table_headers(table)
        self.restore_table_column_widths(table)
        if self.table_width_group(stable_name) == 'ids':
            table.verticalHeader().geometriesChanged.connect(self.sync_ids_row_header_widths)
            table.model().rowsInserted.connect(lambda *_: self.sync_ids_row_header_widths())
            table.model().rowsRemoved.connect(lambda *_: self.sync_ids_row_header_widths())
            self.sync_ids_row_header_widths()

    def sync_ids_row_header_widths(self) -> None:
        if getattr(self, '_syncing_ids_row_headers', False):
            return
        self._syncing_ids_row_headers = True
        try:
            headers = [table.verticalHeader() for table in self.ids_tables.values()]
            width = max(header.sizeHint().width() for header in headers)
            for header in headers:
                if header.minimumWidth() != width or header.maximumWidth() != width:
                    header.setFixedWidth(width)
        finally:
            self._syncing_ids_row_headers = False

    def capture_table_column_widths(self, table: QTableWidget | None) -> None:
        if table is None or getattr(table, "_review_restoring_widths", False):
            return
        name = self.table_width_group(getattr(table, "_review_table_name", ""))
        if not name or table.columnCount() <= 0:
            return
        if name == 'ids' and getattr(self,'_table_updating',False):
            return
        previous = self.table_column_widths(name)
        widths = [
            max(1, int(table.columnWidth(column)))
            for column in range(table.columnCount())
        ]
        self._pending_table_widths[name] = widths+previous[len(widths):] if name == 'ids' else widths
        if name == 'ids':
            for peer in self.ids_tables.values():
                if peer is not table:
                    self.restore_table_column_widths(peer)

    def table_column_widths(self, name: str) -> list[int]:
        stable_name = self.table_width_group(name)
        if stable_name in self._pending_table_widths:
            return list(self._pending_table_widths[stable_name])
        return self.parse_table_widths(self.settings.value(self.table_width_setting_key(stable_name), ""))

    def restore_table_column_widths(self, table: QTableWidget) -> None:
        name = str(getattr(table, "_review_table_name", "")).strip()
        if not name or table.columnCount() <= 0:
            return
        widths = self.table_column_widths(name)
        if not widths:
            return
        table._review_restoring_widths = True
        try:
            for column, width in enumerate(widths[: table.columnCount()]):
                table.setColumnWidth(column, max(1, int(width)))
        finally:
            table._review_restoring_widths = False

    def save_registered_table_column_widths(self) -> None:
        for name, table_ref in list(self._registered_table_widgets.items()):
            try:
                table = table_ref()
            except RuntimeError:
                table = None
            if table is None:
                continue
            self.capture_table_column_widths(table)
        for name, widths in self._pending_table_widths.items():
            self.settings.setValue(self.table_width_setting_key(name), json.dumps([int(width) for width in widths]))

    def populate_table(self, table: QTableWidget, rows: pd.DataFrame, *, selected_by_track: bool = False) -> None:
        self._table_updating = True
        table.clearSelection()
        from core.annotation_store import row_video_columns
        video_columns = set(row_video_columns(rows.columns))
        columns = [col for col in rows.columns if not str(col).startswith("_") and col not in video_columns]
        table.setRowCount(len(rows))
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)
        configure_table_headers(table)
        active_item: QTableWidgetItem | None = None
        positions = {col: i for i, col in enumerate(rows.columns)}
        for r, values in enumerate(rows.itertuples(index=False, name=None)):
            uid = str(values[positions["_review_uid"]]) if "_review_uid" in positions else "None"
            tid = safe_int(values[positions["track_id"]], None) if "track_id" in positions else None
            frame = safe_int(values[positions["frame"]], None) if "frame" in positions else None
            selected = tid in self.selected_track_ids if selected_by_track else False
            for c, col in enumerate(columns):
                value = values[positions[col]]
                item = QTableWidgetItem("" if pd.isna(value) else str(value))
                item.setData(Qt.ItemDataRole.UserRole, uid)
                item.setData(Qt.ItemDataRole.UserRole + 1, tid)
                item.setData(Qt.ItemDataRole.UserRole + 2, frame)
                apply_table_item_alignment(item, col)
                if selected and uid == self.active_uid:
                    active_item = item
                table.setItem(r, c, item)
        if table is self.frame_table and self.frame_sort_section is not None and self.frame_sort_section < table.columnCount():
            table.sortItems(self.frame_sort_section, self.frame_sort_order)
        apply_configured_table_sort(table)
        self.refresh_table_selection(table,selected_by_track=selected_by_track,active_item=active_item)
        self._table_updating = False

    def refresh_table_selection(self, table, *, selected_by_track=False, active_item=None):
        selected_uids = set(self.selected_uids)
        selected_after_sort: list[int] = []
        for r in range(table.rowCount()):
            item = table.item(r, 0)
            if item is None:
                continue
            uid = str(item.data(Qt.ItemDataRole.UserRole) or "")
            tid = safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None)
            if uid in selected_uids or (selected_by_track and tid in self.selected_track_ids):
                selected_after_sort.append(r)
                if uid == self.active_uid:
                    active_item = item
        self.select_table_rows(table, selected_after_sort)
        if active_item is not None and len(selected_after_sort) == 1:
            table.scrollToItem(active_item, QTableWidget.ScrollHint.PositionAtCenter)

    def sort_table(self, table_name: str, section: int) -> None:
        if table_name == "frame":
            if self.frame_sort_section == section:
                self.frame_sort_order = Qt.SortOrder.DescendingOrder if self.frame_sort_order == Qt.SortOrder.AscendingOrder else Qt.SortOrder.AscendingOrder
            else:
                self.frame_sort_section = section
                self.frame_sort_order = Qt.SortOrder.AscendingOrder
            self.frame_table.sortItems(section, self.frame_sort_order)
        else:
            self.statusBar().showMessage(tr("Selected ID table keep chronological order so gap rows stay meaningful."))

    def selected_table_rows(self, table: QTableWidget) -> list[tuple[str, int | None, int | None]]:
        out: list[tuple[str, int | None, int | None]] = []
        for model_index in table.selectionModel().selectedRows():
            row = model_index.row()
            item = table.item(row, 0)
            if item is None:
                continue
            uid = str(item.data(Qt.ItemDataRole.UserRole) or "")
            tid = item.data(Qt.ItemDataRole.UserRole + 1)
            frame = item.data(Qt.ItemDataRole.UserRole + 2)
            if uid:
                out.append((uid, safe_int(tid, None), safe_int(frame, None)))
        current = table.currentItem()
        if current is not None:
            current_uid = str(current.data(Qt.ItemDataRole.UserRole) or "")
            if current_uid:
                for idx, item in enumerate(out):
                    if item[0] == current_uid:
                        out.append(out.pop(idx))
                        break
        return out

    def table_selection_delta_changed(self, table: QTableWidget, selected) -> None:
        if self._table_updating:
            return
        rows = sorted({index.row() for index in selected.indexes() if index.column() == 0})
        if not rows:
            return
        row = rows[-1]
        item = table.item(row, 0)
        if item is None:
            return
        marker: dict[str, Any] = {}
        if table is getattr(self, "manual_frame_table", None):
            name = str(item.data(Qt.ItemDataRole.UserRole) or "")
            frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 1), None)
            order = safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None)
            if name and frame is not None:
                marker = {"manual_key": (name, int(frame), order), "frame": int(frame)}
        elif table is getattr(self, "track_table", None) and str(item.data(Qt.ItemDataRole.UserRole + 4) or "") == "manual":
            name = str(item.data(Qt.ItemDataRole.UserRole) or "")
            frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 2), None)
            order = safe_int(item.data(Qt.ItemDataRole.UserRole + 3), None)
            if name and frame is not None:
                marker = {"manual_key": (name, int(frame), order), "frame": int(frame)}
        else:
            uid = str(item.data(Qt.ItemDataRole.UserRole) or "")
            frame = safe_int(item.data(Qt.ItemDataRole.UserRole + 2), None)
            if uid:
                marker = {"uid": uid, "frame": frame}
        if marker:
            self._table_added_selection[id(table)] = marker
            QTimer.singleShot(0, lambda table=table: self.apply_pending_table_indicator(table))

    def consume_table_added_selection(self, table: QTableWidget) -> dict[str, Any] | None:
        return self._table_added_selection.pop(id(table), None)

    def apply_pending_table_indicator(self, table: QTableWidget) -> None:
        marker = self.consume_table_added_selection(table)
        if not marker:
            return
        manual_key = marker.get("manual_key")
        if manual_key is not None:
            if manual_key not in self.selected_manual_keys:
                return
            self.active_manual_track_name = str(manual_key[0])
            self.active_manual_frame = safe_int(manual_key[1], self.current_frame)
            self.selection_indicator_prefer_manual = True
            self.schedule_selection_indicator(
                safe_int(marker.get("frame"), self.current_frame),
                target=self.selection_indicator_target_for_manual_key(manual_key),
            )
            return
        uid = str(marker.get("uid") or "")
        if not uid or uid not in self.selected_uids:
            return
        row = self.session.row_by_uid(uid)
        if row is not None:
            self.active_uid = uid
            tid = safe_int(row.get("track_id"), None)
            if tid is not None:
                self.active_track_id = int(tid)
        self.selection_indicator_prefer_manual = False
        self.schedule_selection_indicator(
            safe_int(marker.get("frame"), self.current_frame),
            target=self.selection_indicator_target_for_uid(uid),
        )
