import json
from pathlib import Path
import tempfile
import unittest
from PySide6.QtWidgets import QMessageBox
import numpy as np
from unittest.mock import patch
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor
from app.settings import read_postprocess_settings, write_postprocess_settings, remove_transient_settings
import test_settings_roundtrip as fixtures


class RuntimeSettingsHudTests(unittest.TestCase):
    def test_startup_does_not_mask_a_custom_legacy_opacity(self):
        from unittest.mock import patch
        from app.config import ensure_settings_ini
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.ini'
            settings = QSettings(str(path), QSettings.IniFormat)
            settings.setValue('display/metric_grid_alpha', 51)
            settings.setValue('display/metric_grid_style', 'dot')
            settings.sync()
            with patch('app.config.SETTINGS_INI_PATH', path):
                ensure_settings_ini()
            settings.sync()
            self.assertEqual(settings.value('display/metric_grid_opacity_percent', type=int), 20)
            self.assertEqual(settings.value('display/metric_grid_style'), 'dot')

    def test_grid_opacity_migrates_legacy_values_and_reaches_canvas_and_export(self):
        for legacy, percent, alpha in ((None, 80, 204), (120, 80, 204), (51, 20, 51), (0, 0, 0), (255, 100, 255)):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'settings.ini'
                settings = QSettings(str(path), QSettings.IniFormat)
                if legacy is not None:
                    settings.setValue('display/metric_grid_alpha', legacy)
                    settings.setValue('display/metric_grid_style', 'dot')
                settings.sync()
                with self.window(path) as w:
                    self.assertEqual(w.metric_grid_opacity_spin.value(), percent)
                    self.assertEqual(w.metric_grid_style_combo.currentText(), 'solid' if legacy is None else 'dot')
                    if legacy is None:
                        self.assertAlmostEqual(w.metric_grid_width_spin.value(), 1.5)
                    w.session.scale_calibration = 12.
                    w.metric_grid_check.setChecked(True)
                    w.refresh_metric_grid_overlay()
                    self.assertEqual(w.canvas.metric_plane['style']['alpha'], alpha)
                    self.assertEqual(w.export_metric_grid()['style']['alpha'], alpha)
                    self.assertEqual(w.display_settings_values()['display/metric_grid_opacity_percent'], percent)

    def test_grid_raster_composites_percent_opacity_once(self):
        # Thick solid line avoids fractional antialias coverage at the test pixel.
        # This verifies actual blending, not just the settings-to-alpha conversion.
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QImage, QPainter
        from rendering.metric_grid import draw_metric_grid, metric_grid_path
        from core.display_settings import opacity_percent_to_qt_alpha

        path = metric_grid_path([[(5., 16.), (27., 16.)]])
        for background in (0, 60, 190):
            for percent in (0, 10, 20, 50, 80, 100):
                with self.subTest(background=background, percent=percent):
                    image = QImage(32, 32, QImage.Format.Format_RGB32)
                    image.fill(QColor(background, background, background))
                    painter = QPainter(image)
                    try:
                        draw_metric_grid(painter, path, dict(color=[255, 255, 255],
                            alpha=opacity_percent_to_qt_alpha(percent), width=4.,
                            outline_width=0., style='solid'), QRectF(0, 0, 32, 32))
                    finally:
                        painter.end()
                    a = opacity_percent_to_qt_alpha(percent) / 255.
                    expected = round(background * (1-a) + 255*a)
                    self.assertLessEqual(abs(image.pixelColor(16, 16).red() - expected), 1)
                    self.assertEqual(image.pixelColor(16, 5).red(), background)

    def test_canvas_mode_has_one_selected_button_and_retains_preference_on_cancel(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            self.assertTrue(w.camera_canvas_fixed_video_check.isChecked())
            w.set_camera_canvas_mode('fixed_canvas', refresh=False)
            self.assertTrue(w.camera_canvas_expand_check.isChecked())
            self.assertFalse(w.camera_canvas_fixed_video_check.isChecked())
            w.set_camera_canvas_mode('fixed_video', refresh=False)
            w.set_widget_value_quietly(w.render_mode_combo, 'mpv_gl')
            w.camera_canvas_expand_check.click()
            self.assertEqual(w.camera_canvas_mode(), 'fixed_canvas')
            self.assertEqual(w.render_mode_combo.currentText(), 'mpv_gl')
            self.assertTrue(w.render_mode_combo.isEnabled())
            self.assertEqual(int(w.camera_canvas_expand_check.isChecked()) +
                             int(w.camera_canvas_fixed_video_check.isChecked()), 1)
            w.set_camera_canvas_mode('fixed_canvas', refresh=False)
            w.save_display_settings()
            self.assertEqual(str(w.settings.value('display/camera_canvas_mode')), 'fixed_canvas')
            self.assertEqual(w.metric_grid_scope_combo.currentData(), 'canvas')

    setUpClass = fixtures.SettingsRoundtripTests.__dict__['setUpClass']
    window = fixtures.SettingsRoundtripTests.window

    def test_gpu_preference_preserves_unrelated_windows_flags(self):
        import sys
        from unittest.mock import MagicMock
        from media.gpu import set_render_preference, prepare_render_environment
        registry=MagicMock()
        registry.QueryValueEx.return_value=("GpuPreference=1;OtherFlag=enabled;",1)
        with patch.dict(sys.modules,winreg=registry),patch("media.gpu.sys.platform","win32"):
            set_render_preference("high")
            self.assertEqual(registry.SetValueEx.call_args.args[-1],"OtherFlag=enabled;GpuPreference=2;")
            registry.QueryValueEx.return_value=("GpuPreference=2;OtherFlag=enabled;",1)
            set_render_preference("auto")
            self.assertEqual(registry.SetValueEx.call_args.args[-1],"OtherFlag=enabled;")
        with patch("media.gpu.sys.platform","linux"),patch("os.environ", {}):
            from types import SimpleNamespace
            prepare_render_environment(SimpleNamespace(value=lambda *_args:"1"))
            import os
            self.assertEqual(os.environ["DRI_PRIME"],"1")

    def test_editing_existing_ruler_updates_placement_without_rebasing_other_points(self):
        image=np.zeros((100,200,3),np.uint8)
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            w.session.set_video_info('sample.mp4',fps=25,total_frames=9,width=200,height=100)
            w.session.scale_calibration={'type':'uniform','px_per_cm':20,'lines':[
                {'id':'L1','points':[[10,20],[50,20],[90,20]],'segments_cm':[2., 2.],
                 'reference_frame':1,'placement_frame':1}]}
            w.session.scale_px_per_cm=20
            w.camera_motion_keyframes={1:[(30,40)],9:[(42,40)]}
            w.overlay_gl_disabled_for_session=True;w.refresh_bounds()
            w.show_calibration_page(w.scale_tab_widget)
            w.show_frame(6,update_panels=False,frame_override=image)
            w.begin_scale_edit();w.move_scale_point_to(0,1,53,20)
            from test_geometry_audit import wait_for_scale_result
            wait_for_scale_result(w)
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                self.assertTrue(w.apply_scale_edit())
            line=w.session.scale_calibration['lines'][0]
            self.assertEqual(line['placement_frame'],6);self.assertEqual(line['reference_frame'],1)
            self.assertEqual(line['points'][0],[10.,20.]);self.assertEqual(line['points'][-1],[90.,20.])
            w.show_frame(8,update_panels=False,frame_override=image)
            w.begin_scale_edit();w.move_scale_point_to(0,0,5,20)
            from test_geometry_audit import wait_for_scale_result
            wait_for_scale_result(w)
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                self.assertTrue(w.apply_scale_edit())
            self.assertEqual(w.session.scale_calibration['lines'][0]['placement_frame'],8)

    def test_playback_frame_policy_uses_exclusive_radio_buttons(self):
        from PySide6.QtWidgets import QRadioButton

        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            speed, complete = w.playback_correct_speed_check, w.playback_no_drop_check
            self.assertIsInstance(speed, QRadioButton)
            self.assertIsInstance(complete, QRadioButton)
            self.assertTrue(speed.isChecked())
            complete.click()
            self.assertTrue(complete.isChecked())
            self.assertFalse(speed.isChecked())
            self.assertEqual(w.playback_frame_policy(), 'complete')
            complete.click()
            self.assertEqual(w.playback_frame_policy(), 'complete')
            speed.click()
            self.assertFalse(complete.isChecked())
            self.assertEqual(w.playback_frame_policy(), 'speed')

    def test_camera_hud_alias_and_scoped_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            settings=QSettings(str(path),QSettings.IniFormat)
            settings.setValue('display/hud_camera',False)
            settings.setValue('camera/show_hud',True);settings.sync()
            with self.window(path) as w:
                self.assertFalse(w.hud_checks['camera'].isChecked())
                self.assertFalse(w.camera_motion_hud_check.isChecked())
                w.camera_motion_hud_check.setChecked(True)
                self.assertTrue(w.hud_checks['camera'].isChecked())
                w.hud_checks['camera'].setChecked(False)
                self.assertFalse(w.camera_motion_hud_check.isChecked())
                w.settings_scope_combo.setCurrentText('View Geometry')
                w.save_display_settings()
                self.assertFalse(w.setting_bool('display/hud_camera',True))
                self.assertFalse(w.setting_bool('camera/show_hud',True))

    def test_camera_anchor_display_modes_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.ini'
            with self.window(path) as w:
                self.assertEqual(w.camera_motion_threshold(), 1)
                self.assertIn('Click Threshold', w.camera_motion_threshold_btn.toolTip())
                marker = w.camera_motion_marker_check
                self.assertEqual(marker.checkState(), Qt.CheckState.PartiallyChecked)
                w.session.set_video_info('sample.mp4', fps=25, total_frames=8, width=200, height=100)
                w.camera_motion_keyframes = {1: [(30, 40)], 8: [(32, 41)]}
                w.set_widget_value_quietly(w.camera_motion_enable_check, True)
                w.refresh_bounds()
                w.show_frame(1, update_panels=False, frame_override=np.zeros((100, 200, 3), np.uint8))
                for state in (Qt.CheckState.PartiallyChecked, Qt.CheckState.Unchecked, Qt.CheckState.Checked):
                    marker.setCheckState(state)
                    w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
                    self.assertEqual(w.slider.camera_keyframes, [1, 8] if state == Qt.CheckState.Checked else [])
                    self.assertEqual(bool(w.canvas.overlay_camera_markers), state != Qt.CheckState.Unchecked)
                    w.show_calibration_page(w.scale_tab_widget)
                    self.assertEqual(w.slider.camera_keyframes, [1, 8])
                    w.show_calibration_page(w.camera_tab_widget)
                    self.assertEqual(w.slider.camera_keyframes, [1, 8])
                    self.assertEqual(bool(w.canvas.overlay_camera_markers), state != Qt.CheckState.Unchecked)
                    w.save_display_settings(scope='View Geometry')
                    self.assertEqual(int(w.settings.value('camera/show_anchor')), state.value)
                marker.setCheckState(Qt.CheckState.PartiallyChecked)
                w.settings_scope_combo.setCurrentText('View Geometry')
                w.reset_display_settings()
                self.assertEqual(marker.checkState(), Qt.CheckState.Checked)
            with self.window(path) as w:
                self.assertEqual(w.camera_motion_marker_check.checkState(), Qt.CheckState.Checked)

    def test_calibration_and_coordinate_frames_are_scoped_and_layered(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            w.session.set_video_info('sample.mp4', fps=25, total_frames=8, width=200, height=100)
            w.refresh_bounds()
            w.camera_motion_keyframes = {2: [(30, 40)]}
            bars = [{'points': [[10, 20], [90, 20]], 'raw_observations': [{'frame': 2}, {'frame': 6}]}]
            w.session.working_info_points.update(markers=dict(origin=dict(x=2, y=3, frame=2),
                                                              custom=dict(x=3, y=4, frame=2)))
            w.session.working_info_points['marker_types'] = [
                dict(key='custom', kind='coordinate', name='Custom', style=dict(symbol='★'))]
            w.show_calibration_page(w.camera_tab_widget)
            with patch.object(w, 'scale_panel_evidence', return_value=(bars, [], set())):
                w.update_slider_marks()
            symbols = w.slider.symbol_layout()
            self.assertEqual([s.text for s in symbols if s.frame == 2], ['+', '|'])
            self.assertEqual([s.frame for s in symbols if s.text == '|'], [2, 6])
            w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
            w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
            symbols = [s.text for s in w.slider.symbol_layout() if s.frame == 2]
            self.assertEqual(symbols[0], '★')
            self.assertIn(symbols[-1], ('⁜', '+'))
            self.assertNotIn('|', symbols)

    def test_close_returns_to_empty_canvas_without_a_synthetic_hud(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            w.session.set_video_info('sample.mp4', fps=25, total_frames=8, width=200, height=100)
            w.show_frame(1, frame_override=np.zeros((100, 200, 3), np.uint8))
            w.close_current_bout()
            w.refresh_display()
            self.assertIsNone(w.canvas.picture_size)
            self.assertIsNone(w.canvas.metric_plane)
            self.assertFalse(w.slider.band_layout())
            self.assertFalse(w.slider.symbol_layout())

    def test_scale_calibration_bars_only_appear_in_scale(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            w.session.scale_calibration = {
                'type': 'uniform', 'lines': [{'points': [[10, 20], [90, 20]], 'length_cm': 4}],
            }
            w.show_calibration_page(w.scale_tab_widget)
            self.assertTrue(w.canvas.scale_bar_overlay_visible)
            w.show_calibration_page(w.camera_tab_widget)
            self.assertFalse(w.canvas.scale_bar_overlay_visible)
            w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
            self.assertFalse(w.canvas.scale_bar_overlay_visible)
            w.show_calibration_page(w.scale_tab_widget)
            self.assertTrue(w.canvas.scale_bar_overlay_visible)

    def test_pin_single_scale_bar_preserves_canvas_position_and_length(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            w.session.set_video_info('sample.mp4', fps=25, total_frames=9, width=200, height=100)
            w.session.scale_calibration = {
                'type': 'uniform', 'lines': [{'points': [[10, 20], [90, 20]], 'length_cm': 4}],
            }
            w.camera_motion_keyframes = {1: [(30, 40)], 9: [(42, 40)]}
            w.set_widget_value_quietly(w.camera_motion_enable_check, True)
            w.set_widget_value_quietly(w.camera_canvas_expand_check, True)
            w.overlay_gl_disabled_for_session = True
            w.refresh_bounds()
            w.show_calibration_page(w.scale_tab_widget)
            image = np.zeros((100, 200, 3), np.uint8)
            w.show_frame(4, update_panels=False, frame_override=image)
            reference = w.canvas.scale_bar_overlay[0]['points']
            self.assertFalse(w.pin_scale_bar_btn.isEnabled())
            w.begin_scale_edit()
            self.assertTrue(w.pin_scale_bar_btn.isEnabled())
            w.pin_scale_bar_btn.trigger()
            self.assertFalse(w.pin_scale_bar_btn.isEnabled())
            self.assertEqual(w.scale_pending_space, 'source')
            self.assertEqual(w.canvas.scale_bar_overlay[0]['points'], reference)
            w.cancel_scale_edit()
            self.assertNotIn('space', w.session.scale_calibration)
            w.begin_scale_edit()
            w.pin_scale_bar_btn.trigger()
            from test_geometry_audit import wait_for_scale_result
            wait_for_scale_result(w)
            self.assertTrue(w.apply_scale_edit())
            self.assertEqual(w.session.scale_calibration.get('space', 'source'), 'source')
            self.assertEqual(w.session.scale_calibration['lines'][0]['reference_frame'], 1)
            self.assertEqual(w.session.scale_calibration['lines'][0]['placement_frame'], 4)
            self.assertAlmostEqual(w.session.scale_px_per_cm, 20)
            w.show_frame(9, update_panels=False, frame_override=image)
            self.assertNotEqual(w.source_point_to_camera_canvas(10, 20), tuple(reference[0]))
            self.assertEqual(w.canvas.scale_bar_overlay[0]['points'], reference)

    def test_pin_scale_bar_uses_calibration_frame_after_reopening(self):
        image = np.zeros((100, 200, 3), np.uint8)
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / 'settings.ini'
            annotation = Path(folder) / 'reviewed.sqlite'
            source = Path(folder) / 'input.csv'
            source.write_text('frame,track_id,class,detected,confidence,x,y,w,h\n1,1,bee,1,90,45,40,15,15\n',
                              encoding='utf-8')
            with self.window(settings) as w:
                w.session.load_annotation(source)
                w.session.set_video_info('sample.mp4', fps=25, total_frames=9, width=200, height=100)
                w.overlay_gl_disabled_for_session = True
                w.refresh_bounds()
                w.show_calibration_page(w.scale_tab_widget)
                w.show_frame(2, update_panels=False, frame_override=image)
                w.begin_scale_edit()
                w.add_scale_bar()
                self.assertEqual(w.scale_pending_bars[0]['placement_frame'], 2)
                w.show_frame(4, update_panels=False, frame_override=image)
                w.move_scale_point_to(0, 0, 10, 20)
                w.move_scale_point_to(0, 1, 90, 20)
                w.show_frame(7, update_panels=False, frame_override=image)
                w.write_scale_length_map(w.scale_pending_bars[0], {0: 4})
                from test_geometry_audit import wait_for_scale_result
                self.assertEqual(w.scale_model_combo.currentData(), 'auto')
                self.assertEqual(wait_for_scale_result(w).calibration['type'], 'uniform')
                self.assertTrue(w.apply_scale_edit())
                from core.reviewer_core import EditCommand
                w.session.add_command(EditCommand('set_hive', {'x': 50, 'y': 30, 'frame': 3}))
                w.session.save_edited_as(annotation)

            with self.window(settings) as w:
                w.session.load_annotation(annotation)
                self.assertEqual(w.session.working_info_points['hive_reference_frame'], 3)
                self.assertEqual(w.session.scale_calibration['lines'][0]['last_edited_frame'], 4)
                w.session.set_video_info('sample.mp4', fps=25, total_frames=9, width=200, height=100)
                w.camera_motion_keyframes = {1: [(30, 40)], 9: [(42, 40)]}
                w.set_widget_value_quietly(w.camera_motion_enable_check, True)
                w.set_widget_value_quietly(w.camera_canvas_expand_check, True)
                w.overlay_gl_disabled_for_session = True
                w.refresh_bounds()
                w.show_calibration_page(w.scale_tab_widget)
                w.show_frame(9, update_panels=False, frame_override=image)
                before = w.canvas.scale_bar_overlay[0]['points']
                expected = [list(w.source_point_to_camera_canvas(x, 20, 4)) for x in (10, 90)]
                self.assertEqual(before, expected)
                w.begin_scale_edit()
                w.pin_scale_bar_btn.trigger()
                from test_geometry_audit import wait_for_scale_result
                wait_for_scale_result(w)
                self.assertTrue(w.apply_scale_edit())
                self.assertEqual(w.current_frame, 9)
                self.assertEqual(w.canvas.scale_bar_overlay[0]['points'], expected)
                self.assertEqual(w.session.scale_calibration['lines'][0]['reference_frame'], 1)
                self.assertEqual(w.session.scale_calibration['lines'][0]['placement_frame'], 4)
                self.assertAlmostEqual(w.session.scale_px_per_cm, 20)

    def test_hive_and_scale_stay_with_background_across_canvas_toggle(self):
        from core.reviewer_core import EditCommand
        from core.scale_calibration import planar_calibration_matrix
        image = np.zeros((100, 200, 3), np.uint8)
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            w.session.set_video_info('sample.mp4', fps=25, total_frames=9, width=200, height=100)
            w.session.add_command(EditCommand('set_hive', {'x': 50, 'y': 30, 'frame': 3}))
            metric = np.array([[.05, .002, 0.], [0., .05, 0.], [.0001, 0., 1.]])
            w.session.scale_calibration = {'type': 'homography', 'matrix_px_to_cm': metric.tolist(), 'lines': [
                {'id': 'L1', 'points': [[20, 30], [80, 30]], 'length_cm': 3, 'reference_frame': 3},
                {'id': 'L2', 'points': [[20, 60], [80, 60]], 'length_cm': 3, 'reference_frame': 1},
            ]}
            w.camera_motion_keyframes = {1: [(30, 40)], 9: [(42, 58)]}
            w.set_widget_value_quietly(w.camera_motion_enable_check, True)
            w.overlay_gl_disabled_for_session = True
            w.refresh_bounds()
            w.show_calibration_page(w.scale_tab_widget)
            w.show_frame(3, update_panels=False, frame_override=image)
            np.testing.assert_allclose(w.canvas.axis_origin_point, (50, 30))
            w.set_widget_value_quietly(w.camera_canvas_expand_check, True)
            w.show_frame(3, update_panels=False, frame_override=image)
            pinned = w.canvas.axis_origin_point
            bar = w.canvas.scale_bar_overlay[0]['points']
            np.testing.assert_allclose(pinned, w.source_point_to_camera_canvas(50, 30, 3))
            w.show_frame(9, update_panels=False, frame_override=image)
            np.testing.assert_allclose(w.canvas.axis_origin_point, pinned)
            np.testing.assert_allclose(w.canvas.scale_bar_overlay[0]['points'], bar)
            effective = planar_calibration_matrix(w.canvas.overlay_video_info['scale_calibration'])
            measured = effective @ [*pinned, 1.]
            expected_metric = metric @ [50., 30., 1.]
            np.testing.assert_allclose(measured / measured[2], expected_metric / expected_metric[2])
            w.update_scale_status_labels()
            self.assertIn('L1 placed at Frame=3', w.scale_need_label.toolTip())
            self.assertIn('L2 placed at Frame=1', w.scale_need_label.toolTip())
            w.update_marker_table()
            self.assertEqual(w.marker_table.item(0, w._marker_columns.index('hive')).toolTip(), '50, 30 (Frame=3)')
            w.set_widget_value_quietly(w.camera_canvas_expand_check, False)
            w.show_frame(9, update_panels=False, frame_override=image)
            np.testing.assert_allclose(w.source_point_to_camera_canvas(*w.canvas.axis_origin_point, 9), pinned)

    def test_camera_motion_reuses_calibration_in_its_saved_reference_frame(self):
        from core.scale_calibration import derive_calibration, pixels_to_metric
        calibration = derive_calibration([
            {'id': 'L1', 'points': [[0, 0], [200, 0]], 'length_cm': 10, 'reference_frame': 1},
            {'id': 'L2', 'points': [[0, 30], [120, 230]], 'length_cm': 12, 'reference_frame': 1},
        ])
        self.assertEqual(calibration['type'], 'local_field')
        poses = (np.array([[1., 0., 14.], [0., 1., -6.], [0., 0., 1.]]),
                 np.array([[0., -1., 50.], [1., 0., 20.], [0., 0., 1.]]),
                 np.array([[1.2, .1, 5.], [.04, .9, 4.], [.0007, -.0006, 1.]]))
        points = np.array([[15., 55.], [37., 90.]])
        origin = (25., 35.)
        reference = np.column_stack((np.vstack((origin, points)), np.ones(len(points) + 1)))
        expected = pixels_to_metric(calibration, points, origin_px=origin)
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w, \
                patch.object(w, 'camera_reference_matrix') as matrix, \
                patch('ui.operations.scale.derive_calibration', wraps=derive_calibration) as fit:
            for pose in poses:
                matrix.return_value = pose
                displayed = w.scale_calibration_for_display(calibration, 5)
                self.assertIs(displayed, w.scale_calibration_for_display(calibration, 6))
                projected = reference @ pose.T
                position = projected[:, :2] / projected[:, 2:]
                np.testing.assert_allclose(pixels_to_metric(displayed, position[1:], origin_px=position[0]), expected)
            fit.assert_not_called()

    def test_scale_and_axis_placements_work_before_or_after_camera_anchors(self):
        image = np.zeros((100, 200, 3), np.uint8)
        for anchors_first in (False, True):
            with self.subTest(anchors_first=anchors_first), tempfile.TemporaryDirectory() as folder, \
                    self.window(Path(folder) / 'settings.ini') as w:
                w.session.set_video_info('sample.mp4', fps=25, total_frames=9, width=200, height=100)
                w.overlay_gl_disabled_for_session = True
                def add_anchors():
                    w.camera_motion_keyframes = {1: [(30, 40)], 9: [(42, 58)]}
                    w.invalidate_camera_motion_interpolator()
                    w.set_widget_value_quietly(w.camera_motion_enable_check, True)
                    w.set_widget_value_quietly(w.camera_canvas_expand_check, True)
                if anchors_first:
                    add_anchors()
                w.refresh_bounds()
                w.show_calibration_page(w.scale_tab_widget)
                w.show_frame(3, update_panels=False, frame_override=image)
                w.begin_scale_edit()
                w.add_scale_bar()
                for i,x in enumerate((20,80)):
                    point = w.scale_space_point_from_source(x,30)
                    w.move_scale_point_to(0,i,*point,source_point=(x,30))
                w.write_scale_length_map(w.scale_pending_bars[0], {0: 3})
                from test_geometry_audit import wait_for_scale_result
                self.assertEqual(w.scale_model_combo.currentData(), 'auto')
                self.assertEqual(wait_for_scale_result(w).calibration['type'], 'uniform')
                self.assertTrue(w.apply_scale_edit())
                w.show_frame(4, update_panels=False, frame_override=image)
                w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
                w.marker_table.setCurrentCell(0, w._marker_columns.index('origin'))
                w.set_selected_marker()
                w.handle_canvas_click(70, -15, False, False)
                with patch.object(w, 'confirm_marker_value', side_effect=w.apply_marker_value):
                    w.set_selected_marker()
                self.assertEqual(w.marker_reference_point('hive'), (70, -15, 4))
                self.assertEqual(w.session.scale_calibration['lines'][0]['reference_frame'], 1)
                if not anchors_first:
                    add_anchors()
                w.show_calibration_page(w.scale_tab_widget)
                w.show_frame(9, update_panels=False, frame_override=image)
                expected = w.source_point_to_camera_canvas(70, -15, 4)
                np.testing.assert_allclose(w.canvas.axis_origin_point, expected)
                np.testing.assert_allclose(w.canvas.scale_bar_overlay[0]['points'], [
                    w.source_point_to_camera_canvas(x, 30, 3) for x in (20, 80)])
                w.set_widget_value_quietly(w.camera_canvas_expand_check, False)
                w.show_frame(9, update_panels=False, frame_override=image)
                np.testing.assert_allclose(w.source_point_to_camera_canvas(*w.canvas.axis_origin_point, 9), expected)

    def test_default_boutlist_scoped_save_persists_the_file(self):
        from app.config import resolve_config_path
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            target = Path(folder) / 'chosen.csv'
            target.write_text('trial_id\n001\n', encoding='utf-8')
            w.default_boutlist_edit.setText(str(target))
            w.refresh_settings_dirty_state()
            self.assertIn('Boutlist fields',w.unsaved_settings_groups)
            self.assertFalse(w.sync_fields_dialog.save_btn.isEnabled())
            self.assertFalse(w.review_fields_dialog.save_btn.isEnabled())
            w.save_display_settings(scope='Boutlist fields')
            self.assertEqual(resolve_config_path(w.settings.value('paths/default_boutlist'), target).resolve(), target.resolve())
            self.assertNotIn('Boutlist fields',w.unsaved_settings_groups)

    def test_pending_box_handles_follow_source_to_canvas_mapping(self):
        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder) / 'settings.ini') as w:
            w.canvas.resize(800, 600)
            w.canvas.set_frame_bgr(np.zeros((143, 200, 3), np.uint8))
            matrix = np.array([[1., 0., 0.], [0., 1., 43.], [0., 0., 1.]])
            w.canvas.set_coordinate_transform(matrix)
            w.canvas.set_pending_box(dict(x=60, y=50, w=20, h=10), handles=True)
            pos = w.canvas.video_to_widget_float(*w.canvas.source_to_display_float(50, 45))
            self.assertEqual(w.canvas.hit_pending_handle(pos), 'tl')
            np.testing.assert_allclose(w.canvas.widget_to_source_float(pos), (50, 45), atol=.2)

    def test_expanded_camera_canvas_preserves_all_hud_styles_and_events(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.window(Path(folder)/'settings.ini') as w:
                w.session.set_video_info('sample.mp4',fps=25,total_frames=100,width=200,height=100)
                w.hud_checks['frame'].setChecked(False)
                info=dict(w.session.video_info(),hud=w.hud_settings(),active_events=['Capture'])
                geometry=dict(width=300,height=200,matrices={1:np.eye(3)})
                with patch.object(w,'camera_canvas_geometry',return_value=geometry):
                    result=w.transform_overlay_to_camera_canvas(None,1,[],[],[],None,video_info=info)
                self.assertEqual(result[5]['hud'],info['hud'])
                self.assertEqual(result[5]['active_events'],['Capture'])
                self.assertFalse(result[5]['hud']['frame']['enabled'])
                self.assertEqual((result[5]['width'],result[5]['height']),(300,200))
                self.assertEqual((info['width'],info['height']),(200,100))

    def test_postprocess_leaf_roundtrip_preserves_types_and_pipeline_order(self):
        config = {'preset': 'custom', 'modules': {'enabled': False},
                  'parameters': {'number': .15, 'bins': [8, 8], 'name': '中文, "path"'},
                  'pipeline': {'frame': ['prepare', 'publish']}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            s = QSettings(str(path), QSettings.IniFormat)
            s.setValue('inference/postprocess_config', json.dumps(config))
            self.assertEqual(read_postprocess_settings(s), config)
            write_postprocess_settings(s, config)
            s.sync()
            loaded = QSettings(str(path), QSettings.IniFormat)
            self.assertEqual(read_postprocess_settings(loaded), config)
            self.assertFalse(loaded.contains('inference/postprocess_config'))
            self.assertIn('postprocess/parameters/bins', [key.removeprefix('inference/') for key in loaded.allKeys()])
            # A GUI started before migration may still write the old key.
            newer = {**config, 'preset': 'latest choice'}
            loaded.setValue('inference/postprocess_config', json.dumps(newer))
            self.assertEqual(read_postprocess_settings(loaded), newer)

    def test_transient_values_removed_and_unrelated_preferences_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            s = QSettings(str(Path(folder)/'settings.ini'), QSettings.IniFormat)
            keys = ('inference/lab/interval_cache', 'inference/lab/start', 'inference/lab/end',
                    'export/range_text', 'export/range_start_end', 'save_csv/target_only')
            for key in keys:
                s.setValue(key, 'old video data')
            s.setValue('export/encoder', 'libx264')
            remove_transient_settings(s)
            self.assertFalse(any(s.contains(key) for key in keys))
            self.assertEqual(s.value('export/encoder'), 'libx264')

    def test_hud_template_catalog_enabled_rows_and_settings_roundtrip(self):
        from ui.hud_types import HudTypesDialog
        from rendering.hud_renderer import hud_layout
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as w:
                dialog = HudTypesDialog(w, w.hud_definitions)
                dialog.table.item(0, 0).setCheckState(Qt.Unchecked)
                dialog.add_item()
                i = dialog.table.rowCount()-1
                dialog.table.item(i, 1).setText('Observation')
                dialog.table.item(i, 2).setText('No. {frame}/{total} · {counts}')
                definitions = dialog.definitions()
                key = definitions[-1]['key']
                dialog.table.item(i, 2).setText('{frame.__class__}')
                with self.assertRaises(ValueError):
                    dialog.definitions()
                w.set_hud_definitions(definitions)
                self.assertTrue(w.hud_checks['frame'].isHidden())
                w.hud_controls[key]['font'].setValue(17.)
                w.save_display_settings(scope='HUD')
            with self.window(path) as w:
                self.assertEqual(w.hud_checks[key].text(), 'Observation')
                self.assertEqual(w.hud_controls[key]['font'].value(), 17.)
                blocks = {b['name']: b for b in hud_layout(800, 600, 3, 7, {}, {'bee': 2}, settings=w.hud_settings())}
                self.assertNotIn('frame', blocks)
                self.assertIn('No. 3/7', blocks[key]['texts'][0][2])
                self.assertIn('bee: 2', blocks[key]['texts'][0][2])
                w.set_hud_definitions(definitions[:-1])
                self.assertNotIn(key, w.hud_settings())

    def test_hud_scope_roundtrip_and_mapping_is_not_silently_reintroduced(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            with self.window(path) as w:
                expected_sizes={name:w.hud_settings()[name]['font_size'] for name in ('events','scale')}
                w.settings.remove('boutlist_fields/analysis_end_frame')
                w.hud_checks['counts'].setChecked(False)
                w.hud_controls['frame']['font'].setValue(19)
                w.hud_controls['frame']['outline'].setValue(1.5)
                w.hud_colors['frame'] = QColor(20, 150, 220)
                w.hud_controls['frame']['position'].setText('r, t, 4')
                w.settings_scope_combo.setCurrentText('HUD')
                w.save_display_settings()
                self.assertFalse(w.settings.contains('boutlist_fields/analysis_end_frame'))
                w.settings_scope_combo.setCurrentText('All')
                w.save_display_settings()
                self.assertFalse(w.settings.contains('boutlist_fields/analysis_end_frame'))
                table=w.boutlist_sync_table
                row=next(i for i in range(table.rowCount()) if table.item(i,0).text()=='analysis_end_frame')
                table.item(row,1).setCheckState(Qt.Unchecked)
                table.item(row,2).setText('')
                w.settings_scope_combo.setCurrentText('Boutlist fields')
                w.save_display_settings()
                self.assertEqual(w.settings.value('boutlist_sync/analysis_end_frame/column'), '')
            with self.window(path) as w:
                self.assertEqual(w.hud_settings()['frame']['font_size'], 19)
                self.assertEqual(w.hud_settings()['frame']['color'], (20, 150, 220))
                self.assertEqual(w.hud_settings()['frame']['outline_width'], 1.5)
                self.assertEqual(w.hud_settings()['frame']['position'], 'R, T, 4')
                self.assertEqual(w.hud_settings()['events']['font_size'], expected_sizes['events'])
                self.assertEqual(w.hud_settings()['scale']['font_size'], expected_sizes['scale'])
                self.assertFalse(w.settings.contains('display/hud_font_size'))
                self.assertFalse(w.hud_checks['counts'].isChecked())
                self.assertEqual(next(row for row in w.boutlist_sync_table.definitions() if row['key']=='analysis_end_frame')['column'], '')
                self.assertFalse(w.save_target_only)
                self.assertIsNone(w.export_selection['frame_rect'])

    def test_invalid_hud_position_uses_default_and_invalid_edits_restore_last_valid_value(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            settings = QSettings(str(path), QSettings.IniFormat)
            settings.setValue('display/hud_frame_position', 'Z, B, 0')
            settings.sync()
            with self.window(path) as w:
                field = w.hud_controls['frame']['position']
                self.assertEqual(field.text(), 'L, B, 2')
                field.setText('C, M, 0')
                self.assertEqual(w.hud_settings()['frame']['position'], 'C, M, 0')
                field.setText('invalid')
                field.editingFinished.emit()
                self.assertEqual(field.text(), 'C, M, 0')
                self.assertEqual(field.toolTip(), 'C, M, 0')

    def test_hud_row_controls_do_not_overlap_or_exceed_the_group(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.window(Path(folder)/'settings.ini') as w:
                w.show()
                index = next(i for i in range(w.tabs.count()) if w.tabs.tabText(i) == 'Display')
                w.tabs.setCurrentIndex(index)
                w.tabs.widget(index).ensureWidgetVisible(w.hud_group)
                self.app.processEvents()
                layout = w.hud_group.layout()
                for row in range(1, 7):
                    controls = [layout.itemAtPosition(row, column).widget() for column in range(8)]
                    for left, right in zip(controls, controls[1:]):
                        self.assertLess(left.geometry().right(), right.geometry().left())
                    self.assertLess(controls[-1].geometry().right(), w.hud_group.width())
                    for button in (controls[2], controls[5]):
                        self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text())+4)
