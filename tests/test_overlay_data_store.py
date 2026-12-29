from __future__ import annotations

import unittest
from unittest.mock import patch
from types import SimpleNamespace

import pandas as pd

from rendering.overlay_data_store import (
    FLAG_MATCHED,
    FLAG_MERGE_FINAL,
    OverlayDataStore,
    OverlayStyle,
    PacketLruCache,
    records_to_arrays,
)


class OverlayTextReuseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_interpolation_keeps_class_color_between_blue_corners(self):
        import numpy as np
        from rendering.reviewer_render import render_display_configured_frame
        from rendering.overlay_data_store import colors_for_annotations, FLAG_INTERPOLATED
        palette={'wasp':(233,150,11),'bee':(0,255,0)}
        for cls in ('wasp','bee','other'):
            item=dict(x=100,y=100,w=100,h=100,source='interp',track_id=1)
            item['class']=cls
            output=render_display_configured_frame(np.zeros((200,200,3),np.uint8),1,
                {'data':[item]}, {},dict(class_colors=palette,show_ids=False,box_thickness=3,show_hud=False))
            rgb=palette.get(cls,(255,255,255))
            for x,y in ((60,50),(140,150),(50,140),(150,60)):
                self.assertEqual(tuple(output[y,x,::-1]),(70,130,255))
            self.assertEqual(tuple(output[50,100,::-1]),rgb)
            arrays=records_to_arrays([item])
            self.assertTrue(arrays['flags'][0]&FLAG_INTERPOLATED)
            colors=colors_for_annotations(arrays['class_codes'],arrays['flags'],OverlayStyle(class_colors=palette),np.array([cls]))
            self.assertEqual(tuple(colors[0,:3]),rgb)

    def test_ends_controls_interpolated_boxes_and_point_quadrants(self):
        import numpy as np
        from rendering.reviewer_render import render_display_configured_frame
        from rendering.overlay_data_store import FLAG_INTERPOLATED
        from rendering.gl_overlay_renderer import build_geometry_instances
        for cls in ('bee','hornet','other'):
            row = dict(frame=1,x=100,y=100,w=100,h=100,track_id=1,source='interp')
            row['class'] = cls
            palette = {cls:(15,210,80)}
            for ends in (True,False):
                options = dict(class_colors=palette,show_ids=False,box_thickness=3,show_hud=False,
                               point_size=40,point_fill=False,show_track_ends=ends)
                def raster(mode):
                    return render_display_configured_frame(np.zeros((200,200,3),np.uint8),1,
                        {'data':[row]}, {},dict(options,marker_mode=mode))
                blue = (70,130,255)
                color = palette[cls]
                self.assertEqual(tuple(raster('box')[50,60,::-1]),blue if ends else color)
                out = raster('point')
                if ends:
                    for x,y in [(114,86),(86,114)]:
                        self.assertEqual(tuple(out[y,x,::-1]),blue)
                    self.assertEqual(tuple(out[86,86,::-1]),color)
                else:
                    self.assertFalse(np.any(out[:,:,0]==255))
                packet = OverlayDataStore().build_packet(1,generation=1,image_size=(200,200),
                     style=OverlayStyle(marker_mode='point',class_colors=palette,show_track_ends=ends),
                     dynamic_items=[row],use_snapshot=False)
                self.assertEqual(bool(packet.flags[0]&FLAG_INTERPOLATED),ends)
                self.assertEqual(build_geometry_instances(packet)[0,18],5 if cls=='hornet' and not ends else 2)

    def test_gl_text_reuses_layout_but_moves_and_recolors_current_labels(self):
        import numpy as np
        from dataclasses import replace
        from rendering.gl_overlay_renderer import Glyph, GlyphAtlas, build_text_instances
        from rendering.overlay_data_store import TextInstance
        atlas = GlyphAtlas()
        atlas.glyphs = {(char, 16, 500, False): Glyph((0, 0, .1, .1), 9, 17, 8, -2, 13)
                        for char in '12'}
        first = TextInstance(10, 20, '12', (60, 120, 240, 255), 12)
        with patch.object(atlas, 'glyph', wraps=atlas.glyph) as glyph:
            before = build_text_instances((first,), atlas)
            moved = build_text_instances((replace(first, x=70, y=-10),), atlas)
            self.assertEqual(glyph.call_count, 2)
            np.testing.assert_array_equal(before[:, 2:], moved[:, 2:])
            np.testing.assert_array_equal(moved[:, :2], [[70, -10], [70, -10]])
            changed = build_text_instances((replace(first, rgba=(255, 0, 0, 255)),), atlas)
            np.testing.assert_array_equal(changed[:, 10:14], [[1, 0, 0, 1], [1, 0, 0, 1]])
            self.assertEqual(glyph.call_count, 4)

    def test_axis_labels_are_centered_below_or_beside_tick_endpoints(self):
        from PySide6.QtCore import QRectF
        from rendering.gl_overlay_renderer import axis_label_offset
        metrics = SimpleNamespace(tightBoundingRect=lambda _text: QRectF(-2, -14, 18, 14))
        with patch('rendering.gl_overlay_renderer.QFontMetricsF', return_value=metrics):
            self.assertEqual(axis_label_offset('25', 11, 8, horizontal=True, outline_width=1), (-7, 26))
            self.assertEqual(axis_label_offset('25', 11, 8, horizontal=False, outline_width=1), (14, 7))

    def test_raster_text_cache_refreshes_style_dpi_and_keeps_live_opacity(self):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QColor, QImage, QPainter
        from ui.video_canvas import ZoomVideoCanvas
        canvas = ZoomVideoCanvas()
        def render(*, color=QColor(30, 220, 80), dpr=1, opacity=1):
            image = QImage(300*dpr, 100*dpr, QImage.Format.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(dpr)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            try:
                painter.setOpacity(opacity)
                canvas.draw_outlined_text(painter, QPointF(30, 40), '123', color,
                    size=12, weight=500, outline=QColor(0, 0, 0), outline_width=1)
            finally:
                painter.end()
            return image
        try:
            with patch.object(canvas, '_draw_outlined_text', wraps=canvas._draw_outlined_text) as paint:
                first = render()
                self.assertEqual(render(), first)
                self.assertEqual(paint.call_count, 1)
                self.assertNotEqual(render(color=QColor(240, 0, 0)), first)
                render(dpr=2)
                self.assertEqual(paint.call_count, 3)
                self.assertNotEqual(render(opacity=.3), first)
                render(opacity=.3)
                self.assertEqual(paint.call_count, 5)
                self.assertLessEqual(canvas._outlined_text_cache_bytes, 16*1024*1024)
        finally:
            canvas.close()


class OverlayBindingStateTests(unittest.TestCase):
    def test_frame_counts_include_all_classes_and_only_kept_rows_in_that_frame(self) -> None:
        rows = [dict(frame=fid, track_id=index, analysis_keep=keep, **{'class': name})
                for index, (fid, name, keep) in enumerate(((9, 'Bee', 1), (4, 'Wasp', 1),
                    (4, ' wasp ', 1), (4, '蚂蚁', 1), (4, None, 1), (4, 'bee', 0), (20, 'Bee', 1)))]
        store = OverlayDataStore()
        self.assertEqual(store.frame_class_counts(4), {})
        store.rebuild(pd.DataFrame(rows), revision=1)
        self.assertEqual(store.frame_class_counts(4), {'wasp': 2, '蚂蚁': 1})
        for frame in (0, 3, 5, 21):
            self.assertEqual(store.frame_class_counts(frame), {})
        self.assertEqual(store.frame_class_counts(9), {'bee': 1})
        rows[0]['class'] = 'new class'
        store.rebuild(pd.DataFrame(rows), revision=2)
        self.assertEqual(store.frame_class_counts(9), {'new class': 1})
        store.rebuild(pd.DataFrame(), revision=3)
        self.assertEqual(store.frame_class_counts(9), {})
        store.rebuild(pd.DataFrame([dict(frame=1, analysis_keep=0, **{'class': 'bee'})]), revision=4)
        self.assertEqual(store.frame_class_counts(1), {})

    def test_frame_invalidation_uses_the_frame_field_for_composite_packet_keys(self) -> None:
        cache = PacketLruCache(1024)
        packet_4_key = ("packet", 7, ("edit", 3), 4, ("style",))
        packet_5_key = ("packet", 7, ("edit", 3), 5, ("style",))
        auto_4_key = ("auto-base", 7, 4, ("style",))
        unrelated_key = ("trail", 7, (3, 4))
        for key in (packet_4_key, packet_5_key, auto_4_key, unrelated_key):
            cache.put(key, SimpleNamespace(cache_bytes=1))

        cache.invalidate_frames([4])

        self.assertIsNone(cache.get(packet_4_key))
        self.assertIsNone(cache.get(auto_4_key))
        self.assertIsNotNone(cache.get(packet_5_key))
        self.assertIsNotNone(cache.get(unrelated_key))

    def test_jit_packet_is_reused_within_one_revision_generation(self) -> None:
        store = OverlayDataStore(packet_cache_bytes=8 * 1024 * 1024)
        row = {
            "frame": 4,
            "track_id": 7,
            "class": "bee",
            "x": 10.0,
            "y": 20.0,
            "w": 30.0,
            "h": 40.0,
            "_review_uid": "orig:4:7",
        }

        with patch(
            "rendering.overlay_data_store.records_to_arrays",
            wraps=records_to_arrays,
        ) as convert:
            first = store.build_packet(
                4,
                generation=3,
                image_size=(1920, 1080),
                style=OverlayStyle(),
                dynamic_items=[row],
                use_snapshot=False,
                cache_token=(7, 3),
            )
            second = store.build_packet(
                4,
                generation=3,
                image_size=(1920, 1080),
                style=OverlayStyle(),
                dynamic_items=[row],
                use_snapshot=False,
                cache_token=(7, 3),
            )

        self.assertEqual(convert.call_count, 1)
        self.assertEqual(first.revision, 7)
        self.assertEqual(second.revision, 7)
        self.assertEqual(second.frame_id, 4)

    def test_historical_manual_merge_is_not_a_reviewed_final(self) -> None:
        row = {
            "frame": 3974,
            "track_id": 746,
            "class": "hornet",
            "x": 100.0,
            "y": 200.0,
            "w": 30.0,
            "h": 40.0,
            "detected": 1,
            "source": "manual_merge",
            "position_source": "matched_transition",
            "manual_match_status": "matched",
            "manual_binding_state": "",
            "_review_uid": "orig:3974:746",
        }

        snapshot = OverlayDataStore.compile_dataframe(
            pd.DataFrame([row]),
            revision=1,
        )
        record_flags = int(records_to_arrays([row])["flags"][0])

        self.assertFalse(int(snapshot.flags[0]) & FLAG_MATCHED)
        self.assertFalse(int(snapshot.flags[0]) & FLAG_MERGE_FINAL)
        self.assertFalse(record_flags & FLAG_MATCHED)
        self.assertFalse(record_flags & FLAG_MERGE_FINAL)

    def test_explicit_persisted_final_keeps_final_style(self) -> None:
        row = {
            "frame": 3975,
            "track_id": 747,
            "class": "hornet",
            "x": 100.0,
            "y": 200.0,
            "w": 30.0,
            "h": 40.0,
            "detected": 1,
            "source": "manual_merge",
            "position_source": "manual",
            "manual_match_status": "matched_final",
            "manual_binding_state": "final",
            "_review_uid": "orig:3975:747",
        }

        snapshot = OverlayDataStore.compile_dataframe(
            pd.DataFrame([row]),
            revision=1,
        )
        record_flags = int(records_to_arrays([row])["flags"][0])

        self.assertTrue(int(snapshot.flags[0]) & FLAG_MATCHED)
        self.assertTrue(int(snapshot.flags[0]) & FLAG_MERGE_FINAL)
        self.assertTrue(record_flags & FLAG_MATCHED)
        self.assertTrue(record_flags & FLAG_MERGE_FINAL)


if __name__ == "__main__":
    unittest.main()
