import unittest
from unittest.mock import patch
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd

from tracking.tracking_models import TrackingBuffer, FrameIntervals
from tracking.trajectory_edit import redistribute_positions, redraw_positions, CurvePreview
from rendering.trail_shader import PendingTrailGeometry
from rendering.trail_overlay_store import TrailOverlayStore, TrailModeSpec, TrailRenderConfig, TrailEntityStyle, patch_entity_positions, _catmull_rom


class PipelineGeometryTests(unittest.TestCase):
    def test_local_center_patch_matches_a_full_compile_and_preserves_old_snapshot(self):
        df=pd.DataFrame([dict(frame=f,track_id=1,x=f*.1,y=np.sin(f*.1)) for f in range(1,1001) if not 600<=f<620])
        store=TrailOverlayStore()
        snapshot=store.compile_sources(df,{},revision=1)
        original=snapshot.automatic[1]
        updates={1:(1.,4.),333:(30.,8.),334:(32.,9.),599:(59.,6.),620:(62.,5.),1000:(100.,3.)}
        old=original.smooth_segments.copy()
        with patch('rendering.trail_overlay_store._catmull_rom',wraps=_catmull_rom) as smooth:
            actual=patch_entity_positions(original,updates)
        self.assertLessEqual(max(len(call.args[0]) for call in smooth.call_args_list),9)
        for frame,point in updates.items():df.loc[df.frame.eq(frame),['x','y']]=point
        expected=store.compile_sources(df,{},revision=1).automatic[1]
        np.testing.assert_allclose(actual.smooth_segments,expected.smooth_segments,atol=2e-5)
        np.testing.assert_array_equal(actual.raw_segments,expected.raw_segments)
        np.testing.assert_allclose(actual.raw_offsets,expected.raw_offsets,atol=2e-5)
        np.testing.assert_allclose(actual.smooth_offsets,expected.smooth_offsets,atol=2e-5)
        np.testing.assert_array_equal(original.smooth_segments,old)
        self.assertIs(actual.smooth_segment_frames,original.smooth_segment_frames)
        self.assertIsNone(patch_entity_positions(original,{610:(0.,0.)}))
        self.assertIsNone(patch_entity_positions(original,{333:None}))
        spec=TrailModeSpec(enabled=True,automatic_ids=(1,),automatic_styles={1:TrailEntityStyle((255,0,0),(0,0,255))})
        store.install_snapshot(snapshot)
        before=store.build_geometry(400,TrailRenderConfig(before=spec,shader=True)).shader_batches[0]
        store.install_snapshot(replace(snapshot,automatic={1:actual}))
        after=store.build_geometry(400,TrailRenderConfig(before=spec,shader=True)).shader_batches[0]
        self.assertNotEqual(before.key,after.key)

    def buffer(self):
        return TrackingBuffer(SimpleNamespace(track_rows=lambda _id: pd.DataFrame()), 1, 'bee', 'Auto')

    def test_incremental_intervals_match_reference_after_random_edits(self):
        rng=np.random.default_rng(8); intervals=FrameIntervals(); frames=set()
        from core.reviewer_core import contiguous_ranges
        for _ in range(1000):
            frame=int(rng.integers(1,300)); present=bool(rng.integers(0,2))
            frames.add(frame) if present else frames.discard(frame)
            intervals.set(frame,present)
            self.assertEqual(intervals.ranges,list(contiguous_ranges(sorted(frames))))

    def test_ranges_follow_delete_undo_redo_and_recovery_blocks_are_immutable(self):
        buffer=self.buffer()
        for frame in range(1,520):buffer.put(frame,dict(x=frame,y=5,w=9,h=9),'manual_box')
        frozen=buffer.frozen_blocks()
        buffer.delete_ranges([(20,30)])
        self.assertEqual(buffer.visible_intervals.ranges,[(1,19),(31,519)])
        buffer.undo()
        self.assertEqual(buffer.pending_intervals.ranges,[(1,519)])
        buffer.undo(redo=True)
        self.assertEqual(buffer.pending_intervals.ranges,[(1,19),(31,519)])
        buffer.put(2,dict(x=500,y=5,w=9,h=9),'manual_box')
        self.assertEqual(next(r['x'] for b in frozen for r in b if r['frame']==2),2)
        updated=buffer.frozen_blocks()
        self.assertIs(updated[-1],frozen[-1])

    def test_pending_shader_retains_untouched_blocks_and_removes_deleted_points(self):
        buffer=self.buffer()
        for f in range(1,520):buffer.put(f,dict(x=f,y=np.sin(f),w=9,h=9),'manual_box')
        geometry=PendingTrailGeometry(); spec=TrailModeSpec(enabled=True)
        color=TrailEntityStyle((255,0,0),(0,0,255))
        before=geometry.batches(buffer,spec,color)
        buffer.put(520,dict(x=520,y=0,w=9,h=9),'manual_box')
        after=geometry.batches(buffer,spec,color)
        self.assertEqual(before[0].key,after[0].key)
        self.assertIs(before[0].vertices,after[0].vertices)
        self.assertNotEqual(before[-1].key,after[-1].key)
        buffer.delete(258)
        deleted=geometry.batches(buffer,spec,color)
        for batch in deleted:
            self.assertFalse(np.any((batch.vertices[:,4]<258)&(batch.vertices[:,5]>258)))
        buffer.undo()
        geometry.batches(buffer,spec,color)
        self.assertIn(258,geometry.points)

    def test_shader_cpu_fallback_matches_legacy_trails_before_after_simple_and_ranges(self):
        df=pd.DataFrame([dict(frame=f,track_id=7,x=f,y=20+np.sin(f),w=9,h=9) for f in range(1,30)])
        store=TrailOverlayStore();store.install_snapshot(store.compile_sources(df,{},revision=4))
        spec=TrailModeSpec(enabled=True,automatic_ids=(7,),automatic_styles={7:TrailEntityStyle((255,33,0),(0,80,230))},
            near_alpha=231,far_alpha=17,near_width=3,far_width=.5,frame_limit=9,
            allowed_ranges=((2,27),),range_automatic_ids=(7,))
        for simple in (False,True):
            for mode in ('before','after'):
                config=TrailRenderConfig(**{mode:replace(spec,simple=simple)})
                expected=store.build_geometry(15,config)
                shader=store.build_geometry(15,replace(config,shader=True))
                again=store.build_geometry(16,replace(config,shader=True))
                self.assertIs(shader,again)
                actual=np.concatenate([b.cpu_instances(15) for b in shader.shader_batches])
                np.testing.assert_allclose(actual[:,:4],expected.segments)
                np.testing.assert_allclose(actual[:,4:8]*255,expected.colors,atol=1)
                np.testing.assert_allclose(actual[:,8],expected.widths,atol=1e-6)
                np.testing.assert_array_equal(actual[:,9],expected.styles)


class RedistributeTests(unittest.TestCase):
    def setUp(self):
        self.frames=np.arange(1,102)
        self.xy=np.column_stack((np.linspace(0,1,101)**2*100,np.zeros(101)))

    def test_zero_influence_exact_and_uniform_constant_arc_speed(self):
        np.testing.assert_array_equal(redistribute_positions(self.frames,self.xy,influence=0),self.xy)
        uniform=redistribute_positions(self.frames,self.xy)
        np.testing.assert_allclose(np.diff(uniform[:,0]),1)
        half=redistribute_positions(self.frames,self.xy,influence=.5)
        np.testing.assert_allclose(half,(uniform+self.xy)/2)

    def test_acceleration_and_ease_have_distinct_timing(self):
        accel=redistribute_positions(self.frames,self.xy,'Constant acceleration',acceleration=.8)
        speeds=np.diff(accel[:,0])
        self.assertTrue(np.all(np.diff(speeds)>0))
        np.testing.assert_allclose(np.diff(speeds),np.diff(speeds)[0],atol=1e-10)
        ease=redistribute_positions(self.frames,self.xy,'Ease in/out',endpoints='Stop')
        speeds=np.diff(ease[:,0])
        self.assertLess(speeds[0],speeds[len(speeds)//2]/10)
        self.assertLess(speeds[-1],speeds[len(speeds)//2]/10)
        self.assertTrue(np.all(speeds>0))

    def test_curvature_adds_time_near_bend_and_never_leaves_polyline(self):
        xy=np.vstack((np.column_stack((np.arange(51),np.zeros(51))),np.column_stack((np.full(50,50),np.arange(1,51)))))
        value=redistribute_positions(self.frames,xy,'Curvature-aware',turns=1)
        distance=np.linalg.norm(value-[50,0],axis=1)
        self.assertGreater(np.count_nonzero(distance<10),np.count_nonzero(np.linalg.norm(xy-[50,0],axis=1)<10))
        self.assertTrue(np.all(np.isclose(value[:,1],0)|np.isclose(value[:,0],50)))
        np.testing.assert_array_equal(value[[0,-1]],xy[[0,-1]])

    def test_presets_keep_membership_gaps_and_locked_points(self):
        frames=np.array([1,2,3,4,9,10,11,12,13])
        xy=np.column_stack((frames**2,np.zeros(len(frames))))
        for preset in ('Uniform speed','Constant acceleration','Ease in/out','Curvature-aware'):
            with self.subTest(preset=preset):
                value=redistribute_positions(frames,xy,preset,locked=(6,))
                self.assertEqual(value.shape,xy.shape)
                np.testing.assert_array_equal(value[[0,3,4,6,8]],xy[[0,3,4,6,8]])
                self.assertTrue(np.isfinite(value).all())

    def test_draw_direction_mouse_speed_and_local_undo(self):
        xy=np.column_stack((np.arange(9)*10,np.zeros(9)))
        stroke=np.array([[0,0],[40,60],[80,0]])
        values=redraw_positions(np.arange(1,10),xy,stroke)
        reverse=redraw_positions(np.arange(1,10),xy,stroke[::-1])
        np.testing.assert_array_equal(values,reverse)
        np.testing.assert_allclose(values[4],[40,60])
        np.testing.assert_array_equal(values[[0,-1]],xy[[0,-1]])
        dense=np.vstack([np.linspace(stroke[0],stroke[1],100),stroke[2]])
        np.testing.assert_allclose(redraw_positions(np.arange(1,10),xy,dense),values,atol=1e-8)
        preview=CurvePreview({i+1:dict(x=p[0],y=p[1],w=9,h=9) for i,p in enumerate(xy)},1,9)
        preview.set_positions(values)
        preview.undo()
        np.testing.assert_array_equal(np.array(list(preview.positions().values())),xy)
        preview.undo(redo=True)
        np.testing.assert_allclose(np.array(list(preview.positions().values())),values)

    def test_power_limited_is_not_a_preset(self):
        with self.assertRaises(ValueError):redistribute_positions(self.frames,self.xy,'Power-limited')

    def test_draw_preserves_small_bends_in_recorded_stroke(self):
        x=np.linspace(0,100,501)
        stroke=np.column_stack((x,.6*np.sin(x/3)))
        xy=np.column_stack((np.linspace(0,100,101),np.zeros(101)))
        distance=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(stroke,axis=0),axis=1))]
        expected=np.column_stack([np.interp(np.linspace(0,distance[-1],101),distance,stroke[:,i]) for i in (0,1)])
        value=redraw_positions(np.arange(1,102),xy,stroke,lock_endpoints=False)
        np.testing.assert_allclose(value,expected,atol=1e-9)


if __name__=='__main__':unittest.main()
