import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtWidgets import QApplication

from core.session_recovery import SessionRecoveryStore
from core.reviewer_core import EditCommand
from media.video_pts_index import VideoPtsIndex
from media.video_timeline import begin_video_timeline
from tracking.tracking_models import TrackingBuffer
from rendering.trail_overlay_store import TrailOverlayStore
from ui.window import MainWindow


class ContinuousRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.patches = [patch('ui.window.SETTINGS_INI_PATH', self.root/'settings.ini'),
                        patch('app.config.SETTINGS_INI_PATH', self.root/'settings.ini'),
                        patch('ui.window.DEFAULT_RECOVERY_DIR', self.root/'recovery'),
                        patch('ui.recovery.DEFAULT_RECOVERY_DIR', self.root/'recovery')]
        for item in self.patches:
            item.start()
        self.window = MainWindow()
        # Recover legacy staged edits made before indexing; interactive gating
        # is covered by timeline UI tests, not this synthetic media fixture.
        guard = patch.object(self.window, 'require_video_index', return_value=True)
        guard.start(); self.patches.append(guard)
        self.window._recovery_enabled = False
        self.path = self.root/'gap.mkv'
        self.path.write_bytes(b'test')
        w = self.window
        w.session.set_video_info(self.path, fps=25, total_frames=79, width=100, height=100)
        w.session.base_df = pd.DataFrame([
            dict(frame=f, track_id=2, x=10, y=10, w=4, h=4, **{'class': 'bee'})
            for f in (20, 41, 60)])
        w.session.rebuild()
        w.active_track_id = 2
        w.selected_track_ids = {2}
        w.id_edit.setText('2')
        w.change_continuous_check.setChecked(True)
        self.future = Future()
        pts = tuple(i/25 + (.76 if i >= 30 else 0) for i in range(60))
        self.index = VideoPtsIndex(str(self.path), pts, 25., True, pts, (1,))
        self.future.set_result(self.index)
        self.book = begin_video_timeline(self.path, 25., self.future)
        self.book.remember(60, seconds=2.36)
        w.current_frame = 60
        w.frame_cache[60] = np.zeros((100, 100, 3), np.uint8)

    def tearDown(self):
        self.window.clear_file_visual_state()
        self.window.session.dirty = False
        self.window.video_pts_poll_timer.stop()
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.app.processEvents()
        for item in reversed(self.patches):
            item.stop()
        self.folder.cleanup()

    def stage(self, frame=60, x=55):
        w = self.window
        w.current_frame = frame
        for widget, value in ((w.x_edit, x), (w.y_edit, 30), (w.w_edit, 5), (w.h_edit, 5)):
            widget.setText(str(value))
        with patch.object(w, 'edit_confirmation_required', return_value=False), \
             patch.object(w, 'refresh_continuous_change_preview'):
            self.assertTrue(w.command_update_box(['x', 'y', 'w', 'h']))

    def stored_payload(self):
        payload = self.window.recovery_payload('test-continuous')
        store = SessionRecoveryStore(self.root/'components-recovery')
        try:
            store.begin_session()
            store._write_incremental_snapshot(payload)
            return store.load(store.snapshot_path)
        finally:
            store.complete_clean_shutdown()

    def prepare_linear_preview(self):
        w=self.window
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=2,x=float(f),y=20.,w=4.,h=4.,**{'class':'bee'}) for f in (1,9)]+
            [dict(frame=f,track_id=3,x=80.,y=30.,w=4.,h=4.,**{'class':'bee'}) for f in range(1,10)])
        w.session.rebuild()
        w.session.add_command(EditCommand('interpolate',dict(track_id=2,anchors=[
            dict(frame=1,x=1.,y=20.,w=4.,h=4.),dict(frame=9,x=9.,y=20.,w=4.,h=4.)])))
        w.current_frame=5;w.frame_cache[5]=np.zeros((100,100,3),np.uint8)
        w.set_box_fields_from_box(dict(x=5,y=20,w=4,h=4));w.set_change_edit_active(True)
        w.clear_linear_change_preview()
        w.persistent_before_trail_ids={2,3};w.trail_before_check.setChecked(True);w.before_trail_simple_check.setChecked(False)
        cache=w.vector_trail_points_cache()
        w.trail_overlay_store.install_snapshot(TrailOverlayStore.compile_sources(w.session.working_df,{},revision=w._annotation_revision))
        return cache

    def test_xywh_click_shows_box_without_fetching_annotation_rows(self):
        self.prepare_linear_preview()
        w = self.window
        w.change_mode_combo.setCurrentIndex(w.change_mode_combo.findData('xywh'))
        w.set_box_fields_from_box(dict(x=5,y=20,w=12,h=14))
        original = w.session.working_df.copy(deep=True)
        w._settings_dirty_timer.stop()
        from PySide6.QtCore import QEvent
        def repaint(*_args):
            self.assertEqual(w.canvas.pending_box, dict(x=45.,y=25.,w=12.,h=14.))
            self.assertIsNone(w._linear_change_preview)
        with patch.object(w, 'current_preview_base_box', side_effect=AssertionError('preview waited for rows')), \
                patch('ui.selection.QApplication.sendPostedEvents', side_effect=repaint) as paint:
            w.handle_canvas_click(45, 25, False, False)
        paint.assert_called_once_with(None, QEvent.Type.UpdateRequest)
        self.assertFalse(w._settings_dirty_timer.isActive())
        self.assertEqual(w.canvas.pending_box, dict(x=45.,y=25.,w=12.,h=14.))
        self.assertTrue(w._linear_change_preview_timer.isActive())
        pd.testing.assert_frame_equal(w.session.working_df, original)

    def test_processing_indicator_covers_staging_and_final_commit(self):
        w = self.window
        stage = w.session.stage_position_index
        def checked_stage(*args, **kwargs):
            self.assertFalse(w.processing_bar.isHidden())
            return stage(*args, **kwargs)
        with patch.object(w.session, 'stage_position_index', side_effect=checked_stage):
            self.stage()
        self.assertTrue(w.processing_bar.isHidden())
        def changed(*args, **kwargs):
            self.assertFalse(w.processing_bar.isHidden())
            self.assertIn('Processing edit', w.processing_label.text())
        with patch.object(w, 'after_model_changed', side_effect=changed):
            w.finalize_continuous_change()
        self.assertEqual(len(w.session.commands), 1)
        self.assertTrue(w.processing_bar.isHidden())
        self.stage(x=75)
        with patch.object(w.session, 'finalize_staged_position_commands', side_effect=RuntimeError('cancel test')):
            with self.assertRaisesRegex(RuntimeError, 'cancel test'):
                w.finalize_continuous_change()
        self.assertTrue(w.processing_bar.isHidden())
        self.assertEqual(w._processing_depth, 0)

    def test_live_linear_preview_coalesces_moves_and_restores_without_changing_annotations(self):
        cache=self.prepare_linear_preview();w=self.window
        original=w.session.working_df.copy(deep=True)
        other=w.trail_overlay_store.snapshot.automatic[3]
        with patch.object(w.session,'_linear_edit_segments',wraps=w.session._linear_edit_segments) as plan, \
                patch.object(w.session,'rebuild',side_effect=AssertionError('global rebuild')), \
                patch.object(w,'smoothed_trail_group_cache',side_effect=AssertionError('full trail smoothing')):
            w.queue_linear_change_preview(dict(x=15,y=20,w=4,h=4))
            w.queue_linear_change_preview(dict(x=25,y=20,w=4,h=4))
            w.flush_linear_change_preview()
            self.assertEqual([point[1] for point in cache['auto_points'][2]],[1.,7.,13.,19.,25.,21.,17.,13.,9.])
            w.queue_linear_change_preview(dict(x=45,y=20,w=4,h=4));w.flush_linear_change_preview()
            self.assertEqual(plan.call_count,1)
            self.assertEqual([point[1] for point in cache['auto_points'][2]],[1.,12.,23.,34.,45.,36.,27.,18.,9.])
            pd.testing.assert_frame_equal(w.session.working_df,original)
            self.assertIs(w.trail_overlay_store.snapshot.automatic[3],other)
            w.clear_linear_change_preview()
            self.assertEqual([point[1] for point in cache['auto_points'][2]],[float(f) for f in range(1,10)])

    def test_staged_linear_neighbors_and_local_undo_are_visible_before_final_apply(self):
        cache=self.prepare_linear_preview();w=self.window
        self.stage(frame=5,x=25)
        expected=[1.,7.,13.,19.,25.,21.,17.,13.,9.]
        self.assertEqual(w.session.track_rows(2).sort_values('frame').x.tolist(),expected)
        self.assertEqual([point[1] for point in cache['auto_points'][2]],expected)
        self.assertEqual(len(w.session.commands),1)
        with patch.object(w,'seek_frame'):
            w.undo_continuous_step();self.app.processEvents()
        self.assertEqual(w.session.track_rows(2).sort_values('frame').x.tolist(),[float(f) for f in range(1,10)])
        self.assertEqual([point[1] for point in cache['auto_points'][2]],[float(f) for f in range(1,10)])

    def test_navigation_cancels_pending_linear_preview_including_unflushed_input(self):
        cache=self.prepare_linear_preview();w=self.window
        for flush in (True,False):
            w.current_frame=5
            w.queue_linear_change_preview(dict(x=25,y=20,w=4,h=4))
            if flush:w.flush_linear_change_preview()
            with patch.object(w,'read_video_frame',return_value=np.zeros((100,100,3),np.uint8)):
                w.show_frame(6,update_panels=False)
            self.assertIsNone(w._linear_change_preview)
            self.assertFalse(w._linear_change_preview_timer.isActive())
            self.assertEqual([point[1] for point in cache['auto_points'][2]],[float(f) for f in range(1,10)])
            self.assertEqual(w.session.track_rows(2).sort_values('frame').x.tolist(),[float(f) for f in range(1,10)])

    def restore(self, payload):
        w = self.window
        def loaded(_path, **_kwargs):
            w.video_pts_future = None
            w.video_pts_poll_timer.stop()
        with patch.object(w, 'load_video', side_effect=loaded), patch.object(w, 'show_frame'), \
             patch('ui.recovery.QMessageBox.critical') as error:
            w.restore_recovery_payload(copy.deepcopy(payload))
            error.assert_not_called()

    def test_pending_updates_survive_component_recovery_index_and_local_undo(self):
        self.stage(x=55)
        self.stage(x=65)
        payload = self.stored_payload()
        self.window.set_widget_value_quietly(self.window.change_continuous_check, False)
        self.restore(payload)
        w = self.window
        self.assertTrue(w.change_continuous_check.isChecked())
        self.assertEqual(len(w._continuous_steps), 2)
        with patch.object(w, 'show_frame'):
            w.poll_video_pts_index()
        self.assertTrue(self.book.active)
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [65])
        self.assertEqual(w.session.frame_rows(60).x.tolist(), [10])
        with patch.object(w, 'seek_frame'):
            self.assertTrue(w.undo_continuous_step())
            self.assertEqual(w.session.frame_rows(41).x.tolist(), [55])
            self.assertTrue(w.undo_continuous_step(redo=True))
            self.assertEqual(w.session.frame_rows(41).x.tolist(), [65])
            self.app.processEvents()
        with patch.object(w, 'after_model_changed'):
            w.apply_change_btn.click()
            self.assertTrue(w.apply_change_btn.isChecked())
            w.change_continuous_check.click()
        self.assertFalse(w.change_continuous_check.isChecked())
        self.assertFalse(w.apply_change_btn.isChecked())
        self.assertEqual(len(w.session.commands), 1)
        w.session.undo()
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [10])
        w.session.redo()
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [65])

    def test_pending_add_and_redo_survive_component_recovery(self):
        w = self.window
        w.session.base_df = w.session.base_df.loc[w.session.base_df.frame.eq(20)].copy()
        w.session.rebuild()
        self.stage()
        with patch.object(w, 'seek_frame'):
            w.undo_continuous_step()
            self.app.processEvents()
        payload = self.stored_payload()
        self.restore(payload)
        self.assertEqual(len(w._continuous_redo_steps), 1)
        with patch.object(w, 'show_frame'):
            w.poll_video_pts_index()
        self.assertEqual(w.session.track_frames(2), [20])
        with patch.object(w, 'seek_frame'):
            w.undo_continuous_step(redo=True)
            self.app.processEvents()
        self.assertEqual(w.session.track_frames(2), [20, 41])
        self.assertEqual(w.session.frame_rows(41).x.tolist(), [55])

    def test_snapshot_journal_is_detached_from_later_live_changes(self):
        self.stage()
        payload = self.window.recovery_payload('test-continuous')
        state = payload['continuous_edit_state']
        self.window._continuous_steps[0]['before']['rows'].loc[:, 'x'] = 999
        self.window._continuous_change_commands[0].params['box']['x'] = 999
        self.assertEqual(state['_continuous_steps'][0]['before']['rows'].x.tolist(), [10])
        self.assertEqual(state['_continuous_change_commands'][0].params['box']['x'], 55)

    def test_pending_position_updates_both_trail_caches_and_undo_without_full_smoothing(self):
        w=self.window
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=2,x=10+f*.1,y=20+np.sin(f),w=4,h=4,**{'class':'bee'})
                                        for f in range(1,80)])
        w.session.rebuild()
        w.trail_before_check.setChecked(True);w.before_trail_simple_check.setChecked(False)
        points=w.vector_trail_points_cache()
        snapshot=TrailOverlayStore.compile_sources(w.session.working_df,{},revision=w._annotation_revision)
        w.trail_overlay_store.install_snapshot(snapshot)
        before=points['auto_segment_tables'][2]['x1'].copy()
        with patch.object(w,'smoothed_trail_group_cache',side_effect=AssertionError('full trail smoothing')):
            self.stage(frame=60,x=55)
        expected=TrailOverlayStore.compile_sources(w.session.working_df,{},revision=w._annotation_revision).automatic[2]
        actual=w.trail_overlay_store.snapshot.automatic[2]
        np.testing.assert_allclose(actual.smooth_segments,expected.smooth_segments,atol=1e-5)
        table=w.vector_trail_points_cache()['auto_segment_tables'][2]
        self.assertIs(w.vector_trail_points_cache(),points)
        np.testing.assert_allclose(table['x1'],expected.smooth_segments[:,0],atol=1e-5)
        with patch.object(w,'seek_frame'),patch.object(w,'smoothed_trail_group_cache',side_effect=AssertionError('full trail smoothing')):
            w.undo_continuous_step();self.app.processEvents()
            np.testing.assert_array_equal(table['x1'],before)
            w.undo_continuous_step(redo=True);self.app.processEvents()
        np.testing.assert_allclose(table['x1'],expected.smooth_segments[:,0],atol=1e-5)

    def test_staged_manual_centers_patch_retained_and_raster_trails_locally(self):
        w=self.window
        track=pd.DataFrame([dict(manual_frame_in_video=f,manual_track_name='manual',x_px=20+f,y_px=15+np.sin(f))
                            for f in range(1,20)])
        w.manual_bundle=SimpleNamespace(tracks=[track],alignment=SimpleNamespace(corrected_median_px=np.nan,matched_points=0))
        w.persistent_before_trail_manual_names={'manual'};w.trail_before_check.setChecked(True)
        w.refresh_manual_points_for_frames(range(1,20))
        cache=w.vector_trail_points_cache()
        w.trail_overlay_store.install_snapshot(TrailOverlayStore.compile_sources(w.session.working_df,w.manual_points_by_frame,revision=w._annotation_revision))
        before=dict(rows=pd.DataFrame(),manual=[(0,track.loc[[4],['x_px','y_px']].copy())])
        track.loc[4,'x_px']=65
        after=dict(rows=pd.DataFrame(),manual=[(0,track.loc[[4],['x_px','y_px']].copy())])
        w._continuous_change_manual_names={'manual'}
        w.refresh_manual_points_for_frames({5})
        with patch.object(w,'smoothed_trail_group_cache',side_effect=AssertionError('full trail smoothing')):
            w.update_continuous_trails(before,after,manual_frames={5})
        expected=TrailOverlayStore.compile_sources(w.session.working_df,w.manual_points_by_frame,revision=w._annotation_revision).manual['manual']
        np.testing.assert_allclose(w.trail_overlay_store.snapshot.manual['manual'].smooth_segments,expected.smooth_segments,atol=1e-5)
        np.testing.assert_allclose(cache['manual_segment_tables']['manual']['x1'],expected.smooth_segments[:,0],atol=1e-5)

    def test_pending_add_and_undo_rebuild_only_the_affected_identity_cache(self):
        w=self.window
        w.session.base_df=w.session.base_df.loc[w.session.base_df.frame.ne(60)]
        other=pd.DataFrame([dict(frame=f,track_id=3,x=f,y=10,w=4,h=4,**{'class':'bee'}) for f in range(1,10)])
        w.session.base_df=pd.concat((w.session.base_df,other),ignore_index=True);w.session.rebuild()
        w.persistent_before_trail_ids={3};w.trail_before_check.setChecked(True)
        points=w.vector_trail_points_cache()
        untouched=points['auto_smoothed_groups'][3]
        w.trail_overlay_store.install_snapshot(TrailOverlayStore.compile_sources(w.session.working_df,{},revision=w._annotation_revision))
        other_entity=w.trail_overlay_store.snapshot.automatic[3]
        self.stage(frame=60,x=55)
        self.assertIn(60,[p[0] for p in points['auto_points'][2]])
        self.assertIs(w.trail_overlay_store.snapshot.automatic[3],other_entity)
        with patch.object(w,'seek_frame'):
            w.undo_continuous_step();self.app.processEvents()
        self.assertNotIn(60,[p[0] for p in points['auto_points'][2]])
        self.assertIs(w.vector_trail_points_cache(),points)
        self.assertIs(points['auto_smoothed_groups'][3],untouched)

    def test_add_after_pending_tracking_does_not_inherit_another_picture(self):
        w = self.window
        w.session.base_df = pd.DataFrame()
        w.session.rebuild()
        buffer = TrackingBuffer(w.session, 2, 'bee', 'Manual')
        buffer.put(60, dict(x=10, y=10, w=4, h=4), 'manual_point')
        w.session.add_command(buffer.command())
        self.book.remember(20, ordinal=20)
        self.stage(frame=20, x=55)
        payload = self.stored_payload()
        self.restore(payload)
        with patch.object(w, 'show_frame'):
            w.poll_video_pts_index()
        self.assertTrue(self.book.active, getattr(w, '_timeline_index_error', ''))
        self.assertEqual(w.session.track_frames(2), [20, 41])
        self.assertEqual(w.session.frame_rows(20).x.tolist(), [55])

    def test_legacy_snapshot_without_journal_does_not_create_steps(self):
        payload = self.window.recovery_payload('legacy')
        payload.pop('continuous_edit_state', None)
        self.restore(payload)
        self.assertEqual(self.window._continuous_steps, [])
        self.assertEqual(self.window._continuous_redo_steps, [])


if __name__ == '__main__':
    unittest.main()
