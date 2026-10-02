import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QItemSelectionModel, QProcess
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_detection_ui import DetectionHarness
from ui.detection_dialogs import BatchDetectionDialog
from ui.tables import table_row_for_source_index


class BatchQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.main = DetectionHarness(self.root)
        self.batch = BatchDetectionDialog(self.main)
        self.batch.auto_parallel_check.setChecked(False)
        self.batch.parallel_spin.setValue(2)
        self.batch.jobs = [dict(video=str(self.root / f'v{i}.mp4'), status='pending', frame=0, total=10) for i in range(5)]
        self.launched = []
        def launch(video, output, batch_dialog):
            index = batch_dialog.current_index
            proc = QProcess(self.batch)
            control = self.root / f'{index}-{len(self.launched)}.ctl'
            control.write_text('run')
            proc.setProperty('control_file', str(control))
            self.launched.append((index, proc, copy.deepcopy(batch_dialog.run_config)))
            return proc
        self.main.start_detection_process = Mock(side_effect=launch)
        self.batch.refresh_table()

    def tearDown(self):
        self.batch.stop_requested = True
        self.batch.active_processes.clear()
        self.batch.summary_timer.stop()
        self.batch.close()
        self.main.close()
        self.batch.deleteLater()
        self.main.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def select(self, *indices):
        self.batch.table.clearSelection()
        for index in indices:
            row = table_row_for_source_index(self.batch.table, index)
            self.batch.table.selectionModel().select(self.batch.table.model().index(row, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

    def test_priority_delay_and_parallel_limit(self):
        self.assertFalse(self.batch.clear_btn.isEnabled())
        self.select(0, 1)
        self.batch.delay_selected()
        self.assertEqual(self.batch.queue_order, [2, 3, 4, 0, 1])
        self.select(3, 4, 1)
        self.batch.start_batch()
        self.assertEqual([i for i, _, _ in self.launched], [3, 4])
        self.assertEqual(self.batch.queue_order[0], 1)
        self.assertEqual(self.batch.order_text(3), '0')
        self.assertEqual(self.batch.order_text(1), '1')
        self.batch.process_finished(self.launched[0][1], True)
        self.assertEqual([i for i, _, _ in self.launched], [3, 4, 1])
        self.assertEqual(self.batch.order_text(3), '')

    def test_remove_running_waits_for_exit_and_never_shifts_other_indices(self):
        self.batch.start_batch()
        self.select(0, 3)
        self.batch.clear_jobs()
        self.assertEqual(self.batch.jobs[0]['status'], 'removing')
        self.assertTrue(self.batch.jobs[3]['removed'])
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'stop')
        self.assertEqual(self.batch.active_processes[self.launched[1][1]], 1)
        self.batch.process_finished(self.launched[0][1], False)
        self.assertTrue(self.batch.jobs[0]['removed'])
        self.assertIsNone(table_row_for_source_index(self.batch.table, 0))
        self.assertEqual(self.launched[-1][0], 2)

    def test_selected_and_global_pause_resume_stop(self):
        self.batch.start_batch()
        self.select(0, 2)
        self.batch.pause_current()
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'pause')
        self.assertEqual(Path(self.launched[1][1].property('control_file')).read_text(), 'run')
        self.assertEqual(self.batch.jobs[2]['status'], 'paused')
        self.batch.start_batch()
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'run')
        self.batch.handle_worker_event({'event': 'paused'}, self.launched[0][1])
        self.assertEqual(self.batch.jobs[0]['status'], 'running')
        self.assertEqual(self.batch.queue_order[0], 2)
        self.select()
        self.batch.pause_current()
        self.assertTrue(self.batch.stop_requested)
        self.assertTrue(all(j['status'] in {'pausing', 'paused'} for j in self.batch.jobs))
        self.batch.start_batch()
        self.assertFalse(self.batch.stop_requested)
        self.select(1)
        self.batch.stop_current()
        self.assertEqual(Path(self.launched[1][1].property('control_file')).read_text(), 'stop')
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'run')
        self.select()
        self.batch.stop_current()
        self.assertTrue(self.batch.stop_requested)
        self.assertEqual(self.batch.queue_order, [])

    def test_later_launch_uses_new_postprocess_config(self):
        self.batch.start_batch()
        old = self.launched[0][2]['parameters']['MAX_INTERP_SECONDS']
        revised = self.main.detection_ui.effective_config()
        revised['parameters']['MAX_INTERP_SECONDS'] = old + .1
        self.main.detection_ui.set_config(revised)
        self.batch.process_finished(self.launched[0][1], True)
        self.assertEqual(self.launched[-1][2]['parameters']['MAX_INTERP_SECONDS'], old + .1)
        self.assertEqual(self.launched[1][2]['parameters']['MAX_INTERP_SECONDS'], old)

    def test_delete_key_removes_selected_queued_task(self):
        self.batch.show()
        self.select(2)
        self.batch.table.setFocus()
        self.app.processEvents()
        QTest.keyClick(self.batch.table, Qt.Key.Key_Delete)
        self.assertTrue(self.batch.jobs[2].get('removed'))
        self.assertEqual(self.batch.table.rowCount(), 4)
        self.assertFalse(self.batch.isModal())
