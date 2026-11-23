from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from core.annotation_store import ResultStore, load_annotations
from core.reviewer_core import V5AnnotationSession
from workers.annotation_save import AnnotationSaveWorker
from test_annotation_store import rows
import test_settings_roundtrip as fixtures


class SegmentSaveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.source = self.root/'full.sqlite'
        with ResultStore(self.source, finalize=True) as store:
            store.save(rows())

    def wait_save(self, window):
        deadline = time.monotonic()+10
        while window.annotation_save_thread is not None and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(10)
        self.app.processEvents()
        self.assertIsNone(window.annotation_save_thread)

    def test_actual_save_and_save_as_both_trim_inclusively_and_keep_live_rows(self):
        for save_as in (False, True):
            with self.subTest(save_as=save_as), fixtures.SettingsRoundtripTests.window(self, self.root/'settings.ini') as window:
                with ResultStore(self.source, finalize=True) as store:
                    store.save(rows())
                window.session.load_annotation(self.source)
                window.session.working_analysis_start_frame = 2
                window.session.working_analysis_end_frame = 2
                before = window.session.working_df.copy(deep=True)
                window.save_target_only = True
                output = self.root/'segment.sqlite' if save_as else self.source
                with patch.object(window, 'defer_until_picture_index', return_value=False), \
                     patch.object(window, 'show_review_verification_dialog', return_value=True), \
                     patch.object(window, 'finish_tracking', return_value=True), \
                     patch.object(window, 'prompt_update_boutlist_fields'), \
                     patch.object(window, 'schedule_recovery_snapshot'), \
                     patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(output), '')) as choose, \
                     patch('ui.operations.file.QMessageBox.information'), \
                     patch('ui.operations.file.QMessageBox.critical') as failed:
                    (window.save_btn if save_as else window.save_current_btn).click()
                    self.wait_save(window)
                    failed.assert_not_called()
                    self.assertEqual(choose.call_count, int(save_as))
                    exported, metadata = load_annotations(output)
                    self.assertEqual(exported.frame.tolist(), [2])
                    self.assertEqual(metadata['export_frame_range'], [2, 2])
                    pd.testing.assert_frame_equal(window.session.working_df, before)
                    if save_as:
                        self.assertEqual(load_annotations(self.source)[0].frame.tolist(), [1, 2, 3])
                        self.assertEqual(window.session.last_saved_path, self.source)
                    else:
                        self.assertFalse(window.session.dirty)
                        self.assertEqual(window.session.metadata['export_frame_range'], [2, 2])
                        # Clearing the option must not use a sparse save against
                        # a clipped database whose omitted rows remain in memory.
                        window.save_target_only = False
                        snapshot, _ = window.session.prepare_save(self.source)
                        self.assertEqual(snapshot.save_mode, 'full')
                        window.save_current_btn.click()
                        self.wait_save(window)
                        failed.assert_not_called()
                        self.assertEqual(load_annotations(self.source)[0].frame.tolist(), [1, 2, 3])
                        self.assertIsNone(window.session.metadata['export_frame_range'])
                    QTest.qWait(200)

    def test_empty_current_segment_keeps_original_database(self):
        session = V5AnnotationSession()
        session.load_annotation(self.source)
        snapshot, _ = session.prepare_save(self.source, force_full=True)
        worker = AnnotationSaveWorker(snapshot, self.source, [], '{}', '[]', '', {},
                                      frame_range=(10, 12))
        failures = []
        worker.failed.connect(failures.append)
        worker.run()
        self.assertTrue(failures)
        self.assertEqual(load_annotations(self.source)[0].frame.tolist(), [1, 2, 3])

    def test_save_as_can_replace_the_current_project_with_a_segment(self):
        with fixtures.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            window.session.load_annotation(self.source)
            window.session.working_analysis_start_frame=2
            window.session.working_analysis_end_frame=2
            window.save_target_only=True
            with patch.object(window,'defer_until_picture_index',return_value=False), \
                 patch.object(window,'show_review_verification_dialog',return_value=True), \
                 patch.object(window,'prompt_update_boutlist_fields'), \
                 patch.object(window,'schedule_recovery_snapshot'), \
                 patch('ui.operations.file.QFileDialog.getSaveFileName',return_value=(str(self.source),'')), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.warning') as warning, \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.save_btn.click()
                self.wait_save(window)
                QTest.qWait(200)
                failed.assert_not_called();warning.assert_not_called()
                self.assertEqual(load_annotations(self.source)[0].frame.tolist(),[2])
                self.assertEqual(window.session.working_df.frame.tolist(),[1,2,3])

    def test_sparse_snapshot_cannot_accidentally_replace_a_segment(self):
        session = V5AnnotationSession()
        session.load_annotation(self.source)
        snapshot, _ = session.prepare_save(self.source)
        self.assertEqual(snapshot.save_mode, 'delta')
        worker = AnnotationSaveWorker(snapshot, self.source, [], '{}', '[]', '', {},
                                      frame_range=(2, 2))
        failures = []
        worker.failed.connect(failures.append)
        worker.run()
        self.assertIn('full snapshot', failures[0])
        self.assertEqual(load_annotations(self.source)[0].frame.tolist(), [1, 2, 3])


if __name__ == '__main__':
    unittest.main()
