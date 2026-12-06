import unittest
from unittest.mock import patch

from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication
from rendering.hud_renderer import draw_hud, hud_layout, parse_hud_position


class HudLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def layout(self, settings):
        return {block['name']: block for block in hud_layout(1400, 800, 5, 20,
                {'capture_frame': 5, 'scale': 20}, {'bee': 2, 'hornet': 1}, settings=settings)}

    def test_default_fonts_restore_events_and_camera_indicator_sizes(self):
        timestamps = tuple(4 + i*.04 + (.2 if i >= 4 else 0.) for i in range(20))
        info = {'capture_frame': 5, 'scale': 20, 'fps': 25, 'frame_pts': timestamps}
        blocks = hud_layout(1400, 800, 5, 20, info, {'bee': 2, 'hornet': 1},
                            {'active': True, 'dx': 2, 'dy': 1, 'keyframe_label': 'Anchor'},
                            settings={'time': True})
        texts = {text[2]: text[3] for block in blocks for text in block['texts']}
        self.assertEqual(texts['Frame 5/20'], 25)
        self.assertEqual(texts['Time 00:00.360/00:01.000'], 25)
        by_name = {block['name']: block for block in blocks}
        self.assertEqual(by_name['time']['style']['position'], 'L, B, 3')
        self.assertEqual(by_name['events']['style']['position'], 'L, B, 4')
        self.assertLess(by_name['time']['rect'].bottom(), by_name['frame']['rect'].top())
        self.assertNotIn('time', {block['name'] for block in hud_layout(1400, 800, 5, 20, info, {})})
        self.assertEqual(texts['Capture'], 17)
        self.assertEqual(texts['Anchor'], 25)
        self.assertEqual(texts['Cam'], 10)
        self.assertEqual(texts['bee: 2    hornet: 1'], 25)

    def test_scale_bar_uses_the_same_outline_thickness_and_color_as_its_text(self):
        from unittest.mock import Mock
        for stroke in (0,1,3.5,6):
            painter = Mock()
            with patch('rendering.hud_renderer.draw_text') as text:
                draw_hud(painter,800,400,1,10,{'scale':20},{},settings=dict(
                    frame=False,counts=False,camera=False,events=False,
                    scale=dict(outline_width=stroke,outline_color=(90,30,10),color=(30,180,200))))
            self.assertEqual(text.call_args.kwargs['outline_width'],stroke)
            pens = [call.args[0] for call in painter.setPen.call_args_list]
            self.assertEqual([pen.widthF() for pen in pens],([2+stroke] if stroke else [])+[2])
            self.assertEqual(pens[-1].color().getRgb()[:3],(30,180,200))
            if stroke:self.assertEqual(pens[0].color().getRgb()[:3],(90,30,10))

    def test_cropped_export_reserves_the_measured_scale_label(self):
        blocks = hud_layout(512, 384, 2, 10000, dict(scale=22, width=512, height=384),
                            {'bee': 27, 'hornet': 3}, settings={'scale': True})
        blocks = {b['name']: b for b in blocks}
        bar = blocks['scale']['rect']
        for name in ('counts', 'frame'):
            self.assertFalse(bar.adjusted(-4, -4, 4, 4).intersects(blocks[name]['rect']))
        self.assertFalse(blocks['counts']['rect'].intersects(blocks['frame']['rect']))

    def test_edge_of_expanded_camera_crop_keeps_units_and_measured_endpoints(self):
        from rendering.hud_renderer import viewport_scale_bar

        content = [(286, 0), (512, 0), (512, 384), (286, 384)]
        info = dict(scale=50, width=512, height=384, scale_content=content)
        start, end, cm = viewport_scale_bar(50, (0, 0, 512, 384), 1, content=content)
        blocks = hud_layout(512, 384, 1202, 1717, info, {'bee': 0, 'hornet': 1})
        scale = next(block for block in blocks if block['name'] == 'scale')
        self.assertEqual(scale['texts'][0][2], f'{cm:g} cm')
        self.assertGreaterEqual(scale['rect'].left(), 0)
        self.assertLessEqual(scale['rect'].right(), 512)
        for offset, expected in zip(scale['bar'], (start, end)):
            point = scale['rect'].topLeft() + offset
            self.assertAlmostEqual(point.x(), expected[0])
            self.assertAlmostEqual(point.y(), expected[1])

    def test_top_and_bottom_priorities_have_no_overlap(self):
        for vertical in ('T', 'B'):
            blocks = self.layout(dict(scale=False, camera=False,
                frame={'position': f'L, {vertical}, 1'}, counts={'position': f'L, {vertical}, 2'},
                events={'position': f'L, {vertical}, 3'}))
            first, second, third = [blocks[key]['rect'] for key in ('frame', 'counts', 'events')]
            self.assertFalse(first.intersects(second))
            self.assertFalse(second.intersects(third))
            self.assertEqual(first.left(), 12)
            if vertical == 'T':
                self.assertLess(first.top(), second.top())
                self.assertLess(second.top(), third.top())
            else:
                self.assertGreater(first.bottom(), second.bottom())
                self.assertGreater(second.bottom(), third.bottom())

    def test_middle_priority_starts_at_center_and_others_expand_outward(self):
        blocks = self.layout(dict(scale=False, camera=False,
            frame={'position': 'C, M, 1'}, counts={'position': 'C, M, 2'},
            events={'position': 'C, M, 3'}))
        first = blocks['frame']['rect']
        self.assertEqual((first.center().x(), first.center().y()), (700, 400))
        for name in ('counts', 'events'):
            self.assertEqual(blocks[name]['rect'].center().x(), 700)
            self.assertFalse(first.intersects(blocks[name]['rect']))
        self.assertFalse(blocks['counts']['rect'].intersects(blocks['events']['rect']))

    def test_independent_styles_reach_the_shared_renderer(self):
        image = QImage(1400, 800, QImage.Format.Format_RGB32)
        painter = QPainter(image)
        try:
            with patch('rendering.hud_renderer.draw_text') as draw:
                draw_hud(painter, 1400, 800, 5, 20, {}, {'bee': 2, 'hornet': 1}, settings=dict(
                    frame={'font_size': 12, 'color': (200, 30, 20), 'outline_width': 0, 'position': 'L, T, 1'},
                    counts={'font_size': 23, 'color': (10, 180, 70), 'outline_width': 3},
                    scale=False, camera=False, events=False))
            calls = {call.args[3]: call for call in draw.call_args_list}
            self.assertEqual(calls['Frame 5/20'].kwargs['size'], 12)
            self.assertEqual(calls['Frame 5/20'].kwargs['color'], (200, 30, 20))
            self.assertEqual(calls['Frame 5/20'].kwargs['outline_width'], 0)
            self.assertEqual(calls['bee: 2    hornet: 1'].kwargs['size'], 23)
            self.assertEqual(calls['bee: 2    hornet: 1'].kwargs['outline_width'], 3)
            self.assertLess(calls['Frame 5/20'].args[2], 50)
        finally:
            painter.end()

    def test_position_syntax_and_scale_bar_calibration(self):
        self.assertEqual(parse_hud_position('r, t, -1'), ('R', 'T', -1))
        for value in ('', 'L, B', 'A, B, 1', 'L, B, 1.5'):
            with self.assertRaises(ValueError):
                parse_hud_position(value)
        for zoom in (.5, 1, 2):
            block = next(block for block in hud_layout(1400, 800, 1, 20, {'scale': 20}, {},
                          settings=dict(frame=False, counts=False, camera=False, events=False), display_scale=zoom))
            start, end = block['bar']
            cm = float(block['texts'][0][2].split()[0])
            self.assertAlmostEqual(end.x()-start.x(), cm*20*zoom)

    def test_counts_use_configured_spelling_order_and_include_zero_classes(self):
        from rendering.class_counts import count_classes
        counts = count_classes([{'class': 'bee'}, {'class': ' Bee '}, {'class': 'WASP'}, {'class': None}, {}])
        blocks = self.layout(dict(frame=False, scale=False, events=False, camera=False,
                                 counts={'classes': ['蚂蚁', 'Bee', 'Wasp', 'Frame']}))
        self.assertEqual(blocks['counts']['texts'][0][2], '蚂蚁: 0    Bee: 2    Wasp: 0    Frame: 0')
        block = hud_layout(1400, 800, 1, 20, {}, counts, settings=dict(
            frame=False, scale=False, events=False, camera=False,
            counts={'classes': ['Wasp', 'Bee', '蚂蚁']}))[0]
        self.assertEqual(block['texts'][0][2], 'Wasp: 1    Bee: 2    蚂蚁: 0')

    def test_configured_counts_match_canvas_and_export_renderers(self):
        import numpy as np
        import pandas as pd
        from rendering import reviewer_render as render
        from rendering.export_annotations import finish_export_frame
        from rendering.overlay_data_store import OverlayDataStore, OverlayStyle
        from ui.video_canvas import ZoomVideoCanvas
        data = pd.DataFrame([dict(frame=1, track_id=i, x=10, y=10, w=5, h=5,
                                  **{'class': name}) for i, name in enumerate(('bee', 'Wasp', 'wasp'), 1)])
        details = render.dataframe_to_frame_details(data)[1]
        settings = dict(frame=False, scale=False, events=False, camera=False,
                        counts={'classes': ['Wasp', 'Bee', '蚂蚁']})
        info = dict(total_frames=1, hud=settings)
        expected = 'Wasp: 2    Bee: 1    蚂蚁: 0'
        store = OverlayDataStore()
        store.rebuild(data, revision=1)
        self.assertEqual(store.frame_class_counts(1), details['class_counts'])
        canvas = ZoomVideoCanvas()
        canvas.set_image(QImage(1400, 800, QImage.Format.Format_RGB32))
        target = QImage(1400, 800, QImage.Format.Format_RGB32)
        painter = QPainter(target)
        try:
            for counts in (None, store.frame_class_counts(1)):
                canvas.set_overlay(details['data'], video_info=info, class_counts=counts)
                with patch('rendering.hud_renderer.draw_text') as draw:
                    canvas.draw_fixed_hud(painter)
                self.assertEqual([call.args[3] for call in draw.call_args_list], [expected])
        finally:
            painter.end()
            canvas.close()
        frame = np.zeros((800, 1400, 3), np.uint8)
        for export_details in (details, {'class_counts': store.frame_class_counts(1)}):
            with patch('rendering.hud_renderer.draw_text') as draw:
                finish_export_frame(frame, 1, info, export_details, dict(hud=settings),
                                    (0, 0, 1400, 800), None)
            self.assertEqual([call.args[3] for call in draw.call_args_list], [expected])
        with patch.object(render, '_put_text_alpha_outline') as draw:
            render._draw_display_hud(frame, 1, details, info)
        self.assertIn(expected, [call.args[1] for call in draw.call_args_list])
        with patch.object(render, '_put_text_alpha_outline') as draw:
            render.render_annotated_frame(frame, 1, {1: details}, info, use_grid=False)
        self.assertIn(expected, [call.args[1] for call in draw.call_args_list])
        packet = store.build_packet(1, generation=1, image_size=(1400, 800), style=OverlayStyle())
        augmented = render._augment_gl_export_packet(packet, 1, details, info, dict(hud=settings), (1400, 800))
        self.assertIn(expected, [item.text for item in augmented.text])
