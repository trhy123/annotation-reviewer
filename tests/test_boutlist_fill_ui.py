import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMenu, QTableWidgetSelectionRange

from core.boutlist_edit import BoutlistEditor
from ui.boutlist_dialog import BoutSelectDialog
from ui.tables import toggle_configured_table_sort


class BoutlistFillUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'bouts.csv'
        self.path.write_text('bout_id,a,b,c\n004,004,B4,C4\n001,001,B1,C1\n003,003,B3,C3\n002,002,B2,C2\n', encoding='utf8')
        self.editor = BoutlistEditor(self.path)
        self.dialog = BoutSelectDialog(pd.DataFrame(self.editor.rows, columns=self.editor.columns), editor=self.editor)
        self.addCleanup(self.dialog.deleteLater)
        self.addCleanup(self.dialog.close)
        self.dialog.show()
        self.app.processEvents()

    def drag(self, origin, target, *, series=False, cancel=False, choice=None, columns=None):
        table = self.dialog.table
        table.setCurrentCell(*origin)
        if columns is not None:
            table.setRangeSelected(QTableWidgetSelectionRange(origin[0],columns[0],origin[0],columns[-1]),True)
        self.app.processEvents()
        handle = table.fill_handle_rect().center()
        QTest.mouseMove(table.viewport(), handle)
        self.app.processEvents()
        end = table.visualRect(table.model().index(*target)).center()
        class ChoosingMenu(QMenu):
            def exec(menu, *_):
                if choice is not None:
                    choice()
                return None if cancel else menu.actions()[int(series)]
        with patch('ui.boutlist_dialog.QMenu', ChoosingMenu):
            QTest.mousePress(table.viewport(), Qt.MouseButton.LeftButton, pos=handle)
            QTest.mouseMove(table.viewport(), end)
            QTest.mouseRelease(table.viewport(), Qt.MouseButton.LeftButton, pos=end)
            self.app.processEvents()

    def test_multi_column_copy_and_up_series_are_atomic_and_keep_sort_order(self):
        self.dialog.edit_button.setChecked(True)
        self.drag((0,1),(3,3),columns=(1,2,3))
        self.assertEqual([row[1:] for row in self.editor.rows],[['004','B4','C4']]*4)
        self.assertEqual(len(self.editor.undo_stack),1)
        self.dialog.step(redo=False)
        toggle_configured_table_sort(self.dialog.table,0)
        self.drag((3,1),(0,2),columns=(1,2),series=True)
        self.assertEqual([self.editor.value(self.dialog.source_row(r),'a') for r in range(4)],['001','002','003','004'])
        self.assertEqual([self.editor.value(r,'b') for r in range(4)],['B4']*4)
        self.assertEqual(len(self.editor.undo_stack),1)

    def test_non_edit_has_no_handle_or_fill_and_editor_hides_handle(self):
        table = self.dialog.table
        table.setCurrentCell(0, 1)
        self.assertTrue(table.fill_handle_rect().isEmpty())
        self.dialog.fill_cells(0, 1, 3, 1)
        self.assertEqual(self.editor.undo_stack, [])
        self.dialog.edit_button.setChecked(True)
        self.assertFalse(table.fill_handle_rect().isEmpty())
        table.editItem(table.item(0, 1))
        self.app.processEvents()
        self.assertIsInstance(self.dialog.delegate.editor, QLineEdit)
        self.assertTrue(table.fill_handle_rect().isEmpty())
        QTest.keyClick(self.dialog.delegate.editor, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(table.fill_handle_rect().isEmpty())
        self.dialog.edit_button.setChecked(False)
        self.assertTrue(table.fill_handle_rect().isEmpty())

    def test_sorted_down_fill_is_one_transaction_with_batch_keyboard_undo_redo(self):
        self.dialog.edit_button.setChecked(True)
        toggle_configured_table_sort(self.dialog.table, 0)
        self.assertEqual([self.dialog.source_row(r) for r in range(4)], [1, 3, 2, 0])
        before = self.path.read_bytes()
        saved = []
        self.dialog.cellSaved.connect(lambda row, column, value: saved.append((row, column, value)))
        self.drag((0, 1), (3, 1))
        self.assertEqual([self.editor.value(r, 'a') for r in range(4)], ['001']*4)
        self.assertEqual(len(self.editor.undo_stack), 1)
        self.assertEqual([edit.row for edit in self.editor.undo_stack[0].edits], [3, 2, 0])
        self.assertEqual(saved, [(3, 'a', '001'), (2, 'a', '001'), (0, 'a', '001')])
        QTest.keyClick(self.dialog.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.editor.redo_stack), 1)
        QTest.keyClick(self.dialog.table, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual([self.editor.value(r, 'a') for r in range(4)], ['001']*4)

    def test_up_series_follows_drag_order(self):
        self.dialog.edit_button.setChecked(True)
        self.drag((3, 1), (0, 1), series=True)
        self.assertEqual([self.editor.value(r, 'a') for r in range(4)], ['-001', '000', '001', '002'])
        self.assertEqual(len(self.editor.undo_stack), 1)

    def test_sorting_column_batch_keeps_every_item_with_its_source_identity(self):
        self.dialog.edit_button.setChecked(True)
        table = self.dialog.table
        table.setSortingEnabled(True)
        table.sortItems(1, Qt.SortOrder.AscendingOrder)
        self.drag((3, 1), (0, 1), series=True)
        self.assertTrue(table.isSortingEnabled())
        for row in range(table.rowCount()):
            source = self.dialog.source_row(row)
            for column, name in enumerate(self.editor.columns):
                self.assertEqual(table.item(row, column).text(), self.editor.value(source, name))
        self.dialog.step(redo=False)
        for row in range(table.rowCount()):
            source = self.dialog.source_row(row)
            self.assertEqual(table.item(row, 1).text(), self.editor.value(source, 'a'))

    def test_right_and_left_fill_support_same_row(self):
        self.dialog.edit_button.setChecked(True)
        self.drag((0, 1), (0, 3), series=True)
        self.assertEqual(self.editor.rows[0], ['004', '004', '005', '006'])
        self.dialog.step(redo=False)
        self.drag((0, 3), (0, 0))
        self.assertEqual(self.editor.rows[0], ['C4']*4)
        self.assertEqual(len(self.editor.undo_stack), 1)

    def test_left_series_decrements_and_preserves_leading_zeroes(self):
        self.dialog.edit_button.setChecked(True)
        self.drag((0, 1), (0, 0), series=True)
        self.assertEqual(self.editor.rows[0], ['003', '004', 'B4', 'C4'])
        self.assertEqual(len(self.editor.undo_stack), 1)

    def test_diagonal_drag_uses_one_dominant_axis(self):
        self.dialog.edit_button.setChecked(True)
        self.drag((0, 1), (2, 2))
        self.assertEqual([self.editor.value(r, 'a') for r in range(4)], ['004', '004', '004', '002'])
        self.assertEqual([self.editor.value(r, 'b') for r in range(4)], ['B4', 'B1', 'B3', 'B2'])

    def test_cancel_menu_and_unchanged_fill_do_not_write(self):
        self.dialog.edit_button.setChecked(True)
        before = self.path.read_bytes()
        self.drag((0, 1), (3, 1), cancel=True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.editor.undo_stack, [])
        self.drag((0, 1), (3, 1))
        with patch('core.boutlist_edit.os.replace') as replace:
            self.drag((0, 1), (3, 1))
        replace.assert_not_called()
        self.assertEqual(len(self.editor.undo_stack), 1)

    def test_external_change_after_drag_does_not_write_or_update_cells(self):
        self.dialog.edit_button.setChecked(True)
        before = self.path.read_bytes()
        external = before.replace(b'B1', b'external')
        with patch('ui.boutlist_dialog.QMessageBox.warning') as warning:
            self.drag((0, 1), (3, 1), choice=lambda: self.path.write_bytes(external))
        warning.assert_called_once()
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(self.dialog.table.item(1, 1).text(), '001')

    def test_failed_atomic_fill_preserves_table_and_history(self):
        self.dialog.edit_button.setChecked(True)
        before = self.path.read_bytes()
        with patch('core.boutlist_edit.os.replace', side_effect=PermissionError('locked')), \
                patch('ui.boutlist_dialog.QMessageBox.warning') as warning:
            self.drag((0, 1), (3, 1))
        warning.assert_called_once()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(self.dialog.table.item(1, 1).text(), '001')

    def test_text_undo_stays_local_after_batch_and_open_uses_selected_cell(self):
        self.dialog.edit_button.setChecked(True)
        self.drag((0, 1), (3, 1))
        self.dialog.table.editItem(self.dialog.table.item(0, 1))
        self.app.processEvents()
        editor = self.dialog.delegate.editor
        editor.selectAll()
        QTest.keyClicks(editor, 'typed')
        QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(self.editor.undo_stack), 1)
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.dialog.table.setCurrentCell(2, 1)
        self.dialog.accept_current()
        self.assertEqual(self.dialog.selected_index, 2)


if __name__ == '__main__':
    unittest.main()
