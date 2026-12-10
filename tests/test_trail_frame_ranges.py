import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from dataclasses import replace
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch
import numpy as np
import pandas as pd
from PySide6.QtGui import QImage, QPainter
from rendering.trail_overlay_store import TrailModeSpec, TrailOverlayStore, TrailRenderConfig, make_entity_style
from rendering import reviewer_render
from tracking.tracking_models import TrackingBuffer
import test_edit_interaction_followup as fixtures


class TrailRangeGeometryTests(unittest.TestCase):
    def test_shared_far_scale_and_fixed_frame_distance_agree_in_retained_paths(self):
        style = make_entity_style((200,0,0), uniform=True, near_rgb=(200,0,0), far_rgb=(0,0,200), far_hsv=(0,0))
        for mode, current in (('before',21),('after',1)):
            short = range(11,22) if mode == 'before' else range(1,12)
            rows = [dict(track_id=tid,frame=f,x=f*10,y=y)
                    for tid,frames,y in ((1,range(1,22),20),(2,short,40)) for f in frames]
            store = TrailOverlayStore()
            store.install_snapshot(store.compile_sources(pd.DataFrame(rows),
                {f:[dict(name='manual',x=f*10,y=60)] for f in short}, revision=1))
            for far_at, limit, ranges, distance in ((None,None,(),20),(5,None,(),5),
                                                   (None,50,(),50),(None,None,((5,17),),16)):
                with self.subTest(mode=mode,far_at=far_at,limit=limit,ranges=ranges):
                    spec = replace(self.spec,simple=False,frame_ranges=ranges,automatic_ids=(1,2),
                        automatic_styles={1:style,2:style},manual_styles={'manual':style},
                        far_at=far_at,frame_limit=limit,near_width=10,far_width=2)
                    config = TrailRenderConfig(**{mode:spec})
                    raster = store.build_geometry(current,config)
                    shader = store.build_geometry(current,replace(config,shader=True))
                    frame_pairs = np.concatenate([batch.vertices[:,4:6] for batch in shader.shader_batches])
                    near = frame_pairs.max(axis=1) if mode == 'before' else frame_pairs.min(axis=1)
                    ratio = np.clip(abs(current-near)/distance,0,1)
                    np.testing.assert_allclose(raster.widths,10-8*ratio,atol=2e-6)
                    fallback = np.concatenate([batch.cpu_instances(current) for batch in shader.shader_batches])
                    np.testing.assert_allclose(fallback[:,:4],raster.segments)
                    np.testing.assert_allclose(fallback[:,4:8],raster.colors/255,atol=1/255+1e-7)
                    np.testing.assert_allclose(fallback[:,8],raster.widths,atol=2e-6)
                    for batch in shader.shader_batches:
                        values=batch.uniforms(current)['u_time']
                        self.assertEqual(values[0]-values[1],distance)
                    self.assertIs(shader,store.build_geometry(current+1,replace(config,shader=True)))

    def test_legacy_export_uses_one_scale_for_short_and_long_ids_and_manual_trails(self):
        rows = [dict(track_id=tid,frame=f,x=f*10,y=y)
                for tid,start,y in ((1,1,20),(2,11,40)) for f in range(start,22)]
        options = dict(show_before=True,before_ids={1,2},manual_before_names={'manual'},
            manual_trail_points={'manual':[(f,f*10,60) for f in range(11,22)]},
            before=dict(start_width=10,end_width=2,max_frame_distance=None,gradient_colors=True))
        for far_at in (None,5):
            options['before']['far_at']=far_at
            prepared = reviewer_render.prepare_configured_trail_options(pd.DataFrame(rows),options)
            _,trails = reviewer_render.draw_configured_trajectory_trails(np.zeros((100,240,3),np.uint8),
                pd.DataFrame(rows),21,prepared,return_dynamic_trails=True)
            self.assertEqual({t['track_id'] for t in trails},{1,2,'manual'})
            for trail in trails:
                for (x, _), age, key in zip(trail['points'], trail['ages'], ('thickness', 'thickness_end')):
                    if np.isclose(x / 10, round(x / 10), atol=1e-6):
                        self.assertAlmostEqual(age, 21 - x / 10, places=5)
                    expected = 10 - 8 * min(1, age / (far_at or 20))
                    self.assertAlmostEqual(trail[key], expected, places=5)

    def test_after_honors_solid_dot_and_wave_in_both_retained_paths(self):
        self.assertEqual(TrailRenderConfig().after.line_style,'dot')
        for name,code in (('solid',0),('dot',2),('wave',4),('dash',1),('dashdot',3)):
            with self.subTest(style=name):
                spec=replace(self.spec,line_style=name,frame_ranges=(),manual_names=())
                raster=self.store.build_geometry(1,TrailRenderConfig(after=spec))
                self.assertEqual(set(raster.styles),{code})
                shader=self.store.build_geometry(1,TrailRenderConfig(after=spec,shader=True))
                batch=shader.shader_batches[0]
                self.assertEqual(batch.uniforms(1)['u_trail'][2],code)
                self.assertEqual(batch.vertices.shape[1],7)
                self.assertGreater(batch.vertices[-1,6],0)
                fallback=batch.cpu_instances(1)
                self.assertEqual(set(fallback[:,9]),{code})
                np.testing.assert_allclose(fallback[:,11],raster.offsets)

    def test_dense_interpolation_preserves_dots_and_wave_in_qt_export(self):
        from PySide6.QtWidgets import QApplication
        from rendering.overlay_data_store import OverlayDataStore,OverlayStyle
        from rendering.qt_export_renderer import OffscreenQtCompositor
        from rendering.gl_export_renderer import OffscreenFrameRequest
        app=QApplication.instance() or QApplication([])
        data=pd.DataFrame(dict(track_id=1,frame=np.arange(1,102),x=10+np.arange(101)*.7,y=30,source='interpolated'))
        store=TrailOverlayStore();store.install_snapshot(store.compile_sources(data,{},revision=1))
        spec=replace(self.spec,simple=False,frame_ranges=(),manual_names=(),near_alpha=255,far_alpha=255,near_width=2,far_width=2)
        frames={}
        for style in ('solid','dot','wave'):
            geometry=store.build_geometry(1,TrailRenderConfig(after=replace(spec,line_style=style)))
            packet=OverlayDataStore().build_packet(1,generation=1,image_size=(100,60),style=OverlayStyle(),trail_geometry=geometry)
            frame=np.zeros((60,100,3),np.uint8)
            _,frames[style]=OffscreenQtCompositor((100,60)).render_batch([OffscreenFrameRequest(1,frame,packet)])[0]
        solid=frames['solid'][30,12:78].max(axis=1)>20
        dotted=frames['dot'][30,12:78].max(axis=1)>20
        self.assertGreater(solid.mean(),.95)
        self.assertGreater(dotted.mean(),.15)
        self.assertLess(dotted.mean(),.85)
        rows,columns=np.where(frames['wave'].max(axis=2)>20)
        self.assertGreater(np.ptp(rows),6)
        self.assertGreater(np.ptp(columns),50)

    def test_dense_vector_patterns_and_wave_keep_their_distance_offsets(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QImage,QPainter
        from ui.video_canvas import ZoomVideoCanvas
        app=QApplication.instance() or QApplication([])
        canvas=ZoomVideoCanvas();canvas.setMinimumSize(0,0);canvas.resize(100,60)
        canvas.set_image(QImage(100,60,QImage.Format_RGB32))
        groups=[[(f,10+f*.7,30) for f in range(1,102)]]
        table=reviewer_render._trail_segment_table_from_smoothed_groups(groups)
        for style in ('dot','wave'):
            trails=[]
            reviewer_render._append_dynamic_trails_from_segment_table(trails,table,track_key=1,
                frame_id=1,mode='after',max_distance=None,mode_options=dict(style=style,start_alpha=255,end_alpha=255,
                    start_width=1,end_width=1),first_frame=1,last_frame=101,color_fn=lambda _: (255,255,255))
            frame=np.zeros((60,100,3),np.uint8)
            output=reviewer_render.draw_vector_trails_on_frame(frame,trails)
            if style=='dot':self.assertLess((output[30,12:78].max(axis=1)>20).mean(),.85)
            else:self.assertGreater(np.ptp(np.where(output.max(axis=2)>20)[0]),2)
            image=QImage(100,60,QImage.Format_RGB32);image.fill(0)
            painter=QPainter(image)
            try:
                canvas.overlay_trails=trails;canvas.draw_vector_trails(painter)
            finally:painter.end()
            rgb=image.convertToFormat(QImage.Format_BGR888)
            pixels=np.frombuffer(rgb.constBits(),np.uint8).reshape(60,rgb.bytesPerLine())[:,:300].reshape(60,100,3)
            if style=='dot':self.assertLess((pixels[30,12:78].max(axis=1)>20).mean(),.85)
            else:self.assertGreater(np.ptp(np.where(pixels.max(axis=2)>20)[0]),2)
        canvas.close()

    def test_cutting_frames_reuses_precomputed_distance_offsets(self):
        spec=replace(self.spec,simple=False,frame_ranges=(),manual_names=())
        with patch('rendering.trail_overlay_store.segment_offsets',side_effect=AssertionError('Recomputed during frame display')):
            for frame in (2,4,6):
                self.store.build_geometry(frame,TrailRenderConfig(after=spec))
                self.store.build_geometry(frame,TrailRenderConfig(after=spec,shader=True))

    def setUp(self):
        self.df = pd.DataFrame([dict(track_id=1, frame=f, x=f*10, y=20) for f in range(1,11)])
        self.store = TrailOverlayStore()
        self.store.install_snapshot(TrailOverlayStore.compile_sources(self.df,
            {f: [dict(name='manual', x=f*10, y=30)] for f in range(1,11)}, revision=1))
        style = make_entity_style((255,0,0), uniform=False, near_rgb=(0,0,0), far_rgb=(0,0,0), far_hsv=(0,0))
        self.spec = TrailModeSpec(enabled=True, simple=True, automatic_ids=(1,),
            automatic_styles={1: style}, manual_names=('manual',), manual_styles={'manual':style},
            frame_ranges=((2,4),(7,9)))

    def test_background_stationary_trail_uses_each_frames_camera_transform(self):
        from core.camera_geometry import TrailCameraMotion, transform_points_homography

        camera = TrailCameraMotion(('test',), [([1, 4], [(0, 0), (30, 6)])], {}, 1)
        frames = range(1, 5)
        rows = [dict(track_id=1, frame=f, x=20 + 10 * (f - 1), y=8 + 2 * (f - 1)) for f in frames]
        manual = {f: [dict(name='manual', x=30 + 10 * (f - 1), y=18 + 2 * (f - 1))] for f in frames}
        snapshot = TrailOverlayStore.compile_sources(pd.DataFrame(rows), manual, revision=2, camera_motion=camera)
        self.store.install_snapshot(snapshot)
        for entity, reference in ((snapshot.automatic[1], (20, 8)), (snapshot.manual['manual'], (30, 18))):
            expected = np.tile(reference * 2, (3, 1))
            np.testing.assert_allclose(entity.raw_segments, expected)
        config = TrailRenderConfig(before=replace(self.spec, frame_ranges=(), near_width=2, far_width=1))
        raster = self.store.build_geometry(4, config, camera)
        self.assertFalse(raster.empty)
        points = raster.segments.reshape(-1, 2)
        self.assertEqual({tuple(p) for p in points}, {(50, 14), (60, 24)})
        shader = self.store.build_geometry(4, replace(config, shader=True), camera)
        self.assertIsNotNone(shader.shader_to_source)
        shader_points = np.concatenate([batch.vertices[:, :4] for batch in shader.shader_batches]).reshape(-1, 2)
        projected = transform_points_homography(shader_points, shader.shader_to_source)
        np.testing.assert_allclose(projected, points)
        canvas_points = transform_points_homography(projected, np.linalg.inv(camera.matrix(4)))
        np.testing.assert_allclose(canvas_points, shader_points)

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

    def test_far_at_layout_control_states_and_settings_roundtrip(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.ini'
            with SettingsRoundtripTests.window(self,path) as w:
                w.selected_track_ids={1}
                for mode in ('before','after'):
                    enable=getattr(w,'trail_'+mode+'_check')
                    edit=getattr(w,mode+'_trail_far_at_edit')
                    simple=getattr(w,mode+'_trail_simple_check')
                    all_frames=getattr(w,mode+'_trail_frames_all_check')
                    enable.setChecked(False);self.assertFalse(edit.isEnabled())
                    enable.setChecked(True);simple.setChecked(False)
                    for all_value in (True,False):
                        all_frames.setChecked(all_value);self.assertTrue(edit.isEnabled())
                    simple.setChecked(True);self.assertFalse(edit.isEnabled())
                    self.assertTrue(getattr(w,mode+'_trail_range_edit').isEnabled())
                    simple.setChecked(False);edit.setText('40')
                    self.assertEqual(getattr(w.current_trail_render_config(),mode).far_at,40)
                    self.assertEqual(w.export_trail_options()[mode]['far_at'],40)
                    layout=edit.parentWidget().layout()
                    self.assertEqual(layout.getItemPosition(layout.indexOf(edit))[:2],(5,4))
                    ids=getattr(w,mode+'_persistent_trail_edit')
                    self.assertEqual(layout.getItemPosition(layout.indexOf(ids))[:2],(6,1))
                    w.settings_scope_combo.setCurrentText('Trail '+mode);w.save_display_settings()
            with SettingsRoundtripTests.window(self,path) as w:
                for mode in ('before','after'):
                    self.assertEqual(w.trail_far_at(mode),40)
                    getattr(w,mode+'_trail_far_at_edit').clear()
                    self.assertIsNone(w.trail_far_at(mode))
                    w.settings_scope_combo.setCurrentText('Trail '+mode);w.save_display_settings()
                self.assertEqual(w.settings.value('display/trail_before_far_at'),'')

    def test_vector_preview_uses_shared_scale_and_updates_far_at_immediately(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(track_id=tid,frame=f,x=f*10,y=y,w=10,h=10,**{'class':'bee'})
            for tid,start,y in ((1,1,20),(2,11,40)) for f in range(start,22)])
        w.session.rebuild();w._annotation_revision+=1;w.selected_track_ids={1,2};w.current_frame=21
        w.trail_before_check.setChecked(True);w.trail_after_check.setChecked(False)
        w.before_trail_simple_check.setChecked(False);w.before_trail_frames_all_check.setChecked(True)
        w.before_start_width_spin.setValue(10);w.before_end_width_spin.setValue(2)
        for far_at in ('','5'):
            w.before_trail_far_at_edit.setText(far_at)
            trails=w.build_vector_trails(21)
            self.assertEqual(w.trail_shared_fade_distance('before',21),int(far_at or 20))
            self.assertEqual({t['track_id'] for t in trails},{1,2})
            for trail in trails:
                for (x, _), age, key in zip(trail['points'], trail['ages'], ('thickness', 'thickness_end')):
                    if np.isclose(x / 10, round(x / 10), atol=1e-6):
                        self.assertAlmostEqual(age, 21 - x / 10, places=5)
                    expected = 10 - 8 * min(1, age / int(far_at or 20))
                    self.assertAlmostEqual(trail[key], expected, places=5)

    def test_after_default_is_dot_and_an_explicit_solid_choice_is_honored(self):
        from PySide6.QtCore import QSettings
        w=self.w
        for platform in ('windows','macos','linux'):
            settings=QSettings(str(Path(__file__).parents[1]/f'settings.{platform}.ini'),QSettings.IniFormat)
            self.assertEqual(settings.value('display/trail_after_style'),'dot')
        w.trail_after_check.setChecked(True)
        w.after_style_edit.setCurrentText('solid')
        self.assertEqual(w.current_trail_render_config().after.line_style,'solid')
        w.after_style_edit.setCurrentText('wave')
        self.assertEqual(w.current_trail_render_config().after.line_style,'wave')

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
            batches, _ = w.tracking_input._pending_ribbon_batches()
            frames = np.concatenate([batch.vertices[:, 4:6] for batch in batches])
            np.testing.assert_array_equal(frames, [[2, 3], [3, 4], [7, 8], [8, 9]])
            w.canvas.set_annotation_canvas((120, 120), None)
            image = QImage(*w.canvas.size().toTuple(), QImage.Format.Format_RGBA8888_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            try:
                w.tracking_input.paint_trail(painter)
            finally:
                painter.end()
            self.assertTrue(any(image.constBits()[3::4]))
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
