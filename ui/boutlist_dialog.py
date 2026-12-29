"""Modeless Boutlist selection and text editing."""
from app.i18n import tr
from ui.file_picker import get_open_file_name
from PySide6.QtCore import QEvent, QItemSelectionModel, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QAbstractItemView, QApplication, QHBoxLayout, QLineEdit, QMessageBox, QStyle, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget
from PySide6.QtWidgets import QHeaderView, QTableWidget as QtTableWidget
from ui.widgets import QDialog, QDialogButtonBox, QMenu, QPushButton, QTableWidget
from pathlib import Path
import os
import re
import subprocess
import sys
import pandas as pd

from app.config import PROJECT_DIR, resolve_boutlist_path
from core.boutlist_edit import fill_values
from ui.help_text import help_message, set_help
from ui.tables import TABLE_SOURCE_ROW_ROLE, PreserveForegroundDelegate, apply_configured_table_sort, apply_table_item_alignment, configure_table_headers


class BoutlistTable(QTableWidget):
    fillRequested = Signal(int, int, int, int)

    def __init__(self, parent):
        super().__init__(parent)
        self.setHorizontalHeader(QHeaderView(Qt.Orientation.Horizontal, self))
        self.open_source_row = None
        self.fill_enabled = False
        self._fill_hover = False
        self._fill_origin = self._fill_end = None
        self._fill_columns = ()
        self.setMouseTracking(True)
        self.currentCellChanged.connect(lambda *_: self.viewport().update())

    def setHorizontalHeaderLabels(self, labels):
        QtTableWidget.setHorizontalHeaderLabels(self, labels)

    def set_open_source_row(self, row):
        if row != self.open_source_row:
            self.open_source_row = row
            self.viewport().update()

    def set_fill_enabled(self, enabled):
        self.fill_enabled = enabled
        self._fill_hover = False
        self._fill_origin = self._fill_end = None
        self._fill_columns = ()
        self.viewport().unsetCursor()
        self.viewport().update()

    def fill_source_columns(self):
        ranges = self.selectedRanges()
        if not ranges or any(part.topRow() != self.currentRow() or part.bottomRow() != self.currentRow() for part in ranges):
            return ()
        columns = sorted({column for part in ranges for column in range(part.leftColumn(), part.rightColumn()+1)})
        return tuple(columns) if columns == list(range(columns[0], columns[-1]+1)) else ()

    def fill_handle_rect(self):
        index = self.currentIndex()
        if not self.fill_enabled or not index.isValid() or self.state() == QAbstractItemView.State.EditingState:
            return QRect()
        columns = self.fill_source_columns()
        if columns:
            index = self.model().index(index.row(), columns[-1])
        rect = self.visualRect(index)
        handle = QRect(rect.right()-5, rect.bottom()-5, 6, 6)
        return handle if self.viewport().rect().contains(handle) else QRect()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.fill_enabled:
            return
        painter = QPainter(self.viewport())
        color = self.palette().color(QPalette.ColorRole.Highlight)
        if self._fill_origin is not None:
            a, b = self._fill_origin, self._fill_end
            rect = self.visualRect(self.model().index(*a)).united(self.visualRect(self.model().index(*b)))
            if self._fill_columns:
                rect = rect.united(self.visualRect(self.model().index(a[0], self._fill_columns[0])))
                rect = rect.united(self.visualRect(self.model().index(b[0], self._fill_columns[0])))
            painter.setPen(QPen(color, 2))
            painter.drawRect(rect.adjusted(1, 1, -1, -1))
        if self._fill_hover or self._fill_origin is not None:
            painter.fillRect(self.fill_handle_rect(), color)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.fill_handle_rect().contains(event.position().toPoint()):
            self._fill_columns = self.fill_source_columns()
            self._fill_origin = self._fill_end = (self.currentRow(), self._fill_columns[-1] if self._fill_columns else self.currentColumn())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self._fill_origin is not None:
            index = self.indexAt(pos)
            if index.isValid():
                row, column = self._fill_origin
                self._fill_end = ((index.row(), column) if len(self._fill_columns) > 1 or abs(index.row()-row) >= abs(index.column()-column)
                                  else (row, index.column()))
            self.viewport().update()
            event.accept()
            return
        hover = self.fill_enabled and (self.visualRect(self.currentIndex()).contains(pos) or self.fill_handle_rect().adjusted(-3,-3,3,3).contains(pos))
        if hover != self._fill_hover:
            self._fill_hover = hover
            self.viewport().update()
        if self.fill_handle_rect().contains(pos):
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._fill_origin is not None:
            origin, end = self._fill_origin, self._fill_end
            self._fill_origin = self._fill_end = None
            self.viewport().update()
            if origin != end:
                self.fillRequested.emit(*origin, *end)
            self._fill_columns = ()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        self._fill_hover = False
        self.viewport().update()
        super().leaveEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.ToolTip and self.fill_handle_rect().contains(event.pos()):
            QToolTip.showText(event.globalPos(), help_message('boutlist.fill_handle'), self)
            return True
        return super().viewportEvent(event)


class BoutlistDelegate(PreserveForegroundDelegate):
    def __init__(self, dialog):
        super().__init__(dialog.table)
        self.editor = None
        self.cell = None

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        open_row = self.parent().open_source_row
        if open_row is not None and index.data(TABLE_SOURCE_ROW_ROLE) == open_row:
            option.state &= ~QStyle.StateFlag.State_Selected
            option.backgroundBrush = QBrush(QColor(255, 230, 0, 48))

    def createEditor(self, parent, option, index):
        self.editor = super().createEditor(parent, option, index)
        self.cell = (int(index.data(TABLE_SOURCE_ROW_ROLE)), index.column())
        self.editor.destroyed.connect(lambda _=None, source=self.editor: self.editor_destroyed(source))
        return self.editor

    def editor_destroyed(self, editor):
        if self.editor is editor:
            self.editor = None

    def flush(self):
        if self.editor is not None:
            editor = self.editor
            self.commitData.emit(editor)
            self.closeEditor.emit(editor)
            self.editor = None


class BoutSelectDialog(QDialog):
    openRequested = Signal()
    cellSaved = Signal(int, str, str)

    def __init__(self, boutlist, parent=None, *, editor=None):
        # A parent-owned dialog stays above its owner on Windows and has no
        # independent taskbar entry. Keep only the main window's Python reference.
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowTitleHint
                         | Qt.WindowType.WindowSystemMenuHint | Qt.WindowType.WindowMinMaxButtonsHint
                         | Qt.WindowType.WindowCloseButtonHint)
        if parent is not None:
            self.setWindowIcon(parent.windowIcon())
        self.setWindowTitle(tr('Select bout'))
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.resize(1100, 620)
        self.editor = editor
        self.main_window = parent
        self.boutlist = boutlist.reset_index(drop=True)
        self.selected_index = None
        self._updating = False
        self._write_ok = True
        layout = QVBoxLayout(self)
        self.table = BoutlistTable(self)
        self.delegate = BoutlistDelegate(self)
        self.table.setItemDelegate(self.delegate)
        configure_table_headers(self.table)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.populate()
        self.table.resizeColumnsToContents()
        if parent is not None and hasattr(parent, 'register_table_widget'):
            parent.register_table_widget(self.table, 'bout_select')
        column_header = self.table.horizontalHeader()
        column_header.setSectionsClickable(True)
        column_header.sectionClicked.connect(lambda column: self.select_row(max(0, self.table.currentRow()), column))
        row_header = self.table.verticalHeader()
        row_header.setSectionsClickable(True)
        row_header.sectionClicked.connect(self.select_row)
        self.table.cellDoubleClicked.connect(self.cell_double_clicked)
        self.table.itemChanged.connect(self.save_item)
        self.table.fillRequested.connect(self.fill_cells)
        layout.addWidget(self.table)
        row = QHBoxLayout()
        self.undo_button, self.redo_button = QPushButton(tr('↶')), QPushButton(tr('↷'))
        self.edit_button = QPushButton(tr('Edit'))
        self.browse_button = QPushButton(tr('Browse'))
        self.browse_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.edit_button.setCheckable(True)
        self.edit_button.setEnabled(editor is not None)
        for button, key in ((self.edit_button, 'edit'), (self.undo_button, 'undo'),
                            (self.redo_button, 'redo'), (self.browse_button, 'browse')):
            button.setAutoDefault(False)
            set_help(button, help_message('boutlist.' + key))
            row.addWidget(button)
        for button in (self.undo_button, self.redo_button):
            button.setFixedWidth(button.fontMetrics().horizontalAdvance(button.text()) + 18)
        width = max(self.edit_button.sizeHint().width(), self.browse_button.sizeHint().width())
        self.edit_button.setFixedWidth(width)
        self.browse_button.setFixedWidth(width)
        self.undo_button.clicked.connect(lambda: self.step(redo=False))
        self.redo_button.clicked.connect(lambda: self.step(redo=True))
        self.browse_button.clicked.connect(self.browse_file)
        self.locate_button = QPushButton(tr('Locate'))
        self.locate_button.setAutoDefault(False)
        self.locate_button.clicked.connect(self.locate_files)
        row.addWidget(self.locate_button)
        self.edit_button.toggled.connect(self.toggle_edit)
        row.addStretch(1)
        self.index_button = QPushButton(tr('Build indexes'))
        self.batch_button = QPushButton(tr('Batch inference'))
        for button, indexes in ((self.batch_button, False), (self.index_button, True)):
            button.setEnabled(parent is not None and editor is not None)
            button.setToolTip(tr('Queue selected bouts, or all if none are selected. Completed paths are saved in the boutlist.'))
            button.clicked.connect(lambda checked=False, index=indexes: self.queue_bouts(index))
            row.addWidget(button)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open)
        self.buttons.setProperty("reviewerChoices", True)
        for button in self.buttons.buttons():
            button.setAutoDefault(False)
            set_help(button, help_message('boutlist.open'))
        self.buttons.accepted.connect(self.accept_current)
        row.addWidget(self.buttons, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(row)
        self.update_actions()
        self._file_stamp = self.file_stamp()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(1000)
        self.refresh_timer.timeout.connect(self.check_external_changes)
        self.refresh_timer.start()
        QApplication.instance().installEventFilter(self)

    def queue_bouts(self, indexes):
        from app.bout_batch import batch_source
        if not self.flush_editor():
            return
        main = self.main_window
        mapping = getattr(main, '_boutlist_field_mapping', {})
        selected = sorted({i.row() for i in self.table.selectedIndexes()})
        sources = {}
        try:
            for row in selected or range(self.table.rowCount()):
                index = self.source_row(row)
                source = batch_source(self.editor.path, index, self.boutlist.iloc[index], mapping)
                video = main.resolve_video_from_boutlist(source['name'], self.editor.path)
                if not video or not Path(video).is_file():
                    raise ValueError(source['name'])
                sources.setdefault(str(video), source)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr('Video'), str(exc))
            return
        if indexes:
            main.open_video_indexes()
            dialog = main.video_index_dialog
            if not dialog.running:
                dialog.beside.setChecked(True)
            dialog.add_paths(list(sources), sources)
        else:
            main.open_batch_inference_dialog()
            dialog = main.batch_dialog
            if dialog.mode_combo.currentData() == 'replay':
                if dialog.active_processes:
                    QMessageBox.warning(self, tr('Batch inference'), tr('Wait for replay to finish.'))
                    return
                dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData('raw-postprocess'))
            dialog.add_video_paths(list(sources), sources)

    def file_stamp(self):
        if self.editor is None:
            return None
        try:
            stat = self.editor.path.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def check_external_changes(self):
        if self.editor is None or self.delegate.editor is not None:
            return
        stamp = self.file_stamp()
        if stamp is not None and stamp != self._file_stamp:
            try:
                self.refresh()
            except (OSError, ValueError):
                return  # An external writer may still be replacing the file; retry next tick.

    def center_open_bout(self):
        window = self.main_window
        if window is None or self.editor is None or not hasattr(window, 'locate_current_boutlist_row'):
            return
        selected_path = getattr(window, 'selected_boutlist_path', None)
        if selected_path is not None and selected_path != self.editor.path:
            self.table.set_open_source_row(None)
            return
        from core.boutlist_fields import canonical_columns
        table = canonical_columns(self.boutlist, window._boutlist_field_mapping)
        table.attrs['source_path'] = self.editor.path
        row = window.locate_current_boutlist_row(table, allow_changed=True)
        self.center_source_row(row)
        if row is not None and selected_path == self.editor.path:
            window.selected_boutlist_row_index = row
            window.selected_boutlist_row_snapshot = table.iloc[row].to_dict()

    def source_row(self, row):
        item = self.table.item(int(row), 0)
        return int(item.data(TABLE_SOURCE_ROW_ROLE)) if item is not None else None

    def populate(self):
        self._updating = True
        try:
            self.table.clearContents()
            self.table.setRowCount(len(self.boutlist))
            self.table.setColumnCount(len(self.boutlist.columns))
            self.table.setHorizontalHeaderLabels(list(self.boutlist.columns))
            for r, values in self.boutlist.iterrows():
                for c, column in enumerate(self.boutlist.columns):
                    item = QTableWidgetItem(str(values[column]))
                    item.setData(TABLE_SOURCE_ROW_ROLE, int(r))
                    apply_table_item_alignment(item, column)
                    self.table.setItem(r, c, item)
                    self.color_item(item, r, column)
        finally:
            self._updating = False
        apply_configured_table_sort(self.table)

    def color_item(self, item, row, column):
        accent = QApplication.palette().color(getattr(QPalette.ColorRole, 'Accent', QPalette.ColorRole.Highlight))
        if self.editor is not None and self.editor.origins.get((row,column)) == 'external':
            accent = QColor(165,70,45)
        item.setData(Qt.ItemDataRole.ForegroundRole,
                     accent if self.editor is not None and self.editor.changed(row, column) else None)

    def select_row(self, row, column=0):
        if 0 <= row < self.table.rowCount() and 0 <= column < self.table.columnCount():
            self.table.setCurrentCell(row, column, QItemSelectionModel.SelectionFlag.ClearAndSelect
                                      | QItemSelectionModel.SelectionFlag.Rows)

    def center_source_row(self, source_row):
        session = getattr(self.main_window, 'session', None)
        is_open = getattr(self.main_window, '_bout_is_open', True)
        if session is not None:
            is_open = is_open or session.video_path is not None or session.annotation_path is not None
        self.table.set_open_source_row(source_row if is_open else None)
        self.table.clearSelection()
        if source_row is None:
            return
        for row in range(self.table.rowCount()):
            if self.source_row(row) == source_row:
                self.select_row(row)
                self.table.scrollToItem(self.table.item(row, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
                return

    def refresh(self, *, trusted=False):
        if not self.flush_editor():
            return False
        self.editor.reload(trusted=trusted)
        self.boutlist = pd.DataFrame(self.editor.rows, columns=self.editor.columns)
        self.populate()
        self.update_actions()
        self._file_stamp = self.file_stamp()
        self.center_open_bout()
        return True

    def flush_editor(self):
        self._write_ok = True
        self.delegate.flush()
        return self._write_ok

    def toggle_edit(self, enabled):
        self.flush_editor()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked if enabled else QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems if enabled else QAbstractItemView.SelectionBehavior.SelectRows)
        if not enabled and self.table.currentRow() >= 0:
            self.table.selectRow(self.table.currentRow())
        self.table.set_fill_enabled(enabled and self.editor is not None)
        self.update_actions()

    def fill_cells(self, from_row, from_column, to_row, to_column):
        if not self.edit_button.isChecked() or not self.flush_editor():
            return
        source_row = self.source_row(from_row)
        source_column = str(self.boutlist.columns[from_column])
        columns = self.table._fill_columns if from_column == to_column else ()
        if from_column == to_column:
            step = 1 if to_row > from_row else -1
            targets = [(self.source_row(row), str(self.boutlist.columns[column]))
                       for column in (columns or (from_column,))
                       for row in range(from_row+step, to_row+step, step)]
        elif from_row == to_row:
            step = 1 if to_column > from_column else -1
            targets = [(source_row, str(self.boutlist.columns[column])) for column in range(from_column+step, to_column+step, step)]
        else:
            return
        if not targets:
            return
        seed = self.editor.value(source_row, source_column)
        menu = QMenu(self)
        menu.setProperty('reviewerChoices', True)
        copy = menu.addAction(help_message('boutlist.fill_copy'))
        series = menu.addAction(help_message('boutlist.fill_series'))
        action = menu.exec(self.table.viewport().mapToGlobal(self.table.visualRect(self.table.model().index(to_row, to_column)).bottomRight()))
        if action not in (copy, series):
            return
        if len(columns) > 1:
            values = [value for column in columns
                      for value in fill_values([self.editor.value(source_row, str(self.boutlist.columns[column]))],
                                               abs(to_row-from_row), series=action is series, direction=step)]
        else:
            values = fill_values([seed], len(targets), series=action is series, direction=step)
        try:
            change = self.editor.commit_cells([(row, column, value) for (row, column), value in zip(targets, values)])
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Boutlist update failed'), tr(str(exc)))
            return
        self.apply_cells(change)
        self.update_actions()

    def update_actions(self):
        enabled = self.editor is not None and self.edit_button.isChecked()
        self.undo_button.setEnabled(bool(enabled and self.editor.undo_stack))
        self.redo_button.setEnabled(bool(enabled and self.editor.redo_stack))
        self.browse_button.setEnabled(enabled)

    def locate_files(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        item = self.table.currentItem()
        text = item.text() if item and item.isSelected() else ''
        base = self.editor.path if self.editor else self.boutlist.attrs.get('source_path')
        paths = []
        try:
            for raw in re.split(r'[;；\r\n]+', text):
                if raw.strip():
                    path = resolve_boutlist_path(raw.strip().strip('"'), base)
                    if not path or not path.exists():
                        raise FileNotFoundError(raw)
                    paths.append(path.resolve())
            if not paths:
                raise FileNotFoundError()
            for path in dict.fromkeys(paths):
                if path.is_file() and sys.platform == 'win32':
                    subprocess.Popen(['explorer.exe', '/select,', str(path)])
                elif path.is_file() and sys.platform == 'darwin':
                    subprocess.Popen(['open', '-R', str(path)])
                elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent))):
                    raise OSError(str(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Locate'), tr('Cannot locate path in selected cell.') + '\n' + str(exc))

    def browse_file(self):
        if not self.edit_button.isChecked():
            return
        if self.delegate.editor is None:
            QMessageBox.information(self, tr('Select a cell'), help_message('boutlist.browse_cell'))
            return
        source_row, column = self.delegate.cell
        initial = resolve_boutlist_path(self.delegate.editor.text(), self.editor.path)
        if initial is None or not initial.exists():
            initial = self.editor.path.parent
        if not self.flush_editor():
            return
        path, _ = get_open_file_name(self,
            help_message('boutlist.browse_title', v0=self.boutlist.columns[column]), str(initial), 'All files (*)')
        if path:
            selected = Path(path).resolve()
            try:
                value = os.path.relpath(selected, PROJECT_DIR)
            except ValueError:  # Windows drive letters or UNC shares differ.
                value = str(selected)
            for row in range(self.table.rowCount()):
                if self.source_row(row) == source_row:
                    self.table.item(row, column).setText(value)
                    break

    def save_item(self, item):
        if self._updating or self.editor is None:
            return
        source_row = int(item.data(TABLE_SOURCE_ROW_ROLE))
        column = str(self.boutlist.columns[item.column()])
        try:
            change = self.editor.commit(source_row, column, item.text())
        except (OSError, ValueError) as exc:
            self._write_ok = False
            self._updating = True
            item.setText(self.editor.value(source_row, column))
            self._updating = False
            # Finish Qt's cell commit before the warning can deactivate the editor.
            message = tr(str(exc))
            QTimer.singleShot(0, self, lambda: QMessageBox.warning(self, tr('Boutlist update failed'), message))
            return
        if change is not None:
            self._file_stamp = self.file_stamp()
            self.boutlist.at[source_row, column] = change.after
            self._updating = True
            self.color_item(item, source_row, column)
            apply_table_item_alignment(item, column)
            self._updating = False
            self.cellSaved.emit(source_row, column, change.after)
        self.update_actions()

    def step(self, *, redo):
        if not self.edit_button.isChecked() or not self.flush_editor():
            return
        try:
            change = self.editor.redo() if redo else self.editor.undo()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('Boutlist update failed'), tr(str(exc)))
            return
        self.apply_cells(change, undo=not redo, scroll=True)
        self.update_actions()

    def apply_cells(self, change, *, undo=False, scroll=False):
        if change is None:
            return
        self._file_stamp = self.file_stamp()
        edits = getattr(change, 'edits', (change,))
        rows = {self.source_row(row): row for row in range(self.table.rowCount())}
        blocked = self.table.blockSignals(True)
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self._updating = True
        try:
            for edit in edits:
                value = edit.before if undo else edit.after
                self.boutlist.at[edit.row, edit.column] = value
                item = self.table.item(rows[edit.row], list(self.boutlist.columns).index(edit.column))
                item.setText(value)
                self.color_item(item, edit.row, edit.column)
                apply_table_item_alignment(item, edit.column)
                if scroll:
                    self.table.scrollToItem(item)
        finally:
            self._updating = False
            self.table.setSortingEnabled(sorting)
            self.table.blockSignals(blocked)
        apply_configured_table_sort(self.table)
        for edit in edits:
            self.cellSaved.emit(edit.row, edit.column, edit.before if undo else edit.after)

    def cell_double_clicked(self, row, column):
        if not self.edit_button.isChecked():
            self.accept_row(row)

    def accept_current(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows and self.edit_button.isChecked():
            rows = self.table.selectionModel().selectedIndexes()
        if not rows:
            QMessageBox.warning(self, tr('No row'), tr('Select one bout row.'))
            return
        self.accept_row(rows[0].row())

    def accept_row(self, row):
        source_row = self.source_row(row)
        if self.flush_editor():
            try:
                if self.editor is not None:
                    self.editor.check_version()
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, tr('Boutlist changed'), tr(str(exc)))
                return
            self.selected_index = source_row
            self.openRequested.emit()
            self.center_open_bout()

    def done(self, result):
        if self.flush_editor():
            super().done(result)

    def eventFilter(self, watched, event):
        if isinstance(watched, QWidget) and watched.window() is self:
            if event.type() == QEvent.Type.WindowDeactivate and watched is self:
                self.flush_editor()
            if event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
                if event.modifiers() == Qt.KeyboardModifier.ControlModifier and event.key() in (Qt.Key.Key_Z, Qt.Key.Key_Y):
                    if event.type() == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    if isinstance(watched, QLineEdit):
                        return False
                    self.step(redo=event.key() == Qt.Key.Key_Y)
                    return True
        return False
