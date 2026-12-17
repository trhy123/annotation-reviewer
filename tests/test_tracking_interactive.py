import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import copy
import tempfile
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import cv2
import pandas as pd
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from ui.window import MainWindow
from tracking.tracking_models import TrackingBuffer, TrackingSettings
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_matcher import Match, correlation
from tracking.trajectory_edit import CurvePreview, nearest_frame, smooth_segments
from test_tracking_pose import pattern, scene


class TemplateBankTests(unittest.TestCase):
    def engine(self, **settings):
        return TrackingEngine(scene(pattern()), 1, dict(x=90., y=70., w=32., h=24.), TrackingSettings(**settings))

    def test_multiple_templates_replace_only_same_frame_and_choose_new_appearance(self):
        engine = self.engine(threshold=.7)
        changed = np.random.default_rng(52).integers(0, 255, pattern().shape, dtype=np.uint8)
        engine.add_template(scene(changed), 20, engine.box)
        engine.add_template(scene(changed), 20, engine.box)
        self.assertEqual([t['frame'] for t in engine.templates], [1, 20])
        old = engine.templates[0]['template'].copy()
        box, match, stop = engine.step(scene(changed, center=(94, 71)), 21)
        self.assertIsNotNone(box)
        self.assertEqual(match.template_frame, 20)
        self.assertAlmostEqual(box['x'], 94, delta=1)
        np.testing.assert_array_equal(engine.templates[0]['template'], old)
        self.assertFalse(stop)

    def test_parallel_and_serial_bank_results_agree(self):
        engine = self.engine()
        engine.add_template(scene(pattern()), 2, engine.box)
        other = copy.deepcopy(engine)
        expected = engine.step(scene(pattern(), center=(93, 73)), 3)
        with ThreadPoolExecutor(max_workers=2) as executor:
            actual = other.step(scene(pattern(), center=(93, 73)), 3, executor=executor)
        self.assertEqual(expected[0], actual[0])
        self.assertEqual(expected[2], actual[2])
        self.assertEqual(expected[1].template_frame, actual[1].template_frame)
        self.assertAlmostEqual(expected[1].best_score, actual[1].best_score, places=6)
        self.assertAlmostEqual(expected[1].margin, actual[1].margin, places=6)

    def test_same_location_templates_do_not_count_as_competing_targets(self):
        engine = self.engine()
        engine.add_template(scene(pattern()), 2, engine.box)
        box, match, _ = engine.step(scene(pattern()), 3)
        self.assertIsNotNone(box)
        self.assertGreater(match.margin, .06)

    def test_distinct_high_scoring_locations_reject_ambiguity(self):
        engine = self.engine()
        engine.add_template(scene(pattern()), 2, engine.box)
        with patch('tracking.tracking_engine.match_templates', return_value=[Match(60, 70, .95, .3, .65), Match(110, 70, .94, .3, .64)]):
            box, match, stop = engine.step(scene(pattern()), 3)
        self.assertIsNone(box)
        self.assertAlmostEqual(match.margin, .01)
        self.assertTrue(stop)

    def test_offset_follows_pose_and_quick_correction_inverts_it(self):
        engine = self.engine(mark_offset=(10., 4.))
        engine.last_rotation, engine.last_scale = 90., 1.5
        result = engine.marked_box(180, 140)
        np.testing.assert_allclose((result['x'], result['y']), (96, 55))
        engine.correct_position(100, 60, 8)
        np.testing.assert_allclose((engine.box['x'], engine.box['y']), (94, 75))
        self.assertEqual(engine.predictor.frame, 8)
        self.assertEqual(len(engine.templates), 1)

    def test_offsets_are_owned_by_each_template(self):
        engine = self.engine(mark_offset=(10., 4.))
        engine.settings = replace(engine.settings, mark_offset=(-2., 3.))
        engine.add_template(scene(pattern()), 10, engine.box)
        self.assertEqual([s['offset'] for s in engine.templates], [(10., 4.), (-2., 3.)])

    def test_flat_search_windows_never_supply_spurious_correlation(self):
        template = np.random.default_rng(5).uniform(0, 255, (24, 32)).astype(np.float32)
        image = np.full((90, 90), 35., dtype=np.float32)
        for _ in range(8):
            self.assertEqual(np.count_nonzero(correlation(image, template)), 0)


class TrajectoryGeometryTests(unittest.TestCase):
    def rows(self):
        return {f: dict(x=float(f), y=20., w=9., h=11.) for f in (1, 2, 4, 8, 9)}

    def test_preview_time_parameter_and_handles_preserve_frame_gaps(self):
        rows = self.rows()
        preview = CurvePreview(rows, 1, 9)
        preview.move(1, 'outgoing', (1, 80))
        positions = preview.positions()
        self.assertEqual(set(positions), set(rows))
        self.assertEqual(positions[1], (1., 20.))
        self.assertEqual(positions[9], (9., 20.))
        self.assertEqual(positions[4][1], 20.)  # A missing-frame gap separates this segment.
        self.assertFalse(preview.changed_positions())  # There is no interior frame in the two-point piece.
        preview.move(2, 'point', (2, 30))
        self.assertEqual(set(preview.changed_positions()), {2})
        self.assertEqual(rows[4]['y'], 20.)
        handle = preview.anchors[1]['outgoing'].copy()
        preview.add_anchor(4)
        np.testing.assert_array_equal(preview.anchors[1]['outgoing'], handle)
        with self.assertRaises(ValueError):
            preview.remove_anchor(1)

    def test_source_to_screen_hit_and_no_gap_bridge(self):
        points = [(1, 0, 0), (2, 10, 0), (9, 60, 0), (10, 70, 0)]
        transform = np.array([[0., -2., 100.], [2., 0., 20.]])
        self.assertEqual(nearest_frame(points, (100, 39), transform, 1, radius=3), 2)
        self.assertIsNone(nearest_frame(points, (100, 90), transform, 1, radius=3))

    def test_crossing_ties_choose_closest_time(self):
        points = [(1, 0, 0), (2, 10, 10), (9, 0, 10), (10, 10, 0)]
        transform = np.eye(3)[:2]
        self.assertEqual(nearest_frame(points, (5, 5), transform, 9), 9)


class TrackingInteractiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)
        settings = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'settings.ini'
        self.enterContext(patch('app.config.SETTINGS_INI_PATH', settings))
        self.enterContext(patch('ui.window.SETTINGS_INI_PATH', settings))
        self.window = MainWindow()
        self.window._recovery_enabled = False
        self.window.session.set_video_info('synthetic.avi', fps=25, total_frames=100, width=180, height=140)
        self.ctrl = self.window.tracking_controller
        self.panel = self.ctrl.panel
        self.window.command_mode_tabs.setCurrentWidget(self.panel)
        self.panel.auto_next.setChecked(False)
        self.window.canvas.resize(720, 560)
        self.window.canvas.set_frame_bgr(np.zeros((140, 180, 3), np.uint8))
        self.ctrl.begin('Auto')
        self.ctrl.engine = TrackingEngine(scene(pattern()), 1, dict(x=90., y=70., w=32., h=24.), TrackingSettings())
        self.ctrl.template_box = dict(self.ctrl.engine.box)
        self.ctrl.template_ready = True
        self.window.current_frame = 1
        self.window.update_tracking_controls()

    def tearDown(self):
        self.window.idle_layer_cache_check.blockSignals(True)
        self.window.idle_layer_cache_check.setChecked(False)
        self.ctrl.cancel()
        self.window.remember_project_display_styles()
        self.window.session.dirty = False
        self.window.close()
        self.window.deleteLater()
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def test_tracking_shader_failure_does_not_disable_playback(self):
        from unittest.mock import MagicMock
        canvas = self.window.canvas
        canvas.gl_overlay_enabled = True
        canvas.gl_overlay_epoch = canvas.presentation_epoch
        canvas.gl_overlay_expected_frame = None
        canvas.gl_overlay_packet = packet = self.window.tracking_input.track_packet()
        painter = MagicMock()
        with patch.object(canvas.gl_tracking_renderer, 'render', side_effect=RuntimeError("GLSL")) as tracking, \
             patch.object(canvas.gl_overlay_renderer, 'render', return_value=None) as playback, \
             patch.object(canvas, 'defaultFramebufferObject', return_value=0):
            self.assertFalse(canvas.render_gl_overlay(painter, tracking_packet=packet))
            self.assertTrue(canvas.gl_overlay_enabled)
            self.assertIs(canvas.gl_overlay_packet, packet)
            self.assertFalse(canvas.render_gl_overlay(painter, tracking_packet=packet))
            tracking.assert_called_once()
            self.assertTrue(canvas.render_gl_overlay(painter))
            playback.assert_called_once()
            self.assertEqual(painter.endNativePainting.call_count, 2)
        canvas.clear_gl_overlay()

    def mouse(self, kind, x, y, modifiers=Qt.KeyboardModifier.NoModifier):
        position = self.window.tracking_input.point(x, y)
        event = SimpleNamespace(type=lambda: kind, position=lambda: QPointF(position),
            button=lambda: Qt.MouseButton.LeftButton, modifiers=lambda: modifiers)
        return self.window.tracking_input.eventFilter(self.window.canvas, event)

    def populate(self):
        for f in range(1, 10):
            self.ctrl.buffer.put(f, dict(x=30.+f*5, y=60., w=9., h=11.), 'manual_point')

    def result(self, frame=2):
        return dict(action='match', frame=frame, origin=self.window.current_frame,
            generation=self.ctrl.generation, engine=copy.deepcopy(self.ctrl.engine),
            box=dict(x=92., y=70., w=32., h=24.), match=Match(92, 70, .95, .2, .75),
            stop=False, image=scene(pattern()))

    def test_fixed_box_changes_live_without_changing_recognition_template_or_following_scale(self):
        self.panel.manual_width.setValue(20);self.panel.manual_height.setValue(10)
        self.ctrl.running=True
        with patch.object(self.ctrl,'tick'),patch.object(self.ctrl,'submit_assist'),patch.object(self.window,'schedule_recovery_snapshot'):
            result=self.result();result['match']=replace(result['match'],rotation=90.,scale=2.,width=64,height=48)
            self.ctrl.accept(result,paced=True)
        row=self.ctrl.buffer.rows[2]
        self.assertAlmostEqual(row['w'],10);self.assertAlmostEqual(row['h'],20)
        self.assertEqual((self.panel.manual_width.value(),self.panel.manual_height.value()),(20,10))
        self.panel.manual_width.setValue(30)
        self.assertAlmostEqual(row['w'],10);self.assertAlmostEqual(row['h'],30)
        self.assertEqual((self.ctrl.engine.original.shape[1],self.ctrl.engine.original.shape[0]),(32,24))

    def test_progress_covers_template_refinement_cancel_and_independent_loading_jobs(self):
        w=self.window
        with patch.object(self.ctrl.worker,'submit'):
            self.ctrl.request('keyframe',1,box=self.ctrl.template_box)
            self.assertFalse(w.processing_bar.isHidden());self.assertTrue(w.loading_label.isHidden())
            w.begin_loading('Important load',prominent=True)
            self.ctrl.pause()
            self.assertFalse(w.processing_bar.isHidden());self.assertFalse(w.loading_label.isHidden())
            w.end_loading();self.assertTrue(w.processing_bar.isHidden());self.assertTrue(w.loading_label.isHidden())
        with patch.object(self.ctrl.refiner,'submit'):
            self.panel.assist.setCurrentText('Edge')
            row=self.ctrl.buffer.put(1,dict(x=40.,y=50.,w=9.,h=9.),'manual_point')
            self.ctrl.submit_assist(1,row)
            self.assertFalse(w.processing_bar.isHidden())
            self.ctrl.accept_refine(dict(generation=self.ctrl.generation,assist='Edge',error='test'))
            self.assertTrue(w.processing_bar.isHidden())

    def test_collision_pauses_before_request_and_resume_asks(self):
        self.ctrl.buffer.put(2, dict(x=40., y=50., w=9., h=9.), 'manual_point')
        with patch.object(self.ctrl.worker, 'submit') as submit:
            self.ctrl.start_auto()
            self.assertFalse(self.ctrl.running)
            self.assertEqual(self.ctrl.blocked_frame, 2)
            submit.assert_not_called()
            with patch.object(self.window, 'confirm_tracking_overwrite', return_value=False) as confirm:
                self.ctrl.start_auto()
                confirm.assert_called_once_with(2)
                submit.assert_not_called()
            with patch.object(self.window, 'confirm_tracking_overwrite', return_value=True):
                self.ctrl.start_auto()
                self.assertTrue(self.ctrl.overwrite_run)
                self.assertEqual(submit.call_args.args[0]['frame'], 2)
            self.ctrl.pause()
            self.assertFalse(self.ctrl.overwrite_run)

    def test_existing_duplicate_rows_pause_and_replacement_collapses_only_this_id(self):
        session = self.window.session
        session.base_df = pd.DataFrame([dict(frame=2, track_id=tid, **{'class':'bee'},
            x=40., y=50., w=9., h=9., detected=1, confidence=.9) for tid in (1, 1, 2)])
        session.rebuild()
        self.ctrl.buffer = TrackingBuffer(session, 1, 'bee', 'Auto')
        with patch.object(self.ctrl.worker, 'submit') as submit:
            self.ctrl.start_auto()
            self.assertEqual(self.ctrl.blocked_frame, 2)
            submit.assert_not_called()
        self.window.current_frame = 2
        self.ctrl.quick_correct(65, 60)
        self.ctrl.finish()
        self.assertEqual(len(session.frame_rows(2)), 2)
        self.assertEqual(len(session.track_rows(1)), 1)
        self.assertEqual(session.track_rows(2).iloc[0].x, 40.)
        session.undo()
        self.assertEqual(len(session.frame_rows(2)), 3)

    def test_guided_run_button_confirms_blocked_frame_before_next_hold(self):
        self.panel.guided.setChecked(True)
        self.ctrl.blocked_frame = 2
        with patch.object(self.window, 'confirm_tracking_overwrite', return_value=True) as confirm:
            self.ctrl.start_auto()
        confirm.assert_called_once_with(2)
        self.assertTrue(self.ctrl.overwrite_run)
        self.assertFalse(self.ctrl.running)
        with patch.object(self.ctrl.worker, 'submit') as submit:
            self.mouse(QEvent.Type.MouseButtonPress, 90, 70)
        self.assertTrue(self.ctrl.running)
        self.assertEqual(submit.call_args.args[0]['frame'], 2)

    def test_overwrite_checkbox_bypasses_confirmation_and_keeps_one_position(self):
        self.populate()
        self.panel.overwrite.setChecked(True)
        with patch.object(self.ctrl.worker, 'submit'), patch.object(self.window, 'confirm_tracking_overwrite') as confirm:
            self.ctrl.start_auto()
            self.assertTrue(self.ctrl.running)
            confirm.assert_not_called()
        self.ctrl.pause()
        self.ctrl.quick_correct(81, 64)
        self.ctrl.finish()
        rows = self.window.session.track_rows(1)
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows.frame.nunique(), 9)

    def test_speed_cap_defers_early_results_and_pause_discards_them(self):
        self.ctrl.running = self.ctrl.busy = True
        self.ctrl.last_display_time = 10.
        result = self.result()
        with patch('ui.tracking_controller.time.perf_counter', return_value=10.01), patch.object(self.ctrl, 'match_interval', return_value=.04):
            self.ctrl.accept(result)
        self.assertIs(self.ctrl.pending_result, result)
        self.assertNotIn(2, self.ctrl.buffer.rows)
        self.ctrl.pause()
        self.assertIsNone(self.ctrl.pending_result)
        self.ctrl.accept(result)
        self.assertNotIn(2, self.ctrl.buffer.rows)

    def test_speed_cap_delivers_due_result_and_updates_rate(self):
        self.ctrl.running = self.ctrl.busy = True
        self.ctrl.last_display_time = 10.
        self.ctrl.rate_points.append((10., 1))
        self.ctrl.pending_result = self.result()
        with patch('ui.tracking_controller.time.perf_counter', return_value=10.08), patch.object(self.ctrl, 'match_interval', return_value=.08), patch.object(self.ctrl, 'display'), patch.object(self.ctrl.worker, 'submit'):
            self.ctrl.tick()
        self.assertIn(2, self.ctrl.buffer.rows)
        self.assertTrue(self.panel.rate_label.text().startswith('0.50x'))

    def test_speed_interval_includes_display_preparation(self):
        self.ctrl.running = self.ctrl.busy = True
        self.ctrl.last_display_time = 10.
        self.ctrl.rate_points.append((10., 1))
        clock = [10.05]

        def display(frame, _image):
            self.window.current_frame = frame
            clock[0] += .03

        with (
            patch.object(self.ctrl, 'display', side_effect=display),
            patch.object(self.ctrl.worker, 'submit'),
            patch.object(self.ctrl, 'match_interval', return_value=.04),
            patch('ui.tracking_controller.time.perf_counter', side_effect=lambda: clock[0]),
        ):
            self.ctrl.accept(self.result())
            following = self.result(3)
            self.ctrl.accept(following)
            self.assertIs(self.ctrl.pending_result, following)
            clock[0] = 10.091
            self.ctrl.tick()
        self.assertIn(3, self.ctrl.buffer.rows)
        self.assertIsNone(self.ctrl.pending_result)

    def test_auto_prepares_next_match_during_display_and_respects_pause(self):
        self.ctrl.running = self.ctrl.busy = True
        self.ctrl.last_display_time = 10.
        self.ctrl.rate_points.append((10., 1))
        result = self.result()
        following = dict(self.result(3), origin=2)

        def show_frame(frame, **_):
            submit.assert_called_once()
            request = submit.call_args.args[0]
            self.assertEqual((request['origin'], request['frame']), (2, 3))
            self.assertIs(request['engine'], result['engine'])
            self.assertIn(2, self.ctrl.buffer.rows)
            self.window.current_frame = frame
            self.ctrl.accept(following)
            self.ctrl.tick()
            self.assertNotIn(3, self.ctrl.buffer.rows)

        with (
            patch.object(self.window, 'show_frame', side_effect=show_frame),
            patch.object(self.ctrl.worker, 'submit') as submit,
            patch.object(self.ctrl, 'match_interval', return_value=.04),
            patch('ui.tracking_controller.time.perf_counter', return_value=10.1),
        ):
            self.ctrl.accept(result)
        self.assertIs(self.ctrl.pending_result, following)
        self.ctrl.pause()
        self.ctrl.accept(following)
        self.assertIsNone(self.ctrl.pending_result)
        self.assertNotIn(3, self.ctrl.buffer.rows)

    def test_alt_click_during_busy_auto_corrects_without_losing_templates(self):
        self.ctrl.running = self.ctrl.busy = True
        token = self.ctrl.buffer.token
        self.mouse(QEvent.Type.MouseButtonPress, 50, 60, Qt.KeyboardModifier.AltModifier)
        self.assertFalse(self.ctrl.running)
        self.assertEqual(self.ctrl.buffer.token, token)
        self.assertEqual(len(self.ctrl.engine.templates), 1)
        row = self.ctrl.buffer.rows[1]
        self.assertAlmostEqual(row['x'], 50, delta=.3)
        self.assertEqual(row['position_source'], 'manual_point')

    def test_offset_and_keyframe_tools_are_exclusive_with_manual_takeover(self):
        self.panel.mark_offset.setChecked(True)
        self.ctrl.arm_keyframe()
        self.assertFalse(self.panel.mark_offset.isChecked())
        self.assertTrue(self.ctrl.armed)
        self.ctrl.quick_correct(50, 60)
        self.assertFalse(self.ctrl.armed)
        self.assertTrue(self.ctrl.manual_active)
        self.assertEqual(len(self.ctrl.engine.templates), 1)
        self.ctrl.clear()
        self.assertFalse(self.panel.mark_offset.isChecked())

    def test_auto_and_manual_share_edge_assist(self):
        self.panel.assist.setCurrentText('Edge')
        with patch.object(self.ctrl.refiner, 'submit') as submit, patch.object(self.ctrl, 'display'):
            self.ctrl.accept(self.result())
            self.assertEqual(submit.call_args.args[0]['frame'], 2)
            self.ctrl.manual_point(50, 60)
            self.assertEqual(submit.call_count, 2)
            self.assertEqual(submit.call_args.args[0]['assist'], 'Edge')

    def test_mark_offset_inverse_pose_and_numeric_changes_survive_ui_refresh(self):
        self.ctrl.engine.last_rotation, self.ctrl.engine.last_scale = 90., 1.5
        self.ctrl.set_mark_offset(96, 55)
        np.testing.assert_allclose(self.ctrl.engine.templates[0]['offset'], (10, 4), atol=1e-8)
        self.panel.offset_x.setValue(8.)
        self.assertEqual(self.ctrl.engine.templates[0]['offset'], (8., 4.))
        self.assertEqual(self.panel.offset_x.value(), 8.)

    def test_curve_preview_discard_does_not_mutate_pending_rows(self):
        self.populate()
        before = copy.deepcopy(self.ctrl.buffer.rows)
        self.panel.curve_start.setValue(1)
        self.panel.curve_end.setValue(9)
        self.ctrl.start_curve()
        self.ctrl.curve_preview.move(1, 'outgoing', (50, 100))
        self.ctrl.discard_curve()
        self.assertEqual(self.ctrl.buffer.rows, before)
        self.assertFalse(self.window.session.commands)

    def test_curve_apply_is_one_undo_after_pending_session(self):
        self.populate()
        self.panel.curve_start.setValue(1)
        self.panel.curve_end.setValue(9)
        self.ctrl.start_curve()
        self.ctrl.curve_preview.move(1, 'outgoing', (50, 110))
        expected = self.ctrl.curve_preview.positions()[4]
        self.ctrl.apply_curve()
        self.assertEqual(len(self.window.session.commands), 2)
        row = self.window.session.frame_rows(4).iloc[0]
        np.testing.assert_allclose((row.x, row.y), expected)
        self.assertEqual((row.w, row.h), (9, 11))
        self.ctrl.finish()
        self.window.session.undo()
        self.assertEqual(self.window.session.frame_rows(4).iloc[0].y, 60.)
        self.window.session.redo()
        self.assertAlmostEqual(self.window.session.frame_rows(4).iloc[0].y, expected[1])

    def test_trail_pick_ignores_stale_ids_during_file_switch(self):
        self.populate()
        picker = self.window.tracking_input
        with patch.object(picker, 'pick_ids', return_value={99}), \
                patch.object(self.window.session, 'track_rows', return_value=pd.DataFrame()):
            self.assertEqual(len(picker.pickable_trail_points()), 0)

    def test_trail_pick_and_curve_drag_under_expanded_transform(self):
        self.populate()
        self.ctrl.manual_active = False
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.panel.pick_trail.setChecked(True)
        canvas = self.window.canvas
        matrix = np.array([[0., -1., 160.], [1., 0., 20.], [0., 0., 1.]])
        canvas.video_to_display_matrix = matrix
        canvas.display_to_video_matrix = np.linalg.inv(matrix)
        self.window.current_frame = 9
        self.window.trail_before_check.setChecked(True)
        with patch.object(self.window, 'seek_frame') as seek:
            self.mouse(QEvent.Type.MouseButtonPress, 50, 60)
            seek.assert_called_once_with(4)
        self.panel.curve_start.setValue(1)
        self.panel.curve_end.setValue(9)
        self.ctrl.start_curve()
        self.mouse(QEvent.Type.MouseButtonPress, 35, 60)
        self.mouse(QEvent.Type.MouseMove, 40, 65)
        self.mouse(QEvent.Type.MouseButtonRelease, 40, 65)
        np.testing.assert_allclose(self.ctrl.curve_preview.anchors[1]['point'], (40, 65), atol=.3)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'], 35.)
        image = QImage(720, 560, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            self.window.tracking_input.paint(painter)
        finally:
            painter.end()
        self.assertTrue(any(image.constBits()))

    def test_cached_geometry_matches_display_and_invalidates_on_refinement(self):
        self.populate()
        interaction = self.window.tracking_input
        points = interaction.trail_points()
        expected = np.asarray(self.window.smooth_trail_points(points.tolist()))
        actual = smooth_segments(points)
        np.testing.assert_allclose(actual[:, :3], expected[:-1], atol=1e-9)
        interaction.trail_points()
        original = interaction.segments
        self.assertIs(original, interaction.segments)
        self.ctrl.buffer.rows[4]['y'] = 100.
        self.ctrl.buffer.touch(4)
        interaction.trail_points()
        self.assertIsNot(original, interaction.segments)
        self.assertEqual(interaction.points[3, 2], 100.)

    def test_status_is_one_line_with_full_tooltip_and_numeric_fields_compact(self):
        self.ctrl.status('Long status ' * 50)
        self.assertFalse(self.panel.status.wordWrap())
        self.assertEqual(self.panel.status.text(), self.panel.status.toolTip())
        self.panel.resize(760, 265)
        self.panel.subtabs.setCurrentIndex(2)
        self.panel.show()
        self.app.processEvents()
        self.assertLessEqual(self.panel.status.width(), self.panel.width())

    def test_real_video_multiple_keyframes_speed_cap_and_navigation(self):
        self.ctrl.cancel()
        window, ctrl = self.window, self.ctrl
        window.render_mode_combo.setCurrentText('cpu_frames')
        window.settings.setValue('decoder/backend', 'opencv')
        window.settings.setValue('display/overlay_preview_backend', 'qt')
        def wait(predicate):
            deadline = time.monotonic()+10
            while not predicate() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.002)
            self.assertTrue(predicate(), self.panel.status.text())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'appearance.avi'
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 25, (180, 140))
            first, second = pattern(), np.flip(pattern(), axis=1).copy()
            for frame in range(1, 13):
                writer.write(scene(first if frame <= 5 else second, center=(80+frame, 70)))
            writer.release()
            try:
                window.load_video(path, auto_open_csv=False)
                wait(lambda: not window.video_index_pending())
                window.command_mode_tabs.setCurrentWidget(self.panel)
                self.panel.threshold.setValue(.6)
                self.panel.margin.setValue(.03)
                self.panel.overwrite.setChecked(True)
                ctrl.arm_keyframe()
                ctrl.set_keyframe(dict(x=81., y=70., w=32., h=24.))
                wait(lambda: ctrl.template_ready)
                window.seek_frame(8)
                wait(lambda: window.current_frame == 8)
                ctrl.arm_keyframe()
                ctrl.set_keyframe(dict(x=88., y=70., w=32., h=24.))
                wait(lambda: ctrl.template_ready)
                self.assertEqual(len(ctrl.engine.templates), 2)
                ctrl.choose_template(0)
                wait(lambda: window.current_frame == 1)
                start = time.perf_counter()
                with patch.object(window, 'playback_interval_sec', return_value=.02):
                    ctrl.start_auto()
                    wait(lambda: not ctrl.running)
                self.assertGreaterEqual(time.perf_counter()-start, .20)
                self.assertEqual(window.current_frame, 12, self.panel.status.text())
                self.assertEqual(len(ctrl.buffer.rows), 12)
                self.assertEqual(ctrl.buffer.rows[12]['template_frame'], 8)
                self.assertAlmostEqual(ctrl.buffer.rows[12]['x'], 92, delta=1)
                self.assertTrue(ctrl.finish())
                self.assertEqual(len(window.session.commands), 1)
                self.assertEqual(window.session.working_df.frame.nunique(), 12)
            finally:
                ctrl.cancel()
                ctrl.shutdown()
                if ctrl.worker.thread:
                    ctrl.worker.thread.join(3)
                window.session.dirty = False
                window.close()
                self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
