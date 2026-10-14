import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from dataclasses import replace
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch
import numpy as np
import pandas as pd
from rendering.trail_overlay_store import TrailModeSpec, TrailOverlayStore, TrailRenderConfig, make_entity_style
from rendering import reviewer_render
from tracking.tracking_models import TrackingBuffer
import test_edit_interaction_followup as fixtures


class TrailRangeGeometryTests(unittest.TestCase):
    def setUp(self):
        self.df = pd.DataFrame([dict(track_id=1, frame=f, x=f*10, y=20) for f in range(1,11)])
        self.store = TrailOverlayStore()
        self.store.install_snapshot(TrailOverlayStore.compile_sources(self.df,
            {f: [dict(name='manual', x=f*10, y=30)] for f in range(1,11)}, revision=1))
        style = make_entity_style((255,0,0), uniform=False, near_rgb=(0,0,0), far_rgb=(0,0,0), far_hsv=(0,0))
        self.spec = TrailModeSpec(enabled=True, simple=True, automatic_ids=(1,),
            automatic_styles={1: style}, manual_names=('manual',), manual_styles={'manual':style},
            frame_ranges=((2,4),(7,9)))

    def test_raster_geometry_keeps_only_in_range_segments_for_both_sources(self):
        for simple in (True, False):
            spec = replace(self.spec, simple=simple)
            geometry = self.store.build_geometry(10, TrailRenderConfig(before=spec))
            self.assertGreater(len(geometry.segments), 0)
            starts, ends = geometry.segments[:,0]/10, geometry.segments[:,2]/10
            self.assertTrue(np.all(((starts >= 2)&(ends <= 4)) | ((starts >= 7)&(ends <= 9))))

    def test_shader_ranges_and_binding_ranges_intersect_without_bridges(self):
        spec = replace(self.spec, allowed_ranges=((3,8),), range_automatic_ids=(1,), range_manual_names=('manual',))
        geometry = self.store.build_geometry(10, TrailRenderConfig(before=spec, shader=True))
        self.assertEqual(len(geometry.shader_batches), 2)
        for batch in geometry.shader_batches:
            frames = batch.vertices[:,4:6]
            self.assertTrue(np.all(((frames[:,0] >= 3)&(frames[:,1] <= 4)) |
                                   ((frames[:,0] >= 7)&(frames[:,1] <= 8))))
        empty = self.store.build_geometry(10, TrailRenderConfig(before=replace(spec, frame_ranges=((50,60),)), shader=True))
        self.assertTrue(empty.empty)

    def test_range_is_part_of_retained_cache_key(self):
        a = self.store.build_geometry(10, TrailRenderConfig(before=self.spec))
        b = self.store.build_geometry(10, TrailRenderConfig(before=replace(self.spec, frame_ranges=((5,6),))))
        self.assertIsNot(a, b)
        self.assertTrue(np.all(b.segments[:,0] >= 50))
        self.assertTrue(np.all(b.segments[:,2] <= 60))
        self.assertIs(a, self.store.build_geometry(10, TrailRenderConfig(before=self.spec)))

    def test_legacy_export_dynamic_masks_both_endpoints(self):
        groups = [[(f,f*10,20) for f in range(1,11)]]
        table = reviewer_render._trail_segment_table_from_smoothed_groups(groups)
        trails = []
        reviewer_render._append_dynamic_trails_from_segment_table(trails, table,
            track_key=1, frame_id=10, mode='before', max_distance=None,
            mode_options={'frame_ranges':((2,4),(7,9))}, first_frame=1, last_frame=10,
            color_fn=lambda _ratio: (255,0,0))
        self.assertEqual(len(trails), 4)
        self.assertTrue(all((20 <= item['points'][0][0] and item['points'][-1][0] <= 40) or
                            (70 <= item['points'][0][0] and item['points'][-1][0] <= 90) for item in trails))

    def test_simple_export_group_filter_keeps_disjoint_ranges_separate(self):
        groups = [[(f,f*10,20) for f in range(1,11)]]
        filtered = reviewer_render._filter_trail_groups(groups, ((2,4),(7,9)))
        self.assertEqual([[p[0] for p in group] for group in filtered], [[2,3,4],[7,8,9]])


class TrailRangeUiTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.EditInteractionFollowupTests.setUpClass.__func__)
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def test_range_filters_simple_and_dynamic_vector_preview_and_picking(self):
        w = self.w
        w.trail_before_check.setChecked(True)
        w.trail_after_check.setChecked(False)
        w.before_trail_range_edit.setText('2-4, 7-9')
        w.pick_all_check.setChecked(True)
        w.pick_trail_check.setChecked(True)
        for simple in (True, False):
            w.before_trail_simple_check.setChecked(simple)
            w.current_frame = 10
            trails = w.build_vector_trails(10)
            self.assertTrue(trails)
            for trail in trails:
                xs = [point[0]/10 for point in trail['points']]
                self.assertTrue(all(2 <= x <= 4 for x in xs) or all(7 <= x <= 9 for x in xs))
            points = w.tracking_input.pickable_trail_points()
            self.assertEqual(set(points[:,1]), {2,3,4,7,8,9})
        self.assertEqual(w.current_trail_render_config().before.frame_ranges, ((2,4),(7,9)))
        self.assertEqual(w.export_trail_options()['before']['frame_ranges'], ((2,4),(7,9)))

    def test_pinned_ids_obey_ranges_and_invalid_draft_does_not_show_whole_trail(self):
        w = self.w
        w.trail_before_check.setChecked(True)
        w.before_trail_simple_check.setChecked(True)
        w.selected_track_ids.clear()
        w.persistent_before_trail_ids = {1}
        w.before_trail_range_edit.setText('3-4')
        w.pick_all_check.setChecked(True)
        self.assertEqual(set(w.tracking_input.pickable_trail_points()[:,1]), {3,4})
        w.before_trail_range_edit.setText('bad range')
        self.assertEqual(w.build_vector_trails(10), [])
        w.before_trail_range_edit.clear()
        self.assertTrue(w.build_vector_trails(10))

    def test_tracking_pending_trails_obey_range_in_qt_path(self):
        w = self.w
        w.tracking_controller.buffer = TrackingBuffer(w.session, 1, 'bee', 'manual')
        w.trail_before_check.setChecked(True)
        w.before_trail_simple_check.setChecked(True)
        w.before_trail_range_edit.setText('2-4, 7-9')
        try:
            trails = w.tracking_trails()
            self.assertEqual(len(trails), 2)
            self.assertEqual([[point[0]/10 for point in trail['points']] for trail in trails], [[2,3,4],[7,8,9]])
            w.tracking_input.paint_trail(None)
            self.assertTrue(w.tracking_input.gl_trail_parts)
        finally:
            w.tracking_controller.buffer = None

    def test_settings_collect_and_group_range_without_changing_annotations(self):
        w = self.w
        before = w.session.working_df.copy()
        w.before_trail_range_edit.setText('2-4')
        w.after_trail_range_edit.setText('7-9')
        values = w.display_settings_values()
        self.assertEqual(values['display/trail_before_frame_ranges'], '2-4')
        self.assertEqual(values['display/trail_after_frame_ranges'], '7-9')
        from ui.data.display import display_settings_group
        self.assertEqual(display_settings_group('display/trail_before_frame_ranges'), 'Trail before')
        pd.testing.assert_frame_equal(w.session.working_df, before)

    def test_saved_range_reload_and_invalid_range_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            from test_settings_roundtrip import SettingsRoundtripTests
            with SettingsRoundtripTests.window(self,path) as w:
                w.before_trail_range_edit.setText('2-4, 7-9')
                w.settings_scope_combo.setCurrentText('Trail before')
                w.save_display_settings()
                w.before_trail_range_edit.setText('not a range')
                with patch('ui.data.display.QMessageBox.warning') as warning:
                    w.save_display_settings()
                warning.assert_called_once()
            with SettingsRoundtripTests.window(self,path) as w:
                self.assertEqual(w.before_trail_range_edit.text(),'2-4, 7-9')
                self.assertEqual(w.trail_allowed_frame_ranges('before'),((2,4),(7,9)))


if __name__ == '__main__':
    unittest.main()
