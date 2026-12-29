from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import cv2
import numpy as np
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from media.decoding import resolve_ffmpeg_executable
from rendering.hud_renderer import draw_hud
from rendering.export_annotations import crop_bounds
from rendering.reviewer_render import export_annotated_video
import test_edit_interaction_followup as fixtures


class ExportCropHudTests(unittest.TestCase):
    def test_crop_handle_snap_at_different_zoom_levels(self):
        from PySide6.QtCore import QPointF, QRectF
        from ui.export_crop import begin_crop, drag_crop
        bounds = QRectF(0,0,640,360)
        rect = QRectF(40,50,500,230)
        for scale in (.5,1.,2.):
            drag = begin_crop(rect.topLeft(),rect,bounds,scale)
            near = QPointF(6/scale,4/scale)
            self.assertEqual(drag_crop(drag,near,bounds,scale),(0,0,540,280))
            self.assertEqual(drag_crop(drag,near,bounds,scale,False)[:2],(6/scale,4/scale))
            drag = begin_crop(rect.center(),rect,bounds,scale)
            end = rect.center()+QPointF(100-5/scale,80-4/scale)
            self.assertEqual(drag_crop(drag,end,bounds,scale),(140,130,500,230))

    def test_select_area_drags_to_canvas_edge(self):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import QPoint
        w,canvas = self.w,self.w.canvas
        w.session.width,w.session.height = 800,400
        canvas.resize(800,400)
        canvas.set_image(QImage(800,400,QImage.Format.Format_RGB32))
        w.open_export_settings_dialog()
        dialog = w.export_settings_dialog
        try:
            dialog.set_crop_rect((80,60,240,160))
            dialog.crop_pick_btn.setChecked(True)
            start = canvas.video_to_widget_float(80,60,output=True)
            near = canvas.video_to_widget_float(0,0,output=True)+QPoint(4,4)
            QTest.mousePress(canvas,Qt.LeftButton,pos=start)
            QTest.mouseRelease(canvas,Qt.LeftButton,pos=near)
            self.assertEqual(w.export_selection['frame_rect'],(0,0,320,220))
        finally:
            dialog.reject()

    def test_cpu_export_prepares_only_selected_frames_and_retains_subpixels(self):
        from rendering.reviewer_render import dataframe_to_frame_details

        rows = pd.DataFrame(dict(frame=[1, 2, 3, 4], x=[20.1, 21.2, 22.3, 23.4],
                                 y=[31.7, 30.4, 32.1, 33.6], track_id=[1, 1, 1, 1]))
        details = dataframe_to_frame_details(rows, frame_ranges=[(1, 1), (3, 4)])
        self.assertEqual(list(details), [1, 3, 4])
        self.assertEqual((details[3]['data'][0]['x'], details[3]['data'][0]['y']), (22.3, 32.1))

    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def test_file_hud_uses_output_pixels_and_drag_is_export_only(self):
        from PySide6.QtTest import QTest
        from rendering.hud_renderer import hud_layout
        w, canvas = self.w, self.w.canvas
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        w.export_selection['frame_rect'] = (100, 50, 640, 360)
        for key, check in w.hud_checks.items():
            check.setChecked(key == 'frame')
        canvas.resize(800, 600)
        canvas.set_image(QImage(1600, 900, QImage.Format.Format_RGB32))
        canvas.set_overlay([], video_info={'hud': w.hud_settings()})
        controller = w.export_crop_controller
        def drawn_rect():
            layer = QImage(800, 600, QImage.Format.Format_ARGB32_Premultiplied)
            layer.fill(Qt.transparent)
            painter = QPainter(layer)
            try:
                canvas.draw_fixed_hud(painter)
            finally:
                painter.end()
            return controller.hud_rects['frame']
        initial = drawn_rect()
        self.assertAlmostEqual(initial.left(), 112.)
        self.assertAlmostEqual(initial.bottom(), 398.)
        start = canvas.video_to_widget_float(initial.center().x(), initial.center().y(), output=True)
        end = start + type(start)(30, -20)
        QTest.mousePress(canvas, Qt.LeftButton, pos=start)
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(canvas, Qt.LeftButton, pos=end)
        after = drawn_rect()
        self.assertAlmostEqual(after.left()-initial.left(), 60, delta=1)
        self.assertAlmostEqual(after.top()-initial.top(), -40, delta=1)
        self.assertNotIn('export_position', w.hud_settings()['frame'])
        export = w.export_display_options()['hud']
        block = hud_layout(640, 360, canvas.overlay_frame_id, canvas.overlay_total_frames, {}, {}, settings=export)[0]
        self.assertEqual(after, block['rect'].translated(100, 50))
        canvas.zoom = 2.
        self.assertEqual(after, drawn_rect())
        w.reset_hud_positions()
        self.assertEqual(initial, drawn_rect())

    def test_file_hud_matches_export_pixels_after_crop(self):
        from rendering.export_annotations import finish_export_frame, image_for_frame
        w, canvas = self.w, self.w.canvas
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        bounds = w.export_selection['frame_rect'] = (60, 26, 600, 320)
        w.export_hud_positions = {'frame': [.26, .4]}
        for key, check in w.hud_checks.items():
            check.setChecked(key == 'frame')
        canvas.resize(800, 440)
        canvas.set_image(QImage(800, 440, QImage.Format.Format_RGB32))
        canvas.set_overlay([], frame_id=3, total_frames=30, video_info={'hud': w.hud_settings()})
        data = np.zeros((440, 800, 3), np.uint8)
        image = image_for_frame(data)
        painter = QPainter(image)
        try:
            canvas.draw_fixed_hud(painter)
        finally:
            painter.end()
        actual = finish_export_frame(np.zeros_like(data), 3, dict(total_frames=30), {},
                                     dict(hud=w.hud_settings(export=True)), bounds, None)
        self.assertGreater(actual.sum(), 0)
        np.testing.assert_array_equal(actual, data[26:346, 60:660])

    def test_file_overlays_use_one_output_pixel_for_geometry_grid_and_labels(self):
        w, canvas = self.w, self.w.canvas
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        canvas.resize(400, 300)
        canvas.set_image(QImage(800, 400, QImage.Format.Format_RGB32))
        w.export_selection['frame_rect'] = (12, 8, 600, 350)
        canvas.set_overlay([], video_info={})
        layer = QImage(400, 300, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(layer)
        records = []
        def sample(painter):
            records.append((canvas.display_scale(), painter.transform().m11(),
                            canvas.video_to_widget_float(50, 70).toTuple()))
        try:
            with patch.object(canvas, 'draw_vector_boxes', side_effect=sample), patch.object(
                    canvas, 'draw_metric_grid_overlay', side_effect=sample):
                for zoom in (1., 3.):
                    canvas.zoom = zoom
                    canvas._update_rects()
                    before = canvas._draw_rect
                    canvas.draw_export_preview(painter, False)
                    self.assertEqual(canvas._draw_rect, before)
                    self.assertTrue(painter.transform().isIdentity())
        finally:
            painter.end()
        self.assertEqual(records, [(1., .5, (50,70))]*2 + [(1., 1.5, (50,70))]*2)

    def test_file_packet_omits_selection_without_clearing_the_review_selection(self):
        from rendering.overlay_data_store import FLAG_SELECTED, OverlayStyle
        w = self.w
        item = dict(frame=1, track_id=1, x=150, y=76, w=64, h=40, detected=1,
                    _review_uid='row', **{'class': 'bee'})
        def selected():
            packet = w.build_overlay_packet(1, generation=3, style=OverlayStyle(), trails=[],
                trail_config=None, manual_points=[], dynamic_items=[item], use_snapshot=False,
                selected_uids={'row'}, image_size=(800, 440))
            return bool(packet.flags[0] & FLAG_SELECTED)
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        self.assertTrue(selected())
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        self.assertFalse(selected())
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        self.assertTrue(selected())

    def test_file_box_width_matches_export_and_ignores_review_selection(self):
        from rendering.qt_export_renderer import OffscreenQtCompositor, image_for_frame
        from rendering.gl_export_renderer import OffscreenFrameRequest
        from rendering.overlay_data_store import OverlayDataStore, OverlayStyle
        w, canvas = self.w, self.w.canvas
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        canvas.resize(800, 440)
        canvas.set_image(QImage(800, 440, QImage.Format.Format_RGB32))
        item = dict(frame=1, track_id=1, x=150, y=76, w=64, h=40, detected=1,
                    _review_uid='row', **{'class': 'bee'})
        canvas.set_overlay([item], show_ids=False, selected_uids={'row'}, box_thickness=2)
        preview = np.zeros((440, 800, 3), np.uint8)
        image = image_for_frame(preview)
        painter = QPainter(image)
        try:
            canvas._update_rects()
            canvas.draw_export_preview(painter, False)
        finally:
            painter.end()
        packet = OverlayDataStore().build_packet(1, generation=1, image_size=(800, 440),
            style=OverlayStyle(show_ids=False, box_width=2), dynamic_items=[item], use_snapshot=False)
        req = OffscreenFrameRequest(1, np.zeros_like(preview), packet)
        output = OffscreenQtCompositor((800, 440)).render_batch([req])[0][1]
        self.assertGreater(output.max(), 0)
        np.testing.assert_array_equal(preview.any(axis=2), output.any(axis=2))

    def test_file_description_scroll_and_copy(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest
        from unittest.mock import Mock
        w = self.w
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        label = w.file_video_info_label
        label.setText('Clip ' * 600)
        event = Mock()
        event.pixelDelta.return_value = QPoint()
        event.angleDelta.return_value = QPoint(0, -120)
        label.wheelEvent(event)
        self.assertEqual(label.x(), -60)
        label.setFocus()
        label.setSelection(0, 4)
        QTest.keyClick(label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(QApplication.clipboard().text(), 'Clip')

    def test_settings_are_nonmodal_reused_and_cancel_restores_saved_preview(self):
        w = self.w
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        with patch.object(w, '_start_video_export') as launch:
            w.open_export_settings_dialog()
            dialog = w.export_settings_dialog
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.NonModal)
            self.assertTrue(dialog.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
            w.open_export_settings_dialog()
            self.assertIs(w.export_settings_dialog, dialog)
            dialog.range_edit.setText('3-9')
            dialog.set_crop_rect((10, 10, 100, 60))
            self.assertEqual(w.export_selection['frame_rect'], (10, 10, 100, 60))
            self.assertIn(([(3, 9)], (255, 40, 40), 20), w.slider.extra_bands)
            dialog.reject()
            self.assertIsNone(w.export_selection['frame_rect'])
            self.assertEqual(w.export_selection['range_text'], '')
            launch.assert_not_called()

    def test_video_export_includes_frames_before_first_annotation(self):
        w = self.w
        with patch.object(type(w.session), "min_frame", 6), patch.object(type(w.session), "max_frame", 12):
            self.assertEqual(w.video_export_ranges("1-3"), [(1, 3)])
            self.assertEqual(w.video_export_ranges("3-8"), [(3, 8)])
            self.assertEqual(w.video_export_ranges(""), [(1, 12)])
            self.assertEqual(w.session.make_ranges("3-8"), [(6, 8)])

    def test_accept_keeps_video_ranges_in_memory_only(self):
        w = self.w
        w.open_export_settings_dialog()
        dialog = w.export_settings_dialog
        dialog.range_edit.setText('2-7')
        dialog.set_crop_rect((10, 10, 99, 59))
        dialog.save_btn.click()
        dialog.reject()
        self.assertIsNone(w.export_settings_dialog)
        self.assertEqual(w.export_selection['frame_rect'], (10, 10, 99, 59))
        self.assertFalse(w.settings.contains('export/range_text'))
        self.assertFalse(w.settings.contains('export/frame_rect'))
        w.reset_export_selection()
        self.assertEqual(w.export_selection['range_text'], '')
        self.assertFalse(any(color == (255, 40, 40) for _, color, _ in w.slider.extra_bands))

    def test_gui_export_renderer_follows_global_renderer(self):
        w = self.w
        with patch.object(w, 'export_metric_grid', return_value=None):
            for text, expected in (('Qt raster', 'Qt raster'), ('OpenGL', 'OpenGL'), ('Auto', 'Auto')):
                w.set_widget_value_quietly(w.overlay_preview_backend_combo, text)
                self.assertEqual(w.export_display_options()['overlay_export_backend'], expected)

    def test_full_picture_remains_automatic_when_canvas_dimensions_change(self):
        w = self.w
        w.open_export_settings_dialog()
        w.session.width, w.session.height = 400, 200
        w.export_settings_dialog.save_btn.click()
        w.export_settings_dialog.reject()
        self.assertIsNone(w.export_selection['frame_rect'])
        self.assertEqual(w.export_canvas_size(), (400, 200))
        self.assertIsNone(w.export_selection['frame_rect'])

    def test_export_button_reuses_confirmation_without_starting_export(self):
        w = self.w
        with patch.object(w, '_start_video_export') as launch, patch.object(w, 'defer_until_picture_index', return_value=False):
            w.export_btn.click()
            dialog = w.export_settings_dialog
            self.assertIsNotNone(dialog)
            w.export_btn.click()
            self.assertIs(w.export_settings_dialog, dialog)
            self.assertEqual(dialog.buttons.buttons()[0].text(), 'Export')
            launch.assert_not_called()
            dialog.reject()

    def test_only_explicit_save_updates_export_defaults(self):
        from rendering.reviewer_render import ffmpeg_quality_args
        w = self.w
        w.session.width, w.session.height = 220, 160
        w.settings.setValue('export/quality', '26')
        w.export_btn.click()
        dlg = w.export_settings_dialog
        dlg.encoder_combo.setCurrentText('libx264')
        dlg.quality_spin.setValue(19.75)
        dlg.set_crop_rect((12, 12, 60, 94))
        self.assertEqual(dlg.values()['quality'], 19.75)
        dlg.save_btn.click()
        self.assertEqual(float(w.settings.value('export/quality')), 19.75)
        dlg.quality_spin.setValue(21.25)
        dlg.set_crop_rect((5, 5, 80, 70))
        with patch.object(w, '_start_video_export') as launch:
            dlg.accept()
            QApplication.processEvents()
            launch.assert_called_once()
        self.assertEqual(w._export_request['quality'], 21.25)
        self.assertEqual(w._export_request['frame_rect'], (5, 5, 80, 70))
        w.open_export_settings_dialog()
        self.assertEqual(w.export_settings_dialog.values()['quality'], 19.75)
        self.assertEqual(w.export_settings_dialog.values()['frame_rect'], (12, 12, 60, 94))
        w.export_settings_dialog.reject()
        self.assertEqual(ffmpeg_quality_args('libx264', 19.75), ['-crf', '19.75'])
        self.assertEqual(ffmpeg_quality_args('libx265', 0), ['-crf', '0'])
        self.assertIn('21.25', ffmpeg_quality_args('hevc_nvenc', 21.25))
        with self.assertRaises(ValueError):
            ffmpeg_quality_args('h264_qsv', 19.5)

    def test_hud_types_colors_and_outlines_are_shared(self):
        image = QImage(400, 240, QImage.Format.Format_RGB32)
        painter = QPainter(image)
        try:
            with patch('rendering.hud_renderer.draw_text') as text:
                draw_hud(painter, 400, 240, 5, 20, {'capture_frame': 5}, {'bee': 2, 'hornet': 1},
                    settings=dict(frame=False, counts=False, scale=False, camera=False,
                                  events=dict(font_size=13, color=(10, 200, 30), outline_width=0)))
            self.assertEqual(text.call_count, 1)
            self.assertEqual(text.call_args.args[3], 'Capture')
            self.assertEqual(text.call_args.kwargs['color'], (10, 200, 30))
            self.assertEqual(text.call_args.kwargs['outline_width'], 0)
        finally:
            painter.end()

    def test_real_qt_export_avoids_gl_and_exports_grid_crop_and_geometry_with_batch_one(self):
        ffmpeg = resolve_ffmpeg_executable('ffmpeg')
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder)/'source.avi', Path(folder)/'output.mp4'
            writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*'FFV1'), 25, (160, 120))
            if not writer.isOpened():
                self.skipTest('FFV1 unavailable')
            for _ in range(2):
                writer.write(np.zeros((120, 160, 3), np.uint8))
            writer.release()
            df = pd.DataFrame([dict(frame=f, track_id=1, x=40, y=40, w=20, h=20,
                                    detected=1, confidence=1, **{'class': 'bee'}) for f in (1, 2)])
            options = dict(overlay_export_backend='Qt raster', overlay_export_batch=1,
                           show_ids=False, show_hud=False, frame_rect=(20, 20, 100, 80),
                           metric_grid=dict(lines=[[(20, 70), (120, 70)]], space='source', matrices={},
                               style=dict(color=(255, 255, 255), alpha=255, width=2,
                                          outline_width=0, style='solid')))
            with patch('rendering.reviewer_render.OffscreenGlCompositor', side_effect=AssertionError('GL was used')):
                export_annotated_video(source, df, dict(width=160, height=120, fps=25, total_frames=2),
                                       target, ffmpeg_path=ffmpeg, encoder='libx264', preset='ultrafast',
                                       quality=0, display_options=options)
            capture = cv2.VideoCapture(str(target))
            ok, frame = capture.read()
            capture.release()
            self.assertTrue(ok)
            self.assertEqual(frame.shape, (80, 100, 3))
            self.assertGreater(frame[50, 50].min(), 200, 'Metric grid missing')
            self.assertGreater(frame[10, 20].max(), 100, 'Annotation box missing')
            self.assertLess(frame[30, 70].max(), 20)

    def test_fixed_canvas_portrait_crop_preserves_square_pixels(self):
        ffmpeg = resolve_ffmpeg_executable('ffmpeg')
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder)/'source.avi', Path(folder)/'output.mp4'
            writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*'FFV1'), 25, (160, 120))
            if not writer.isOpened():
                self.skipTest('FFV1 unavailable')
            image = np.zeros((120, 160, 3), np.uint8)
            cv2.circle(image, (75, 55), 15, (0, 255, 0), -1)
            for _ in range(2):
                writer.write(image)
            writer.release()
            df = pd.DataFrame([dict(frame=f, track_id=1, x=5, y=5, w=2, h=2,
                                    detected=1, confidence=1, **{'class': 'bee'}) for f in (1, 2)])
            matrix = np.array([[1., 0., 15.], [0., 1., 10.], [0., 0., 1.]])
            options = dict(overlay_export_backend='Qt raster', show_ids=False, show_hud=False,
                           expanded_camera_canvas=True, frame_rect=(55, 15, 70, 100),
                           expanded_canvas_geometry=dict(width=210, height=150, matrices={1: matrix, 2: matrix}))
            export_annotated_video(source, df, dict(width=160, height=120, fps=25, total_frames=2),
                                   target, ffmpeg_path=ffmpeg, encoder='libx264', preset='ultrafast',
                                   quality=18.5, display_options=options)
            capture = cv2.VideoCapture(str(target))
            try:
                ok, frame = capture.read()
                self.assertTrue(ok)
                self.assertEqual(frame.shape, (100, 70, 3))
                self.assertEqual((capture.get(cv2.CAP_PROP_SAR_NUM), capture.get(cv2.CAP_PROP_SAR_DEN)), (1, 1))
                ys, xs = np.where(frame[:, :, 1] > 128)
                np.testing.assert_allclose([xs.mean(), ys.mean()], [35, 50], atol=1)
                self.assertLessEqual(abs(int(np.ptp(xs)) - int(np.ptp(ys))), 1)
            finally:
                capture.release()

    def test_export_speed_uses_picture_times_for_disjoint_ranges(self):
        from media.video_frame_reader import OrdinalVideoCapture
        from media.video_pts_index import VideoPtsIndex

        ffmpeg = resolve_ffmpeg_executable('ffmpeg')
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / 'source.avi', Path(folder) / 'output.mp4'
            writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*'FFV1'), 50, (160, 120))
            if not writer.isOpened():
                self.skipTest('FFV1 unavailable')
            for _ in range(8):
                writer.write(np.zeros((120, 160, 3), np.uint8))
            writer.release()

            # A stream reporting 50 fps can contain one decoded picture every 40 ms.
            index = VideoPtsIndex(str(source), tuple(i / 25 for i in range(8)), 50, True)

            def install_index(capture):
                capture.index = index
                capture.index_checked = True

            with patch.object(OrdinalVideoCapture, '_index', install_index):
                export_annotated_video(source, self.w.session.working_df, dict(fps=50), target,
                                       ffmpeg_path=ffmpeg, preset='ultrafast', playback_speed=1.5,
                                       display_options={'overlay_export_backend': 'Qt raster', 'show_hud': False},
                                       frame_ranges=[(2, 3), (7, 8)])
            capture = cv2.VideoCapture(str(target))
            try:
                self.assertEqual(capture.get(cv2.CAP_PROP_FRAME_COUNT), 4)
                self.assertAlmostEqual(capture.get(cv2.CAP_PROP_FPS), 37.5)
            finally:
                capture.release()

    def test_crop_rejects_outside_or_empty_regions(self):
        for rect in ((-1, 0, 20, 20), (0, 0, 201, 10), (0, 0, 0, 10)):
            with self.assertRaises(ValueError):
                crop_bounds(rect, 200, 100)
        self.assertEqual(crop_bounds(None, 200, 100), (0, 0, 200, 100))

    def test_annotation_only_export_has_geometry_on_black_canvas(self):
        ffmpeg = resolve_ffmpeg_executable('ffmpeg')
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'annotations.mp4'
            df = pd.DataFrame([dict(frame=3, track_id=1, x=40, y=40, w=20, h=20,
                                    detected=1, confidence=1, **{'class': 'bee'})])
            options = dict(overlay_export_backend='Qt raster', overlay_export_batch=1, show_ids=False,
                           frame_rect=(20, 20, 100, 80), hud={'frame': False, 'counts': False})
            with patch('rendering.reviewer_render.OrdinalVideoCapture', side_effect=AssertionError('decoder opened')):
                export_annotated_video(None, df, dict(width=160, height=120, fps=20, total_frames=4),
                                       target, ffmpeg_path=ffmpeg, encoder='libx264', preset='ultrafast',
                                       quality=0, display_options=options, frame_ranges=[(3, 4)])
            cap = cv2.VideoCapture(str(target))
            try:
                self.assertEqual(cap.get(cv2.CAP_PROP_FRAME_COUNT), 2)
                self.assertEqual(cap.get(cv2.CAP_PROP_FPS), 20)
                ok, frame = cap.read()
                self.assertTrue(ok)
                self.assertEqual(frame.shape, (80, 100, 3))
                self.assertGreater(frame[10, 20].max(), 100)
                self.assertEqual(frame[30, 70].max(), 0)
            finally:
                cap.release()

    def test_export_metric_grid_supports_fixed_scale_without_video(self):
        w = self.w
        w.session.video_path = None
        w.session.width, w.session.height = 0, 0
        w.session.scale_calibration = 12.0
        w.metric_grid_check.setChecked(True)
        from PySide6.QtCore import QRectF
        from rendering.metric_grid import MetricGridPathCache
        grid = w.export_metric_grid()
        width, height = w.session.annotation_view_size()
        path = MetricGridPathCache().path(grid, QRectF(0, 0, width, height), grid['transform'])
        self.assertGreater(len(path.toSubpathPolygons()), 1)

    def test_export_grid_and_axes_follow_the_same_camera_transform(self):
        from rendering.export_annotations import finish_export_frame

        scene = {
            'signature': (5., (50., 40.), 5., 33), 'calibration': 5., 'origin': (50., 40.),
            'spacing': 5., 'samples': 33, 'transform': np.eye(3),
            'reference_to_motion': np.eye(3),
            'style': {'color': (255, 0, 0), 'alpha': 255, 'width': 2., 'style': 'solid', 'outline_width': 0.},
        }
        options = {'metric_grid': scene, 'metric_axes': scene, 'show_hud': False,
                   'axis_settings': {'color': (0, 255, 0), 'width': 2, 'alpha': 255, 'outline_width': 0}}
        # Rotation and translation move the original X axis to x=80 and
        # the original Y axis to y=60. The adjacent grid lines move with them.
        details = {'camera_motion': {'active': True, 'homography': [[0, -1, 120], [1, 0, 10], [0, 0, 1]]}}
        before = finish_export_frame(np.zeros((100, 120, 3), dtype=np.uint8), 1, {}, {}, options, (0, 0, 120, 100), None)
        after = finish_export_frame(np.zeros_like(before), 2, {}, details, options, (0, 0, 120, 100), None)
        self.assertGreater(int(before[9, 50, 1]), 200)
        self.assertGreater(int(after[9, 80, 1]), 200)
        self.assertGreater(int(before[9, 75, 2]), 200)
        self.assertGreater(int(after[9, 105, 2]), 200)
        scene['reference_to_motion'] = None
        fixed = finish_export_frame(np.zeros_like(before), 3, {}, details, options, (0, 0, 120, 100), None)
        np.testing.assert_array_equal(before, fixed)

    def test_custom_hud_position_and_font_export_with_odd_crop(self):
        ffmpeg = resolve_ffmpeg_executable('ffmpeg')
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder)/'source.avi', Path(folder)/'hud.mp4'
            writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*'FFV1'), 25, (160, 120))
            if not writer.isOpened():
                self.skipTest('FFV1 unavailable')
            for _ in range(2):
                writer.write(np.zeros((120, 160, 3), np.uint8))
            writer.release()
            df = pd.DataFrame([dict(frame=f, track_id=1, x=50, y=90, w=10, h=10,
                                    detected=1, confidence=1, **{'class': 'bee'}) for f in (1, 2)])
            options = dict(overlay_export_backend='Qt raster', overlay_export_batch=1,
                           show_ids=False, frame_rect=(20, 20, 99, 59), hud=dict(
                               frame=dict(font_size=10, color=(255, 0, 0), outline_width=0, position='L, T, 1'),
                               scale=False, counts=False, events=False, camera=False))
            warnings = []
            with patch('rendering.reviewer_render._probe_nvenc', return_value=None):
                export_annotated_video(source, df, dict(width=160, height=120, fps=25, total_frames=2),
                                       target, ffmpeg_path=ffmpeg, encoder='h264_nvenc', preset='p1',
                                       quality=0, display_options=options, warning_callback=warnings.append)
            self.assertIn('NVENC unavailable. Export is using libx264.', warnings)
            capture = cv2.VideoCapture(str(target))
            ok, frame = capture.read()
            capture.release()
            self.assertTrue(ok)
            self.assertEqual(frame.shape, (60, 100, 3))
            red = (frame[:, :, 2] > 100) & (frame[:, :, 2] > frame[:, :, 1].astype(float)*2)
            rows, columns = np.where(red)
            self.assertGreater(len(rows), 10)
            self.assertLess(rows.max(), 32)
            self.assertGreaterEqual(rows.min(), 10)
            self.assertGreaterEqual(columns.min(), 10)
            self.assertLess(frame[-1, -1].max(), 10)

    def test_qt_manual_markers_keep_plus_cross_and_triangle_shapes(self):
        from dataclasses import replace
        from rendering.overlay_data_store import OverlayDataStore, OverlayStyle
        from rendering.gl_export_renderer import OffscreenFrameRequest
        from rendering.qt_export_renderer import OffscreenQtCompositor
        packet = OverlayDataStore().build_packet(1, generation=1, image_size=(100, 60),
            style=OverlayStyle(), dynamic_items=[], use_snapshot=False, cache_token=(0,))
        packet = replace(packet, manual_points=np.array([[20, 30], [50, 30], [80, 30]], np.float32),
            manual_sizes=np.full(3, 16, np.float32), manual_colors=np.array([[255, 0, 0, 255]]*3, np.uint8),
            manual_shapes=np.array([0, 1, 2], np.uint8), manual_flags=np.zeros(3, np.uint16), text=())
        compositor = OffscreenQtCompositor((100, 60))
        _, frame = compositor.render_batch([OffscreenFrameRequest(1, np.full((60, 100, 3), 80, np.uint8), packet)])[0]
        self.assertGreater(frame[30, 25, 2], 150)
        self.assertTrue(np.all(frame[35, 25] == 80))
        self.assertGreater(frame[35, 55, 2], 150)
        self.assertTrue(np.all(frame[30, 55] == 80))
        self.assertGreater(frame[29, 80, 2], 150)
        self.assertTrue(np.all(frame[22, 72] == 80))
