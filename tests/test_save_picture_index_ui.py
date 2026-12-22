import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from core.annotation_store import load_annotations
from media.video_pts_index import VideoPtsIndex
from media.video_timeline import begin_video_timeline, session_has_picture_refs
from tracking.tracking_models import TrackingBuffer
from ui.window import MainWindow


class SavePictureIndexUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'gap.mkv'
        self.path.write_bytes(b'test')
        settings = Path(self.temp.name) / 'settings.ini'
        with patch('ui.window.SETTINGS_INI_PATH', settings), patch('app.config.SETTINGS_INI_PATH', settings):
            self.window = MainWindow()
        self.window._recovery_enabled = False
        self.window.session.set_video_info(self.path, fps=25, total_frames=79, width=100, height=100)
        self.future = Future()
        self.book = begin_video_timeline(self.path, 25, self.future)
        self.book.remember(60, seconds=2.36)
        pts = tuple(i / 25 + (.76 if i >= 30 else 0) for i in range(60))
        self.index = VideoPtsIndex(str(self.path), pts, 25, True, pts, (1,))
        self.window.current_frame = 41
        self.window.frame_cache[41] = np.zeros((100, 100, 3), np.uint8)
        self.window.test_output = Mock()

    def tearDown(self):
        self.window.video_pts_poll_timer.stop()
        self.window.tracking_controller.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.temp.cleanup()

    def add_pending_point(self):
        buffer = TrackingBuffer(self.window.session, 1, 'bee', 'Manual')
        buffer.put(60, dict(x=20, y=20, w=5, h=5), 'manual_point')
        self.window.session.add_command(buffer.command())

    def test_predicted_edit_is_replayed_when_vfr_index_arrives(self):
        w = self.window
        w.video_pts_future = self.future
        w.current_frame = 60
        w.update_index_interface(force=True)
        self.assertTrue(w.require_video_index())
        self.assertTrue(w.edit_tab_widget.isEnabled())
        self.assertTrue(w.save_btn.isEnabled())
        self.assertFalse(w.export_btn.isEnabled())
        self.add_pending_point()
        self.assertTrue(session_has_picture_refs(w.session))
        self.future.set_result(self.index)
        with patch.object(w, 'show_frame'):
            w.poll_video_pts_index()
        self.assertEqual(w.session.working_df.frame.tolist(), [41])
        self.assertFalse(session_has_picture_refs(w.session))
        self.assertTrue(w.export_btn.isEnabled())

    def test_save_choice_waits_for_the_exact_edit_or_cancels(self):
        w = self.window
        w.video_pts_future = self.future
        self.add_pending_point()
        with patch.object(w, 'picture_save_choice', return_value='cancel'):
            w.save_current_annotations()
        self.assertFalse(getattr(w, '_pending_index_outputs', []))
        with patch.object(w, 'picture_save_choice', return_value='wait'):
            w.save_current_annotations()
        self.assertEqual(w._pending_index_outputs, ['save_current_annotations'])
        with patch.object(w, 'save_current_annotations') as save:
            self.future.set_result(self.index)
            w.poll_video_pts_index()
            self.app.processEvents()
            save.assert_called_once()
            self.assertEqual(w.session.working_df.frame.tolist(), [41])

    def test_predicted_copy_keeps_live_edits_pending(self):
        from PySide6.QtCore import QEventLoop, QTimer
        w = self.window
        w.video_pts_future = self.future
        w.current_frame = 60
        self.add_pending_point()
        out = Path(self.temp.name) / 'preview.sqlite'
        w.verify_before_save_check.setChecked(False)
        with patch.object(w, 'picture_save_choice', return_value='copy'), \
             patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(out), '')), \
             patch('ui.operations.file.QMessageBox.information'), \
             patch('ui.operations.file.QMessageBox.critical') as error:
            w.save_current_annotations()
            if w.annotation_save_thread is not None:
                loop = QEventLoop()
                w.annotation_save_thread.finished.connect(loop.quit)
                QTimer.singleShot(20000, loop, loop.quit)
                loop.exec()
            # The saved notification is queued after thread cleanup.
            self.app.processEvents()
            self.assertIsNone(w.annotation_save_thread)
            error.assert_not_called()
        self.assertTrue(out.exists())
        rows, meta = load_annotations(out)[:2]
        self.assertEqual(rows.frame.tolist(), [60])
        self.assertEqual(meta['geometry_timeline']['frame_mapping'], 'provisional')
        self.assertTrue(session_has_picture_refs(w.session))
        self.assertTrue(w.session.dirty)
        self.assertNotEqual(w.session.last_saved_path, out)

    def test_active_index_reconciles_stale_command_before_output(self):
        self.add_pending_point()
        self.future.set_result(self.index)
        self.book.activate()
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        self.assertTrue(w.defer_until_picture_index('test_output'))
        self.assertEqual(w._pending_index_outputs, ['test_output'])
        w.poll_video_pts_index()
        self.app.processEvents()
        self.assertFalse(session_has_picture_refs(w.session))
        self.assertEqual(w.session.working_df.frame.tolist(), [41])
        self.assertEqual(w.current_frame, 41)
        w.test_output.assert_called_once()
        self.assertFalse(w.defer_until_picture_index('test_output'))
        out = Path(self.temp.name) / 'result.sqlite'
        w.session.save_edited_as(out)
        self.assertEqual(load_annotations(out)[0].frame.tolist(), [41])

    def test_save_rechecks_after_pending_tracking_is_committed(self):
        from ui.operations.file import OperationsFileMixin
        fake = SimpleNamespace(defer_until_picture_index=Mock(side_effect=[False, True]),
                               finish_tracking=Mock(return_value=True))
        OperationsFileMixin._save_annotations(fake, save_as=False)
        fake.finish_tracking.assert_called_once()
        self.assertEqual(fake.defer_until_picture_index.call_count, 2)

    def test_inactive_target_templates_follow_picture_index_coordination(self):
        from tracking.tracking_engine import TrackingEngine
        from tracking.tracking_models import TrackingSettings
        w, ctrl = self.window, self.window.tracking_controller
        ctrl.panel.track_id.setText('1')
        ctrl.sync_idle_templates()
        ctrl.engine = TrackingEngine(np.zeros((100, 100, 3), dtype=np.uint8), 60,
            dict(x=20, y=20, w=9, h=9), TrackingSettings())
        ctrl.template_box = dict(ctrl.engine.box)
        ctrl.engine.templates[0]['_picture_ref'] = self.book.reference(60)
        ctrl.panel.track_id.setText('2')
        self.assertIsNone(ctrl.engine)
        self.add_pending_point()
        self.future.set_result(self.index)
        self.book.activate()
        self.assertTrue(w.defer_until_picture_index('test_output'))
        w.poll_video_pts_index()
        self.app.processEvents()
        ctrl.panel.track_id.setText('1')
        self.assertIsNotNone(ctrl.engine)
        self.assertEqual(ctrl.engine.templates[0]['frame'], 41)
        self.assertEqual(ctrl.engine.predictor.frame, 41)

    def test_save_retries_failed_index_without_losing_preview_identities(self):
        self.add_pending_point()
        self.future.set_exception(RuntimeError('temporary probe failure'))
        retry = Future()
        w = self.window
        w._camera_picture_refs = {60: {'seconds': 2.36}}
        w._pending_boutlist_updates = [('existing',)]
        with patch('ui.playback.resolve_ffprobe_executable', return_value='ffprobe'), \
             patch('ui.playback.request_video_pts_index', return_value=retry):
            self.assertTrue(w.defer_until_picture_index('test_output'))
        self.assertIs(self.book.future, retry)
        self.assertEqual(self.book.reference(60), {'seconds': 2.36})
        self.assertEqual(w._camera_picture_refs, {60: {'seconds': 2.36}})
        self.assertEqual(w._pending_boutlist_updates, [('existing',)])
        w._pending_boutlist_updates = []
        retry.set_result(self.index)
        w.poll_video_pts_index()
        self.app.processEvents()
        self.assertEqual(w.session.working_df.frame.tolist(), [41])
        w.test_output.assert_called_once()

    def test_unverifiable_idle_template_does_not_block_verified_annotation_output(self):
        from tracking.tracking_engine import TrackingEngine
        from tracking.tracking_models import TrackingSettings
        w, ctrl = self.window, self.window.tracking_controller
        ctrl.panel.track_id.setText('1')
        ctrl.sync_idle_templates()
        ctrl.engine = TrackingEngine(np.zeros((100, 100, 3), dtype=np.uint8), 60,
            dict(x=20, y=20, w=9, h=9), TrackingSettings())
        ctrl.engine.templates[0]['_picture_ref'] = {'unresolved': 999}
        ctrl.retain_templates()
        self.add_pending_point()
        self.future.set_result(self.index)
        self.book.activate()
        self.assertTrue(w.defer_until_picture_index('test_output'))
        w.poll_video_pts_index()
        self.app.processEvents()
        self.assertEqual(w.session.working_df.frame.tolist(), [41])
        w.test_output.assert_called_once()
        self.assertIsNone(ctrl.engine)
        self.assertFalse(ctrl.template_bank)

    def test_missing_ffprobe_resets_old_poll_and_explains_safe_backup(self):
        self.add_pending_point()
        w = self.window
        original_reference = self.book.reference(60)
        w.video_pts_future = self.future
        w.video_pts_poll_timer.start()
        with patch('ui.playback.resolve_ffprobe_executable', return_value=None):
            w.start_video_pts_index_build(self.path)
        self.assertIsNone(w.video_pts_future)
        self.assertFalse(w.video_pts_poll_timer.isActive())
        self.assertEqual(self.book.reference(60), original_reference)
        self.assertTrue(session_has_picture_refs(w.session))
        self.future.set_exception(RuntimeError('probe unavailable'))
        with patch('ui.playback.resolve_ffprobe_executable', return_value=None), \
             patch('ui.playback.QMessageBox.warning') as warning:
            self.assertTrue(w.defer_until_picture_index('test_output'))
        self.assertIn('FFprobe', warning.call_args.args[2])
        self.assertIn('Manual snapshot', warning.call_args.args[2])
        self.assertTrue(session_has_picture_refs(w.session))
        w.test_output.assert_not_called()

    def test_unresolved_identity_keeps_edits_and_does_not_run_output(self):
        self.add_pending_point()
        self.window.session.commands[0].params['_picture_refs'].append(
            (['track_id'], {'unresolved': 99}))
        self.future.set_result(self.index)
        self.book.activate()
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        w.poll_video_pts_index()
        self.assertTrue(session_has_picture_refs(w.session))
        self.assertEqual(w.session.working_df.frame.tolist(), [60])
        self.assertIn('Frame mapping pending', w._timeline_index_error)
        with patch('ui.playback.QMessageBox.warning') as warning:
            self.assertTrue(w.defer_until_picture_index('test_output'))
        warning.assert_called_once()
        w.test_output.assert_not_called()

    def test_orphan_pending_row_is_not_lost_by_output_preflight(self):
        import pandas as pd
        self.add_pending_point()
        w = self.window
        w.session.commands.clear()
        before = w.session.working_df.copy(deep=True)
        self.future.set_result(self.index)
        self.book.activate()
        self.assertTrue(w.defer_until_picture_index('test_output'))
        w.poll_video_pts_index()
        pd.testing.assert_frame_equal(w.session.working_df, before)
        self.assertTrue(session_has_picture_refs(w.session))
        self.assertIn('Frame mapping pending', w._timeline_index_error)
        w.test_output.assert_not_called()

    def load_other_document(self):
        import pandas as pd
        from core.annotation_store import ResultStore
        path = Path(self.temp.name) / 'other.sqlite'
        with ResultStore(path) as store:
            store.save(pd.DataFrame([dict(frame=1, track_id=2, detected=1, confidence=90, x=10, y=10,
                                           w=5, h=5, **{'class': 'bee'})]))
        self.window.session.load_annotation(path)
        self.window.session.set_video_info(self.path, fps=25, total_frames=79, width=100, height=100)

    def test_queued_output_does_not_save_another_annotation_document(self):
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        self.load_other_document()
        self.future.set_result(self.index)
        w.poll_video_pts_index()
        self.app.processEvents()
        w.test_output.assert_not_called()

    def test_output_callback_rechecks_document_after_index_publication(self):
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        self.future.set_result(self.index)
        w.poll_video_pts_index()
        self.load_other_document()
        self.app.processEvents()
        w.test_output.assert_not_called()

    def test_new_output_request_replaces_old_document_queue(self):
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        self.load_other_document()
        w.other_output = Mock()
        self.assertTrue(w.defer_until_picture_index('other_output'))
        self.assertEqual(w._pending_index_outputs, ['other_output'])
        self.future.set_result(self.index)
        w.poll_video_pts_index()
        self.app.processEvents()
        w.test_output.assert_not_called()
        w.other_output.assert_called_once()

    def test_queued_boutlist_update_does_not_target_another_document(self):
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        w.prompt_update_boutlist_fields({'analysis_start_frame': 60}, reason='test')
        self.load_other_document()
        self.future.set_result(self.index)
        with patch.object(w, 'prompt_update_boutlist_fields') as update:
            w.poll_video_pts_index()
            self.app.processEvents()
        update.assert_not_called()

    def test_boutlist_update_callback_rechecks_document_after_publication(self):
        w = self.window
        self.assertTrue(w.defer_until_picture_index('test_output'))
        w.prompt_update_boutlist_fields({'analysis_start_frame': 60}, reason='test')
        self.future.set_result(self.index)
        w.poll_video_pts_index()
        self.load_other_document()
        with patch.object(w, 'prompt_update_boutlist_fields') as update:
            self.app.processEvents()
        update.assert_not_called()


if __name__ == '__main__':
    unittest.main()
