import csv
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit, QStyle, QStyleOptionViewItem, QWidget

from core.boutlist_edit import BoutlistConflict, BoutlistEditor
from ui.boutlist_dialog import BoutSelectDialog
from ui.tables import toggle_configured_table_sort
from app.config import resolve_boutlist_path


class BoutlistFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'bouts.csv'
        self.content = 'bout_id,Custom,detection_csv,JSON\r\n002,1.2300,old.csv,"{""a"": 1}"\r\n001,2.3000,other.csv,\r\n'
        self.path.write_bytes(self.content.encode('utf-8-sig'))
        self.editor = BoutlistEditor(self.path)


class BoutlistEditorTests(BoutlistFixture, unittest.TestCase):
    def test_unchanged_does_not_write_or_record(self):
        with patch('core.boutlist_edit.os.replace') as replace:
            self.assertIsNone(self.editor.commit(0, 'Custom', '1.2300'))
        replace.assert_not_called()
        self.assertEqual(self.editor.undo_stack, [])

    def test_commit_undo_redo_preserve_other_text_and_header(self):
        self.editor.commit(0, 'Custom', 'new text, with comma')
        self.assertTrue(self.editor.changed(0, 'Custom'))
        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        self.assertIn(b'\r\n', raw)
        with self.path.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.reader(stream))
        self.assertEqual(rows[0], ['bout_id', 'Custom', 'detection_csv', 'JSON'])
        self.assertEqual(rows[1], ['002', 'new text, with comma', 'old.csv', '{"a": 1}'])
        self.assertEqual(rows[2], ['001', '2.3000', 'other.csv', ''])
        self.editor.undo()
        self.assertFalse(self.editor.changed(0, 'Custom'))
        self.assertEqual(self.path.read_bytes(), self.content.encode('utf-8-sig'))
        self.editor.redo()
        self.assertEqual(self.editor.value(0, 'Custom'), 'new text, with comma')

    def test_new_change_discards_redo_and_reload_preserves_stack(self):
        self.editor.commit(0, 'Custom', 'a')
        self.editor.reload()
        self.assertEqual(len(self.editor.undo_stack), 1)
        self.editor.undo()
        self.editor.commit(1, 'bout_id', '0001')
        self.assertEqual(self.editor.redo_stack, [])

    def test_failed_atomic_replace_does_not_change_file_or_stack(self):
        with patch('core.boutlist_edit.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.editor.commit(0, 'Custom', 'new')
        self.assertEqual(self.path.read_bytes(), self.content.encode('utf-8-sig'))
        self.assertEqual(self.editor.value(0, 'Custom'), '1.2300')
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_external_change_is_not_overwritten_and_undo_does_not_pop(self):
        self.editor.commit(0, 'Custom', 'a')
        external = self.path.read_bytes().replace(b'002', b'009')
        self.path.write_bytes(external)
        with self.assertRaises(BoutlistConflict):
            self.editor.undo()
        self.assertEqual(len(self.editor.undo_stack), 1)
        self.assertEqual(self.path.read_bytes(), external)
        self.editor.reload()
        self.assertEqual(self.editor.undo_stack, [])

    def test_trusted_sync_retains_history_and_undo_preserves_synced_cell(self):
        self.editor.commit(0, 'Custom', 'a')
        self.path.write_bytes(self.path.read_bytes().replace(b'old.csv', b'new.sqlite'))
        self.editor.reload(trusted=True)
        self.editor.undo()
        self.assertEqual(self.editor.value(0, 'detection_csv'), 'new.sqlite')
        self.assertEqual(self.editor.value(0, 'Custom'), '1.2300')


class BoutlistDialogTests(BoutlistFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        BoutlistFixture.setUp(self)
        self.project = (self.path.parent/'application').resolve()
        self.project.mkdir()
        self.enterContext(patch('app.config.PROJECT_DIR', self.project))
        self.enterContext(patch('ui.boutlist_dialog.PROJECT_DIR', self.project))

    def dialog(self, parent=None):
        dialog = BoutSelectDialog(pd.DataFrame(self.editor.rows, columns=self.editor.columns), parent, editor=self.editor)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        return dialog

    def test_locate_all_cell_paths_without_launching_the_files(self):
        dialog = self.dialog()
        for name in ('a.boris','b.boris'):
            (self.path.parent/name).touch()
        dialog.table.setCurrentCell(0,2)
        item = dialog.table.currentItem()
        item.setText('a.boris; b.boris')
        with patch('ui.boutlist_dialog.sys.platform','win32'), patch('ui.boutlist_dialog.subprocess.Popen') as launch:
            dialog.locate_button.click()
            self.assertEqual([Path(call.args[0][-1]).name for call in launch.call_args_list], ['a.boris','b.boris'])
            self.assertTrue(all(call.args[0][:2] == ['explorer.exe','/select,'] for call in launch.call_args_list))
            item.setText('a.boris; missing.boris')
            with patch('ui.boutlist_dialog.QMessageBox.warning') as warning:
                dialog.locate_button.click()
                warning.assert_called_once()
            self.assertEqual(launch.call_count,2)

    def test_modeless_edit_flags_button_state_and_color(self):
        dialog = self.dialog()
        self.assertFalse(dialog.isModal())
        self.assertFalse(dialog.undo_button.isEnabled())
        self.assertFalse(dialog.browse_button.isEnabled())
        dialog.edit_button.setChecked(True)
        self.assertTrue(dialog.browse_button.isEnabled())
        dialog.table.item(0, 1).setText('changed')
        self.assertTrue(dialog.undo_button.isEnabled())
        accent = QApplication.palette().color(getattr(QPalette.ColorRole, 'Accent', QPalette.ColorRole.Highlight))
        self.assertEqual(dialog.table.item(0, 1).foreground().color(), accent)
        option = QStyleOptionViewItem()
        dialog.delegate.initStyleOption(option, dialog.table.model().index(0, 1))
        self.assertEqual(option.palette.color(QPalette.ColorRole.HighlightedText), accent)
        dialog.step(redo=False)
        self.assertEqual(dialog.table.item(0, 1).text(), '1.2300')
        self.assertTrue(dialog.redo_button.isEnabled())
        dialog.edit_button.setChecked(False)
        self.assertFalse(dialog.redo_button.isEnabled())
        self.assertFalse(dialog.browse_button.isEnabled())
        dialog.step(redo=True)
        self.assertEqual(dialog.table.item(0, 1).text(), '1.2300')

    def test_independent_normal_window_and_compact_open_controls(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        dialog = self.dialog(parent)
        self.assertIsNone(dialog.parentWidget())
        self.assertEqual(dialog.windowType(), Qt.WindowType.Window)
        self.assertTrue(dialog.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint)
        self.assertTrue(dialog.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint)
        self.assertFalse(dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        layout = dialog.layout().itemAt(1).layout()
        self.assertEqual([layout.itemAt(i).widget() for i in range(4)],
                         [dialog.edit_button, dialog.undo_button, dialog.redo_button, dialog.browse_button])
        self.assertLess(dialog.undo_button.width(), dialog.edit_button.sizeHint().width())
        self.assertEqual(dialog.browse_button.width(), dialog.edit_button.width())
        self.assertIsNone(dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel))
        button = dialog.buttons.button(QDialogButtonBox.StandardButton.Open)
        self.assertIn('currently open bout', button.toolTip())

    def test_browse_active_sorted_cell_saves_path_and_undo_redo(self):
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        toggle_configured_table_sort(dialog.table, 0)
        self.assertEqual(dialog.source_row(0), 1)
        dialog.table.editItem(dialog.table.item(0, 2))
        self.app.processEvents()
        self.assertIsInstance(dialog.delegate.editor, QLineEdit)
        selected = self.path.parent/'result with spaces.sqlite'
        selected.touch()
        relative = os.path.relpath(selected.resolve(), self.project.resolve())
        with patch('ui.boutlist_dialog.get_open_file_name', return_value=(str(selected), '')) as choose:
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
        choose.assert_called_once()
        self.assertEqual(Path(choose.call_args.args[2]).resolve(), self.path.parent.resolve())
        self.assertEqual(self.editor.value(1, 'detection_csv'), relative)
        self.assertEqual(self.editor.value(0, 'detection_csv'), 'old.csv')
        self.assertEqual(len(self.editor.undo_stack), 1)
        dialog.step(redo=False)
        self.assertEqual(self.editor.value(1, 'detection_csv'), 'other.csv')
        dialog.step(redo=True)
        with self.path.open(encoding='utf-8-sig', newline='') as stream:
            saved = list(csv.reader(stream))
        self.assertEqual(saved[2][2], relative)
        self.assertEqual(resolve_boutlist_path(saved[2][2], self.path), selected.resolve())

    def test_browse_preselects_relative_file_from_application_root(self):
        source = self.path.parent/'OriginVideos'/'实验5'/'2-M15R （00.05.47）.sqlite'
        source.parent.mkdir(parents=True)
        source.touch()
        relative = os.path.relpath(source.resolve(), self.project.resolve())
        self.editor.commit(0, 'detection_csv', relative)
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        dialog.table.editItem(dialog.table.item(0, 2))
        self.app.processEvents()
        with patch('ui.boutlist_dialog.get_open_file_name', return_value=(str(source), '')) as choose:
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
        self.assertEqual(Path(choose.call_args.args[2]), source.resolve())
        self.assertEqual(self.editor.value(0, 'detection_csv'), relative)
        self.assertEqual(len(self.editor.undo_stack), 1)  # Selecting the same relative text does not write again.

    def test_browse_directory_and_cross_volume_fallback(self):
        self.editor.commit(0, 'detection_csv', str(self.project))
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        dialog.table.editItem(dialog.table.item(0, 2))
        self.app.processEvents()
        selected = self.path.parent/'different-drive.sqlite'
        selected.touch()
        with patch('ui.boutlist_dialog.get_open_file_name', return_value=(str(selected), '')) as choose, \
                patch('ui.boutlist_dialog.os.path.relpath', side_effect=ValueError('different drives')):
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
        self.assertEqual(Path(choose.call_args.args[2]), self.project.resolve())
        self.assertEqual(self.editor.value(0, 'detection_csv'), str(selected.resolve()))

    def test_browse_requires_active_editor_and_cancel_preserves_text(self):
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        with patch('ui.boutlist_dialog.QMessageBox.information') as message, \
                patch('ui.boutlist_dialog.get_open_file_name') as choose:
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
        message.assert_called_once()
        choose.assert_not_called()
        dialog.table.editItem(dialog.table.item(0, 2))
        self.app.processEvents()
        with patch('ui.boutlist_dialog.get_open_file_name', return_value=('', '')):
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(self.path.read_bytes(), self.content.encode('utf-8-sig'))
        dialog.table.editItem(dialog.table.item(0, 2))
        self.app.processEvents()
        dialog.delegate.editor.setText('typed.sqlite')
        with patch('ui.boutlist_dialog.get_open_file_name', return_value=('', '')):
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.editor.value(0, 'detection_csv'), 'typed.sqlite')
        self.assertEqual(len(self.editor.undo_stack), 1)
        dialog.step(redo=False)
        self.assertEqual(self.editor.value(0, 'detection_csv'), 'old.csv')

    def test_browse_external_change_does_not_overwrite_file(self):
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        dialog.table.editItem(dialog.table.item(0, 2))
        self.app.processEvents()
        external = self.content.replace('1.2300', '9.9999').encode('utf-8-sig')
        def choose(*args):
            self.path.write_bytes(external)
            return str(self.path.parent/'result.sqlite'), ''
        with patch('ui.boutlist_dialog.get_open_file_name', side_effect=choose), \
                patch('ui.boutlist_dialog.QMessageBox.warning') as warning:
            QTest.mouseClick(dialog.browse_button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
        warning.assert_called_once()
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(dialog.table.item(0, 2).text(), 'old.csv')

    def test_sorted_cell_edits_and_centering_use_source_row(self):
        dialog = self.dialog()
        dialog.edit_button.setChecked(True)
        toggle_configured_table_sort(dialog.table, 0)
        self.assertEqual(dialog.source_row(0), 1)
        dialog.table.item(0, 1).setText('edited second source row')
        self.assertEqual(self.editor.value(1, 'Custom'), 'edited second source row')
        self.assertEqual(self.editor.value(0, 'Custom'), '1.2300')
        dialog.refresh()
        self.assertEqual(dialog.source_row(0), 1)
        self.assertEqual(dialog.table.item(0, 1).text(), 'edited second source row')
        dialog.center_source_row(0)
        self.assertEqual(dialog.source_row(dialog.table.currentRow()), 0)

    def test_open_row_tint_and_header_selection_follow_sorted_rows(self):
        dialog = self.dialog()
        dialog.show()
        dialog.center_source_row(0)
        toggle_configured_table_sort(dialog.table, 0)
        table = dialog.table
        dialog.edit_button.setChecked(True)
        row_header = table.verticalHeader()
        QTest.mouseClick(row_header.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(row_header.width()//2, row_header.sectionSize(0)//2))
        self.assertEqual(dialog.source_row(table.currentRow()), 1)
        self.assertTrue(table.selectionModel().isRowSelected(0))

        table.setCurrentCell(0, 1)
        self.assertFalse(table.selectionModel().isRowSelected(0))
        column_header = table.horizontalHeader()
        QTest.mouseClick(column_header.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(column_header.sectionSize(0)//2, column_header.height()//2))
        self.assertTrue(table.selectionModel().isRowSelected(0))
        option = QStyleOptionViewItem()
        option.state |= QStyle.StateFlag.State_Selected
        dialog.delegate.initStyleOption(option, table.model().index(1, 0))
        self.assertEqual(dialog.source_row(1), 0)
        self.assertLess(option.backgroundBrush.color().alpha(), 100)
        self.assertFalse(option.state & QStyle.StateFlag.State_Selected)

    def test_cancel_and_reopen_keep_saved_changes_and_undo(self):
        dialog = self.dialog()
        dialog.edit_button.setChecked(True)
        dialog.table.item(0, 1).setText('saved')
        dialog.reject()
        self.assertEqual(self.editor.value(0, 'Custom'), 'saved')
        other = self.dialog()
        other.edit_button.setChecked(True)
        other.step(redo=False)
        self.assertEqual(other.table.item(0, 1).text(), '1.2300')

    def test_double_click_in_edit_does_not_accept(self):
        dialog = self.dialog()
        accepted = []
        dialog.openRequested.connect(lambda: accepted.append(True))
        dialog.edit_button.setChecked(True)
        dialog.cell_double_clicked(0, 1)
        self.assertEqual(accepted, [])
        dialog.edit_button.setChecked(False)
        dialog.cell_double_clicked(0, 1)
        self.assertEqual(accepted, [True])

    def test_open_keeps_window_visible(self):
        dialog=self.dialog();dialog.show()
        opened=[]
        dialog.openRequested.connect(lambda:opened.append(dialog.selected_index))
        dialog.accept_row(0)
        self.assertEqual(opened,[0])
        self.assertTrue(dialog.isVisible())

    def test_closed_window_keeps_checking_external_changes(self):
        dialog=self.dialog();dialog.show();dialog.reject()
        self.assertFalse(dialog.isVisible())
        self.path.write_bytes(self.path.read_bytes().replace(b'other.csv',b'external.sqlite'))
        QTest.qWait(1150)
        self.assertEqual(self.editor.value(1,'detection_csv'),'external.sqlite')
        dialog.show()
        self.assertEqual(dialog.table.item(1,2).foreground().color().getRgb()[:3],(165,70,45))

    def test_reload_marks_internal_and_external_cells_and_keeps_internal_baseline(self):
        dialog=self.dialog();dialog.show()
        self.editor.commit(0,'Custom','manual')
        self.path.write_bytes(self.path.read_bytes().replace(b'old.csv',b'main.sqlite'))
        dialog.refresh(trusted=True)
        accent=QApplication.palette().color(getattr(QPalette.ColorRole,'Accent',QPalette.ColorRole.Highlight))
        self.assertEqual(dialog.table.item(0,2).foreground().color(),accent)
        self.path.write_bytes(self.path.read_bytes().replace(b'other.csv',b'external.sqlite'))
        dialog.check_external_changes()
        self.assertEqual(dialog.table.item(1,2).foreground().color().getRgb()[:3],(165,70,45))
        self.assertEqual(dialog.table.item(0,2).foreground().color(),accent)
        self.assertEqual(dialog.table.item(0,1).foreground().color(),accent)

    def test_external_write_during_cell_edit_preserves_disk_version(self):
        from PySide6.QtCore import QTimer
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        dialog.table.editItem(dialog.table.item(0, 1))
        self.app.processEvents()
        editor = dialog.delegate.editor
        editor.setText('local edit')
        external = self.path.read_bytes().replace(b'1.2300', b'external')
        self.path.write_bytes(external)
        warnings = []
        def dismiss():
            box = self.app.activeModalWidget()
            if box:
                warnings.append(box.windowTitle())
                box.accept()
        timer = QTimer(dialog)
        timer.timeout.connect(dismiss)
        timer.start(100)
        QTest.keyClick(editor, Qt.Key.Key_Return)
        QTest.qWait(350)
        timer.stop()
        dialog.check_external_changes()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(dialog.table.item(0, 1).text(), 'external')

    def test_focus_change_commits_and_editor_shortcut_is_local(self):
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        self.addCleanup(parent.close)
        dialog = self.dialog(parent)
        dialog.show()
        dialog.edit_button.setChecked(True)
        dialog.table.editItem(dialog.table.item(0, 1))
        self.app.processEvents()
        editor = dialog.delegate.editor
        self.assertIsInstance(editor, QLineEdit)
        editor.selectAll()
        QTest.keyClicks(editor, 'new value')
        QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(self.editor.undo_stack), 0)
        editor.setText('saved on deactivate')
        QApplication.sendEvent(dialog, QEvent(QEvent.Type.WindowDeactivate))
        self.app.processEvents()
        self.assertEqual(self.editor.value(0, 'Custom'), 'saved on deactivate')
        QTest.keyClick(dialog.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.editor.value(0, 'Custom'), '1.2300')

    def test_enter_commits_escape_discards_only_active_text(self):
        dialog = self.dialog()
        dialog.show()
        dialog.edit_button.setChecked(True)
        dialog.table.editItem(dialog.table.item(0, 1))
        self.app.processEvents()
        editor = dialog.delegate.editor
        editor.setText('not committed')
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(dialog.table.item(0, 1).text(), '1.2300')
        dialog.table.editItem(dialog.table.item(0, 1))
        self.app.processEvents()
        editor = dialog.delegate.editor
        editor.setText('committed')
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(self.editor.value(0, 'Custom'), 'committed')
        self.assertEqual(len(self.editor.undo_stack), 1)


if __name__ == '__main__':
    unittest.main()
