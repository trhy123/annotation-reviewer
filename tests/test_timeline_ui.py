import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

from ui.window import MainWindow
from media.mpv import PlaybackState
from media.video_pts_index import VideoPtsIndex
from media.video_timeline import begin_video_timeline
from tracking.tracking_models import TrackingBuffer


class TimelineGuiTests(unittest.TestCase):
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
        self.future = Future()
        self.book = begin_video_timeline(self.path, 25, self.future)
        self.book.remember(60, seconds=2.36)
        self.window.current_frame = 60
        self.window.frame_cache[60] = np.zeros((100, 100, 3), np.uint8)
        pts = tuple(i/25+(.76 if i >= 30 else 0) for i in range(60))
        self.index = VideoPtsIndex(str(self.path), pts, 25, True, pts, (1,))

    def tearDown(self):
        self.window.tracking_controller.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.app.processEvents()
        self.folder.cleanup()

    def test_publication_keeps_pending_manual_points_and_local_undo(self):
        w = self.window
        b = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        b.put(60, dict(x=10,y=10,w=5,h=5), 'manual_point')
        b.put(60, dict(x=20,y=10,w=5,h=5), 'manual_point')
        w.tracking_controller.previous_selection = (set(), None)
        w.tracking_controller.buffer = b
        w.tracking_controller.session = w.session
        w.tracking_controller.manual_recovery_frame = 60
        self.future.set_result(self.index)
        w.reconcile_picture_timeline(self.book, self.index)
        self.assertTrue(self.book.active)
        self.assertEqual(w.current_frame, 41)
        self.assertIn(41, w.frame_cache)
        self.assertEqual(w.tracking_controller.buffer.undo(), 41)
        self.assertEqual(w.tracking_controller.buffer.rows[41]['x'], 10)
        self.assertIsNone(w.tracking_controller.manual_recovery_frame)

    def test_endpoint_drafts_follow_the_verified_picture_index(self):
        w = self.window
        for fields in (w.anchor_field_edits['a'], w.swap_field_edits['begin']):
            fields['frame'].setText('60')
        w.anchor_a = {'frame':60, 'track_id':1}
        w.swap_a = {'frame':60, 'id_a':1, 'id_b':2}
        w.reconcile_picture_timeline(self.book, self.index)
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(), '41')
        self.assertEqual(w.swap_field_edits['begin']['frame'].text(), '41')
        self.assertEqual(w.anchor_a['frame'], 41)
        self.assertEqual(w.swap_a['frame'], 41)

    def test_unresolved_staged_state_does_not_partially_publish_history(self):
        from media.video_timeline import UnresolvedPicture
        w = self.window
        b = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        b.put(60, dict(x=10,y=10,w=5,h=5), 'manual_point')
        w.session.add_command(b.command())
        w.tracking_controller.blocked_frame = 59
        self.book.identities[59] = {'unresolved': 59}
        with self.assertRaises(UnresolvedPicture):
            w.reconcile_picture_timeline(self.book, self.index)
        self.assertEqual(w.session.working_df.frame.tolist(), [60])
        self.assertFalse(self.book.active)
        self.assertEqual(w.current_frame, 60)

    def test_detached_manual_history_uses_its_own_working_rows(self):
        w = self.window
        first = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        first.put(60, dict(x=10, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(first.command())
        w.manual_undo_stack.append(w.manual_state_snapshot(include_session_replay_state=True))
        self.book.remember(20, ordinal=20)
        second = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        second.put(20, dict(x=20, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(second.command())
        w.reconcile_picture_timeline(self.book, self.index)
        self.assertEqual(w.session.track_frames(1), [20, 41])
        w.restore_manual_state(w.manual_undo_stack[-1])
        self.assertEqual(w.session.track_frames(1), [41])

    def test_camera_only_history_never_gains_annotation_snapshot(self):
        w = self.window
        snapshot = w.camera_state_snapshot(include_session_df=False)
        self.assertNotIn('session_working_df', snapshot)
        w.camera_undo_stack.append(snapshot)
        point = TrackingBuffer(w.session, 1, 'bee', 'Manual')
        point.put(60, dict(x=10, y=10, w=5, h=5), 'manual_point')
        w.session.add_command(point.command())
        w.reconcile_picture_timeline(self.book, self.index)
        mapped = w.camera_undo_stack[-1]
        self.assertNotIn('session_working_df', mapped)
        w.restore_camera_state(mapped)
        self.assertEqual(w.session.track_frames(1), [41])

    def test_pending_playback_uses_identifiable_decoded_pictures(self):
        with patch.object(self.window, 'playback_frame_policy', return_value='realtime'):
            self.assertTrue(self.window.playback_preserves_every_frame())
            self.book.activate()
            self.assertFalse(self.window.playback_preserves_every_frame())

    def test_play_while_seek_pending_preserves_requested_target(self):
        w = self.window
        w.current_frame = 1
        w.set_playback_state(PlaybackState.SEEKING)
        w.exact_paused_pending_frame = 60
        w.exact_paused_return_state = PlaybackState.PAUSED
        with patch.object(w, 'finish_tracking', return_value=True), patch.object(w, 'start_decode_worker') as start:
            w.toggle_play()
        self.assertEqual(w.exact_paused_pending_frame, 60)
        self.assertEqual(w.exact_paused_return_state, PlaybackState.PLAYING)
        start.assert_not_called()

    def test_save_and_export_are_queued_without_stopping_editing(self):
        self.assertTrue(self.window.defer_until_picture_index('save_edited_csv'))
        self.assertTrue(self.window.defer_until_picture_index('save_edited_csv'))
        self.assertTrue(self.window.defer_until_picture_index('export_video'))
        self.assertEqual(self.window._pending_index_outputs, ['save_edited_csv', 'export_video'])
        self.book.activate()
        self.assertFalse(self.window.defer_until_picture_index('save_edited_csv'))


if __name__ == '__main__':
    unittest.main()
