"""File pickers that visibly select an existing starting file."""
from app.i18n import tr
from pathlib import Path

from PySide6.QtCore import QDeadlineTimer, QDir, QEvent, QItemSelectionModel, QTimer
from PySide6.QtWidgets import QAbstractItemView, QDialog, QFileDialog, QFileSystemModel, QLineEdit, QWidget

from app.config import PROJECT_DIR, resolve_config_path


class _FileSelectionDialog(QFileDialog):
    def __init__(self, parent, title, initial_file, file_filter):
        super().__init__(parent)
        # The native Windows picker pre-fills the filename but exposes no Qt
        # API for selecting its file-list row. Use Qt only for this case.
        self.setOption(QFileDialog.Option.DontUseNativeDialog)
        # Avoid shell icon queries during Qt's asynchronous Windows directory load.
        self.setOption(QFileDialog.Option.DontUseCustomDirectoryIcons)
        self.setWindowTitle(tr(title))
        self.setFileMode(QFileDialog.FileMode.ExistingFile)
        self.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)
        self.setNameFilters(file_filter.split(';;'))
        self._initial_file = Path(initial_file).resolve()
        for name_filter in self.nameFilters():
            patterns = name_filter.rpartition('(')[2].rstrip(')').split()
            if QDir.match(patterns, self._initial_file.name):
                self.selectNameFilter(name_filter)
                break
        self._selection_pending = True
        self._directory_ready = False
        self._selection_deadline = QDeadlineTimer()
        self._select_timer = QTimer(self)
        self._select_timer.setSingleShot(True)
        self._select_timer.timeout.connect(self._select_initial_file)
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.timeout.connect(self._scroll_initial_file)
        self._files = self.findChild(QFileSystemModel)
        self._files.directoryLoaded.connect(self._directory_loaded)
        self._files.layoutChanged.connect(self._queue_initial_selection)
        self._files.rowsInserted.connect(self._queue_initial_selection)
        self.setDirectory(str(self._initial_file.parent))
        # Prefill without a second path lookup while the directory is loading.
        self.findChild(QLineEdit, 'fileNameEdit').setText(self._initial_file.name)
        # Keys are delivered to the view or filename editor, rather than its
        # viewport. Never steal selection after the user has started interacting.
        for widget in [self, *self.findChildren(QWidget)]:
            widget.installEventFilter(self)

    def showEvent(self, event):
        super().showEvent(event)
        self._selection_deadline.setRemainingTime(1500)
        self._queue_initial_selection()

    def eventFilter(self, watched, event):
        if (event.type() in {QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress,
                             QEvent.Type.Wheel, QEvent.Type.TouchBegin}
                or event.type() == QEvent.Type.InputMethod and (event.commitString() or event.preeditString())):
            self._selection_pending = False
        return super().eventFilter(watched, event)

    def _directory_loaded(self, path):
        if Path(path).resolve() == self._initial_file.parent:
            self._directory_ready = True
            # Let the views finish layout/sorting before scrolling to the row.
            self._queue_initial_selection()

    def _queue_initial_selection(self, *_args):
        if self._selection_pending:
            self._scroll_timer.stop()
            # A delayed fallback also works if directoryLoaded was missed.
            self._select_timer.start(0 if self._directory_ready else 75)

    def _select_initial_file(self, *_args):
        if not self._selection_pending:
            return
        index = self._files.index(str(self._initial_file))
        if not index.isValid():
            return
        for view in self.findChildren(QAbstractItemView):
            if view.isVisible() and view.model() is self._files and index.parent() == view.rootIndex():
                remaining = self._selection_deadline.remainingTime()
                if not self._directory_ready and remaining > 0:
                    directory = QDir(str(self._initial_file.parent))
                    expected = directory.entryList(self._files.nameFilters(), self._files.filter())
                    if self._files.rowCount(view.rootIndex()) < len(expected):
                        # An asynchronous model can retain fewer entries than QDir.
                        # Pick its visible target when the normal load wait expires.
                        self._select_timer.start(remaining)
                        return
                view.doItemsLayout()
                view.selectionModel().setCurrentIndex(index,
                    QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
                view.setFocus()
                self._directory_ready = True
                self._scroll_timer.start(0)
                return

    def _scroll_initial_file(self):
        if not self._selection_pending:
            return
        for view in self.findChildren(QAbstractItemView):
            if view.isVisible() and view.model() is self._files:
                view.doItemsLayout()
                view.scrollTo(view.currentIndex(), QAbstractItemView.ScrollHint.PositionAtCenter)
                self._selection_pending = False
                return


def get_open_file_name(parent, title, initial='', file_filter='All files (*)'):
    """Keep native directory browsing; visibly select a known existing file."""
    initial_file = resolve_config_path(initial, PROJECT_DIR) if str(initial).strip() else None
    if initial_file is None or not initial_file.is_file():
        return QFileDialog.getOpenFileName(parent, tr(title), initial, tr(file_filter))
    dialog = _FileSelectionDialog(parent, title, initial_file, file_filter)
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            paths = dialog.selectedFiles()
            if paths:
                return paths[0], dialog.selectedNameFilter()
        return '', ''
    finally:
        dialog.deleteLater()
