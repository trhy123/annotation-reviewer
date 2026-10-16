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
                {'capture_frame': 5, 'scale': 20}, (2, 1), settings=settings)}

    def test_default_fonts_restore_events_and_camera_indicator_sizes(self):
        blocks = hud_layout(1400, 800, 5, 20, {'capture_frame': 5, 'scale': 20}, (2, 1),
                            {'active': True, 'dx': 2, 'dy': 1, 'keyframe_label': 'Anchor'})
        texts = {text[2]: text[3] for block in blocks for text in block['texts']}
        self.assertEqual(texts['Frame 5/20'], 25)
        self.assertEqual(texts['Capture'], 17)
        self.assertEqual(texts['Anchor'], 25)
        self.assertEqual(texts['Cam'], 10)
        self.assertEqual(texts['Bee: 2    Hornet: 1'], 25)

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
                draw_hud(painter, 1400, 800, 5, 20, {}, (2, 1), settings=dict(
                    frame={'font_size': 12, 'color': (200, 30, 20), 'outline_width': 0, 'position': 'L, T, 1'},
                    counts={'font_size': 23, 'color': (10, 180, 70), 'outline_width': 3},
                    scale=False, camera=False, events=False))
            calls = {call.args[3]: call for call in draw.call_args_list}
            self.assertEqual(calls['Frame 5/20'].kwargs['size'], 12)
            self.assertEqual(calls['Frame 5/20'].kwargs['color'], (200, 30, 20))
            self.assertEqual(calls['Frame 5/20'].kwargs['outline_width'], 0)
            self.assertEqual(calls['Bee: 2    Hornet: 1'].kwargs['size'], 23)
            self.assertEqual(calls['Bee: 2    Hornet: 1'].kwargs['outline_width'], 3)
            self.assertLess(calls['Frame 5/20'].args[2], 50)
        finally:
            painter.end()

    def test_position_syntax_and_scale_bar_calibration(self):
        self.assertEqual(parse_hud_position('r, t, -1'), ('R', 'T', -1))
        for value in ('', 'L, B', 'A, B, 1', 'L, B, 1.5'):
            with self.assertRaises(ValueError):
                parse_hud_position(value)
        for zoom in (.5, 1, 2):
            block = next(block for block in hud_layout(1400, 800, 1, 20, {'scale': 20}, (0, 0),
                          settings=dict(frame=False, counts=False, camera=False, events=False), display_scale=zoom))
            start, end = block['bar']
            cm = float(block['texts'][0][2].split()[0])
            self.assertAlmostEqual(end.x()-start.x(), cm*20*zoom)
