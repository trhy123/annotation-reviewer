import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from contextlib import chdir
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QDir, QItemSelectionModel, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractItemView, QFileDialog, QLineEdit

from ui.file_picker import _FileSelectionDialog, get_open_file_name
from ui.operations.inference import OperationsInferenceMixin
from ui.operations.file import OperationsFileMixin


class FilePickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve()
        self.target = self.directory/'z 实验 data.sqlite'
        self.other = self.directory/'a.sqlite'
        self.target.touch()
        self.other.touch()

    def dialog(self, *, details=False, directory_notification=True):
        dialog = _FileSelectionDialog(None, 'Select file', self.target,
                                      'CSV (*.csv);;SQLite (*.sqlite);;All files (*)')
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        if not directory_notification:
            dialog._files.directoryLoaded.disconnect(dialog._directory_loaded)
        if details:
            dialog.setViewMode(QFileDialog.ViewMode.Detail)
        dialog.show()
        for _ in range(500):
            self.app.processEvents()
            views = [view for view in dialog.findChildren(QAbstractItemView)
                     if view.isVisible() and view.model() is dialog._files]
            if views and dialog._directory_ready and not dialog._selection_pending:
                return dialog, views[0]
            QTest.qWait(10)
        self.fail(f'Initial row not selected: ready={dialog._directory_ready}, '
                  f'pending={dialog._selection_pending}, views={[(v.objectName(), dialog._files.rowCount(v.rootIndex())) for v in views]}')

    def test_existing_file_is_selected_in_the_visible_list_and_matching_filter(self):
        dialog, view = self.dialog()
        self.assertEqual(dialog.selectedNameFilter(), 'SQLite (*.sqlite)')
        selected = view.selectionModel().selectedRows()
        self.assertEqual([Path(dialog._files.filePath(index)) for index in selected], [self.target])
        self.assertEqual(Path(dialog._files.filePath(view.currentIndex())), self.target)
        self.assertTrue(view.viewport().rect().intersects(view.visualRect(selected[0])))
        self.assertTrue(dialog.testOption(QFileDialog.Option.DontUseNativeDialog))
        self.assertTrue(view.hasFocus())

    def test_detail_view_selects_the_file_after_sorting(self):
        dialog, view = self.dialog(details=True)
        view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.app.processEvents()
        selected = view.selectionModel().selectedRows()
        self.assertEqual([Path(dialog._files.filePath(index)) for index in selected], [self.target])
        self.assertTrue(view.viewport().rect().intersects(view.visualRect(selected[0])))

    def test_detail_view_selection_recovers_without_a_directory_loaded_signal(self):
        dialog, view = self.dialog(details=True, directory_notification=False)
        selected = view.selectionModel().selectedRows()
        self.assertEqual([Path(dialog._files.filePath(index)) for index in selected], [self.target])
        self.assertTrue(view.viewport().rect().intersects(view.visualRect(selected[0])))

    def test_detail_view_selects_a_loaded_file_when_directory_counts_disagree(self):
        with patch('ui.file_picker.QDir') as directory:
            directory.match.side_effect = QDir.match
            directory.return_value.entryList.return_value = [self.target.name, self.other.name, 'pending.sqlite']
            dialog, view = self.dialog(details=True, directory_notification=False)
        selected = view.selectionModel().selectedRows()
        self.assertEqual([Path(dialog._files.filePath(index)) for index in selected], [self.target])
        self.assertTrue(view.viewport().rect().intersects(view.visualRect(selected[0])))

    def test_initial_selection_waits_for_all_directory_rows_and_scrolls_to_last_file(self):
        for number in range(300):
            (self.directory/f'b{number:03d}.sqlite').touch()
        dialog, view = self.dialog(details=True)
        selected = view.selectionModel().selectedRows()
        self.assertEqual(dialog._files.rowCount(view.rootIndex()), 302)
        self.assertEqual([Path(dialog._files.filePath(index)) for index in selected], [self.target])
        self.assertTrue(view.viewport().rect().intersects(view.visualRect(selected[0])))

    def test_later_directory_notifications_do_not_replace_user_selection(self):
        dialog, view = self.dialog()
        index = dialog._files.index(str(self.other))
        view.selectionModel().setCurrentIndex(index,
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        dialog._select_initial_file(str(self.directory))
        self.assertEqual(Path(dialog._files.filePath(view.currentIndex())), self.other)
        self.assertEqual(dialog.selectedFiles(), [str(self.other).replace('\\', '/')])

    def test_user_click_cancels_a_pending_initial_selection(self):
        dialog, view = self.dialog()
        dialog._selection_pending = True
        index = dialog._files.index(str(self.other))
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center())
        dialog._select_initial_file(str(self.directory))
        self.assertFalse(dialog._selection_pending)
        self.assertEqual(Path(dialog._files.filePath(view.currentIndex())), self.other)

    def test_keyboard_list_selection_cancels_pending_initial_selection(self):
        dialog, view = self.dialog(details=True)
        view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.app.processEvents()
        dialog._selection_pending = True
        QTest.keyClick(view, Qt.Key.Key_Home)
        dialog._select_initial_file(str(self.directory))
        self.assertFalse(dialog._selection_pending)
        self.assertEqual(Path(dialog._files.filePath(view.currentIndex())), self.other)

    def test_typing_filename_cancels_pending_initial_selection(self):
        dialog, view = self.dialog()
        filename = dialog.findChild(QLineEdit, 'fileNameEdit')
        self.assertIsNotNone(filename)
        filename.setFocus()
        filename.selectAll()
        dialog._selection_pending = True
        QTest.keyClicks(filename, self.other.name)
        dialog._select_initial_file(str(self.directory))
        self.assertFalse(dialog._selection_pending)
        self.assertEqual(filename.text(), self.other.name)
        self.assertTrue(filename.hasFocus())

    def test_destroying_dialog_cancels_queued_initialization(self):
        dialog = _FileSelectionDialog(None, 'Select', self.target, 'SQLite (*.sqlite)')
        dialog._directory_ready = True
        dialog._select_timer.start(0)
        dialog._scroll_timer.start(0)
        with patch('sys.excepthook') as report:
            dialog.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QTest.qWait(20)
        report.assert_not_called()

    def test_directory_missing_and_blank_starts_keep_native_browsing(self):
        for initial in (str(self.directory), str(self.directory/'missing.sqlite'), ''):
            with self.subTest(initial=initial), patch('ui.file_picker.QFileDialog.getOpenFileName',
                    return_value=('', '')) as choose:
                self.assertEqual(get_open_file_name(None, 'Title', initial, 'SQLite (*.sqlite)'), ('', ''))
                choose.assert_called_once_with(None, 'Title', initial, 'SQLite (*.sqlite)')

    def test_existing_file_accepts_and_cancel_does_not_return_a_filename(self):
        QTimer.singleShot(50, lambda: QApplication.activeModalWidget().accept())
        selected, chosen_filter = get_open_file_name(None, 'Select', str(self.target), 'SQLite (*.sqlite)')
        self.assertEqual(Path(selected), self.target)
        self.assertEqual(chosen_filter, 'SQLite (*.sqlite)')
        QTimer.singleShot(50, lambda: QApplication.activeModalWidget().reject())
        self.assertEqual(get_open_file_name(None, 'Select', str(self.target), 'SQLite (*.sqlite)'), ('', ''))

    def test_relative_config_start_resolves_from_application_not_cwd(self):
        project = self.directory/'application'
        project.mkdir()
        with patch('app.paths.application_data_root',return_value=project), patch('ui.file_picker.PROJECT_DIR', project), chdir(self.directory):
            QTimer.singleShot(50, lambda: QApplication.activeModalWidget().accept())
            selected, _ = get_open_file_name(None, 'Select', '../' + self.target.name, 'SQLite (*.sqlite)')
        self.assertEqual(Path(selected), self.target)

    def test_inference_model_chooser_passes_the_existing_file(self):
        main = SimpleNamespace(inference_model_edit=QLineEdit(str(self.target)), settings=Mock())
        with patch('ui.operations.inference.get_open_file_name', return_value=('', '')) as choose:
            OperationsInferenceMixin.choose_inference_model_file(main)
        self.assertEqual(choose.call_args.args[2], str(self.target))
        self.assertIn('*.pt', choose.call_args.args[3])

    def test_display_boutlist_chooser_uses_shared_picker_and_cancel_preserves_text(self):
        main = SimpleNamespace(default_boutlist_edit=QLineEdit(str(self.target)))
        with patch('ui.operations.file.get_open_file_name', return_value=('', '')) as choose:
            OperationsFileMixin.choose_default_boutlist(main)
        self.assertEqual(choose.call_args.args[2], str(self.target))
        self.assertEqual(main.default_boutlist_edit.text(), str(self.target))


if __name__ == '__main__':
    unittest.main()
