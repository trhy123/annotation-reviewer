import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from concurrent.futures import Future
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtWidgets import QApplication

from core.reviewer_core import EditCommand
from media.video_pts_index import VideoPtsIndex
from media.video_timeline import begin_video_timeline, session_has_picture_refs
from ui.window import MainWindow


class RecoveryPictureIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)/'gap.mkv'
        self.path.write_bytes(b'test')
        self.window = MainWindow()
        self.window._recovery_enabled = False
        self.window.session.set_video_info(self.path, fps=25, total_frames=79, width=100, height=100)
        self.window.session.base_df = pd.DataFrame([
            dict(frame=frame, track_id=2, x=10, y=10, w=4, h=4, **{'class': 'bee'})
            for frame in (41, 60)])
        self.window.session.rebuild()
        self.future = Future()
        pts = tuple(i/25 + (.76 if i >= 30 else 0) for i in range(60))
        self.index = VideoPtsIndex(str(self.path), pts, 25., True, pts, (1,))
        self.future.set_result(self.index)
        self.book = begin_video_timeline(self.path, 25, self.future)

    def tearDown(self):
        self.window.tracking_controller.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.video_pts_poll_timer.stop()
        self.window.close()
        self.app.processEvents()
        self.folder.cleanup()

    def restore(self, payload):
        def loaded(_path, **_kwargs):
            self.window.video_pts_future = None
            self.window.video_pts_index = self.index
            self.window.video_pts_poll_timer.stop()
        with patch.object(self.window, 'load_video', side_effect=loaded), \
                patch.object(self.window, 'show_frame'), \
                patch('ui.recovery.QMessageBox.critical') as error:
            self.window.restore_recovery_payload(copy.deepcopy(payload))
            error.assert_not_called()

    def test_active_timeline_with_pending_command_restarts_poll_without_remapping_current_ordinal(self):
        w = self.window
        w.session.add_command(EditCommand('update_box', dict(track_id=2, ranges=[(60, 60)], box={'x': 55})))
        self.book.activate()
        w.current_frame = 41
        payload = w.recovery_payload('manual')
        self.assertEqual(payload['video_picture_identities'], {})
        self.assertTrue(session_has_picture_refs(payload['session']))
        self.restore(payload)
        self.assertTrue(self.book.active)
        self.assertEqual(w.current_frame, 41)
        self.assertIs(w.video_pts_future, self.future)
        self.assertTrue(w.video_pts_poll_timer.isActive())
        with patch.object(w, 'show_frame'):
            w.poll_video_pts_index()
        self.assertEqual(w.current_frame, 41)
        self.assertFalse(session_has_picture_refs(w.session))
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [55])
        self.assertEqual(w.session.frame_rows(60).x.tolist(), [10])
        w.session.undo()
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [10])
        w.session.redo()
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [55])

    def test_snapshot_identities_are_merged_and_reconciled(self):
        w = self.window
        self.book.remember(60, seconds=2.36)
        w.session.add_command(EditCommand('update_box', dict(track_id=2, ranges=[(60, 60)], box={'x': 55})))
        w.current_frame = 60
        payload = w.recovery_payload('manual')
        self.book.activate()
        self.book.identities[20] = {'ordinal': 20}
        self.restore(payload)
        self.assertFalse(self.book.active)
        self.assertEqual(self.book.identities[20], {'ordinal': 20})
        self.assertEqual(self.book.identities[60], {'seconds': 2.36})
        with patch.object(w, 'show_frame'):
            w.poll_video_pts_index()
        self.assertEqual(w.current_frame, 41)
        self.assertFalse(session_has_picture_refs(w.session))
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [55])

    def test_empty_reference_lists_do_not_restart_an_active_timeline(self):
        w = self.window
        w.session.add_command(EditCommand('set_scale', dict(scale_px_per_cm=20)))
        w.session.commands[-1].params['_picture_refs'] = []  # Legacy snapshot before empty refs were omitted.
        self.book.activate()
        w.current_frame = 41
        payload = w.recovery_payload('manual')
        self.restore(payload)
        self.assertTrue(self.book.active)
        self.assertEqual(w.current_frame, 41)
        self.assertIsNone(w.video_pts_future)
        self.assertFalse(w.video_pts_poll_timer.isActive())


if __name__ == '__main__':
    unittest.main()
