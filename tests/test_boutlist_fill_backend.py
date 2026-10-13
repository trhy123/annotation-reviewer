import csv
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.boutlist_edit import BoutlistConflict, BoutlistEditor, CellBatch, CellEdit, fill_values


class BoutlistFillBackendTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'bouts.csv'
        self.content = ('bout_id,value,path,JSON\r\n'
                        '001,1.2300,old.sqlite,"{""a"": 1}"\r\n'
                        '002,2.3000,..\\目标 文件.sqlite,\r\n'
                        '003,3.0000,other.sqlite,\r\n')
        self.path.write_bytes(self.content.encode('utf-8-sig'))
        self.editor = BoutlistEditor(self.path)

    def test_batch_one_write_one_undo_and_redo_preserve_text(self):
        with patch('core.boutlist_edit.os.replace', wraps=os.replace) as replace:
            batch = self.editor.commit_cells([(2, 'value', '9.9000'), (0, 'value', '8.8000')])
            self.assertIsInstance(batch, CellBatch)
            self.assertEqual(len(batch.edits), 2)
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(len(self.editor.undo_stack), 1)
            self.assertTrue(self.editor.changed(0, 'value'))
            self.assertTrue(self.editor.changed(2, 'value'))
            saved = self.path.read_bytes()
            self.assertTrue(saved.startswith(b'\xef\xbb\xbf'))
            rows = list(csv.reader(io.StringIO(saved.decode('utf-8-sig'))))
            self.assertEqual(rows[1], ['001', '8.8000', 'old.sqlite', '{"a": 1}'])
            self.assertEqual(rows[2], ['002', '2.3000', '..\\目标 文件.sqlite', ''])
            self.assertEqual(rows[3], ['003', '9.9000', 'other.sqlite', ''])
            self.assertIs(self.editor.undo(), batch)
            self.assertEqual(replace.call_count, 2)
            self.assertEqual(self.path.read_bytes(), self.content.encode('utf-8-sig'))
            self.assertFalse(self.editor.changed(0, 'value'))
            self.assertFalse(self.editor.changed(2, 'value'))
            self.assertIs(self.editor.redo(), batch)
            self.assertEqual(replace.call_count, 3)
            self.assertEqual(self.path.read_bytes(), saved)

    def test_unchanged_batch_never_writes_and_single_edit_stays_compatible(self):
        with patch('core.boutlist_edit.os.replace') as replace:
            self.assertIsNone(self.editor.commit_cells([(0, 'value', '1.2300'), (1, 'value', '2.3000')]))
        replace.assert_not_called()
        change = self.editor.commit(1, 'value', '5')
        self.assertIsInstance(change, CellEdit)
        self.assertIs(self.editor.undo(), change)
        self.assertIs(self.editor.redo(), change)

    def test_batch_filters_unchanged_cells_and_clears_redo(self):
        self.editor.commit(0, 'value', '5')
        self.editor.undo()
        batch = self.editor.commit_cells([(0, 'value', '1.2300'), (2, 'value', '6')])
        self.assertEqual([(c.row, c.after) for c in batch.edits], [(2, '6')])
        self.assertEqual(self.editor.redo_stack, [])

    def test_failed_write_changes_neither_cells_history_nor_baseline(self):
        with patch('core.boutlist_edit.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaises(PermissionError):
                self.editor.commit_cells([(0, 'value', '7'), (1, 'value', '8')])
        self.assertEqual(self.path.read_bytes(), self.content.encode('utf-8-sig'))
        self.assertEqual(self.editor.value(0, 'value'), '1.2300')
        self.assertEqual(self.editor.value(1, 'value'), '2.3000')
        self.assertEqual(self.editor.undo_stack, [])
        self.assertEqual(self.editor.baseline, {})
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_external_change_blocks_entire_batch_and_failed_undo_retains_stack(self):
        self.editor.commit_cells([(0, 'value', '7'), (1, 'value', '8')])
        external = self.path.read_bytes().replace(b'other.sqlite', b'changed.sqlite')
        self.path.write_bytes(external)
        with self.assertRaises(BoutlistConflict):
            self.editor.undo()
        self.assertEqual(len(self.editor.undo_stack), 1)
        self.assertEqual(self.editor.redo_stack, [])
        with self.assertRaises(BoutlistConflict):
            self.editor.commit_cells([(0, 'value', '9'), (2, 'value', '10')])
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(self.editor.value(0, 'value'), '7')

    def test_conflict_during_write_never_replaces_external_file(self):
        external = self.content.replace('other.sqlite', 'external.sqlite').encode('utf-8-sig')
        def write_external(_fd):
            self.path.write_bytes(external)
        with patch('core.boutlist_edit.os.fsync', side_effect=write_external), \
             patch('core.boutlist_edit.os.replace') as replace:
            with self.assertRaises(BoutlistConflict):
                self.editor.commit_cells([(0, 'value', '7'), (1, 'value', '8')])
        replace.assert_not_called()
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(self.editor.value(0, 'value'), '1.2300')
        self.assertEqual(self.editor.undo_stack, [])

    def test_invalid_target_rejects_batch_before_any_write(self):
        for changes in ([(0, 'value', '7'), (99, 'value', '8')],
                        [(0, 'value', '7'), (0, 'value', '8')],
                        [(0, 'value', '7'), (1, 'missing', '8')]):
            with patch('core.boutlist_edit.os.replace') as replace:
                with self.assertRaises(ValueError):
                    self.editor.commit_cells(changes)
            replace.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.content.encode('utf-8-sig'))

    def test_independent_files_keep_independent_batch_history(self):
        other = self.path.with_name('other.csv')
        other.write_bytes(self.path.read_bytes())
        editor = BoutlistEditor(other)
        self.editor.commit_cells([(0, 'value', '7'), (1, 'value', '8')])
        self.assertIsNone(editor.undo())
        self.assertEqual(other.read_bytes(), self.content.encode('utf-8-sig'))

    def test_fill_values_copy_and_exact_numeric_series(self):
        self.assertEqual(fill_values(['001'], 3, series=True), ['002', '003', '004'])
        self.assertEqual(fill_values(['1.20', '1.35'], 3, series=True), ['1.50', '1.65', '1.80'])
        self.assertEqual(fill_values(['5', '3'], 3, series=True), ['1', '-1', '-3'])
        self.assertEqual(fill_values(['+001'], 2, series=True), ['+002', '+003'])
        self.assertEqual(fill_values(['000', '-001'], 2, series=True), ['-002', '-003'])
        self.assertEqual(fill_values(['002'], 3, series=True, direction=-1), ['001', '000', '-001'])
        self.assertEqual(fill_values(['2.50'], 3, series=True, direction=-1), ['1.50', '0.50', '-0.50'])
        self.assertEqual(fill_values(['5', '3'], 2, series=True, direction=-1), ['1', '-1'])
        self.assertEqual(fill_values(['alpha', 'beta'], 3, series=True), ['alpha', 'beta', 'alpha'])
        self.assertEqual(fill_values(['..\\sample001.sqlite'], 2, series=True),
                         ['..\\sample001.sqlite', '..\\sample001.sqlite'])
        self.assertEqual(fill_values(['001', '002'], 3), ['001', '002', '001'])
        self.assertEqual(fill_values(['1.20'], 0, series=True), [])
        self.assertEqual(fill_values(['999999999999999999999999999999'], 1, series=True),
                         ['1000000000000000000000000000000'])


if __name__ == '__main__':
    unittest.main()
