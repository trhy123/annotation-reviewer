import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from rendering.overlay_data_store import OverlayDataStore, OverlayStyle
from rendering import reviewer_render as render
from ui.video_canvas import ZoomVideoCanvas


class FrameMarkerHudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.info = dict(total_frames=20, width=400, height=240,
                         analysis_start_frame=5, analysis_end_frame=10, capture_frame=7)

    def test_point_labels_only_appear_on_the_configured_frames(self):
        for frame, labels in ((4, []), (5, ['Start']), (6, []), (7, ['Capture']),
                              (8, []), (10, ['End']), (11, [])):
            self.assertEqual(render.frame_marker_labels(frame, self.info), labels)
        self.assertEqual(render.frame_marker_labels(1, {}), [])
        self.assertEqual(render.frame_marker_labels(0, dict(capture_frame=0)), [])
        self.assertEqual(render.frame_marker_labels(5, dict(capture_frame=float('nan'))), [])

    def coincident_info(self):
        return dict(self.info, analysis_end_frame=5, capture_frame=5,
                    info_events=[dict(type='bee_slip', start=4, end=6)])

    def test_raster_hud_combines_coincident_markers_with_events_in_existing_style(self):
        frame = np.zeros((240, 400, 3), np.uint8)
        with patch.object(render, '_put_text_alpha_outline') as draw:
            render._draw_display_hud(frame, 5, {}, self.coincident_info())
        label = draw.call_args_list[0]
        self.assertEqual(label.args[1:3], ('Start, End, Capture, bee slip', (12, 162)))
        self.assertEqual(label.args[4:7], (0.72, (255, 255, 255), 2))

    def test_legacy_render_hud_uses_same_point_labels(self):
        frame = np.zeros((240, 400, 3), np.uint8)
        with patch.object(render, '_put_text_alpha_outline') as draw:
            render.render_annotated_frame(frame, 5, {}, self.coincident_info(), use_grid=False,
                show_analysis_text=False, show_counts=False, show_scale=False, show_motion_indicator=False)
        labels = [call for call in draw.call_args_list if call.args[1] == 'Start, End, Capture, bee slip']
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[0].args[2], (45, 142))

    def test_gl_export_packet_uses_same_hud_and_respects_disable(self):
        packet = OverlayDataStore().build_packet(5, generation=1, image_size=(400, 240),
            style=OverlayStyle(), dynamic_items=[], use_snapshot=False, cache_token=(0,))
        augmented = render._augment_gl_export_packet(packet, 5, {}, self.coincident_info(),
                                                     {'show_hud': True}, (400, 240))
        label = next(item for item in augmented.text if item.text == 'Start, End, Capture, bee slip')
        self.assertEqual((label.x, label.y, label.size), (12., 162., 15.))
        self.assertTrue(label.screen_space)
        hidden = render._augment_gl_export_packet(packet, 5, {}, self.coincident_info(),
                                                  {'show_hud': False}, (400, 240))
        self.assertFalse(any('Start' in item.text for item in hidden.text))

    def test_canvas_hud_reuses_event_line_without_duplicate_markers(self):
        canvas = ZoomVideoCanvas()
        canvas.set_image(QImage(400, 240, QImage.Format.Format_RGB32))
        canvas.overlay_frame_id = 5
        canvas.overlay_total_frames = 20
        canvas.overlay_video_info = dict(self.coincident_info(), active_events=['bee slip', 'Capture'])
        canvas.overlay_class_counts = (0, 0)
        target = QImage(400, 240, QImage.Format.Format_RGB32)
        painter = QPainter(target)
        try:
            with patch('rendering.hud_renderer.draw_text') as draw:
                canvas.draw_fixed_hud(painter)
            label = next(call for call in draw.call_args_list if call.args[3] == 'Start, End, Capture, bee slip')
            self.assertEqual(label.args[3], 'Start, End, Capture, bee slip')
            self.assertEqual(label.kwargs['size'], 17)
        finally:
            painter.end()
            canvas.close()


if __name__ == '__main__':
    unittest.main()
