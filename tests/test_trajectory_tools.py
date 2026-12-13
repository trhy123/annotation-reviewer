import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import copy
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import patch
import cv2
import numpy as np
import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history
from PySide6.QtCore import Qt, QEvent, QPoint, QSettings
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from tracking.trajectory_edit import CurvePreview, smooth_positions, ordered_projection
from tracking.camera_tracking import CameraAnchorBuffer
import test_tracking_interactive as fixtures
from test_tracking_pose import pattern, scene
from ui.window import MainWindow


def rows(count=15):
    return {f:dict(frame=f,x=20.+f*4,y=50.+15*np.sin(f/3),w=9.,h=11.,**{'class':'hornet'}) for f in range(1,count+1)}


class CurveGeometryTests(unittest.TestCase):
    def test_soft_weights_follow_spatial_distance_instead_of_frame_distance(self):
        values=rows(9)
        for frame,x in enumerate((-100,5,55,60,0,-60,5,-55,100),1):
            values[frame].update(x=x,y=0.)
        curve=CurvePreview(values,1,9)
        reference=curve.soft_reference(5,20)
        original=curve.positions().copy()
        curve.begin_edit();curve.move_soft(reference,reference['origin']+(0,10));curve.end_edit()
        changed=curve.positions()
        self.assertAlmostEqual(changed[2][1],changed[7][1])
        self.assertAlmostEqual(changed[2][1],10*(1-.25)**6*(35*.25**2+18*.25+3)/3)
        self.assertEqual(changed[4],original[4])
        self.assertEqual(changed[5],(0.,10.))
        self.assertIsNone(curve.soft_reference(1,20))
        self.assertIsNone(curve.soft_reference(9,20))

    def test_soft_move_moves_neighbors_with_smooth_fixed_boundaries_and_undo(self):
        curve=CurvePreview(rows(31),1,31)
        original=curve.positions().copy()
        reference=curve.soft_reference(16,36)
        curve.begin_edit()
        curve.move_soft(reference,reference['origin']+(12,6))
        curve.move_soft(reference,reference['origin']+(18,9))
        curve.end_edit()
        changed=curve.positions()
        np.testing.assert_allclose(np.asarray(changed[16])-original[16],(18,9))
        self.assertGreater(changed[15][0]-original[15][0],0)
        self.assertLess(changed[15][0]-original[15][0],18)
        displacements=[changed[f][0]-original[f][0] for f in range(16,26)]
        self.assertTrue(all(a>=b for a,b in zip(displacements,displacements[1:])))
        self.assertLess(displacements[5],displacements[0]/2)
        self.assertLess(displacements[-2],displacements[0]*.02)
        for frame in (1,6,26,31):
            np.testing.assert_allclose(changed[frame],original[frame])
        self.assertGreater(changed[10][0]-original[10][0],0)
        self.assertLess(changed[10][0]-original[10][0],18)
        self.assertEqual(len(curve.undo_steps),1)
        curve.undo()
        np.testing.assert_allclose(list(curve.positions().values()),list(original.values()))
        curve.undo(redo=True)
        np.testing.assert_allclose(curve.positions()[16],changed[16])

    def test_soft_move_respects_window_locks_and_missing_frame_gaps(self):
        values=rows(40);values.pop(23)
        curve=CurvePreview(values,1,40,scope=(8,30))
        curve.add_anchor(12);curve.anchors[12]['locked']=True
        original=curve.positions().copy()
        reference=curve.soft_reference(17,50)
        self.assertEqual((reference['first'],reference['last']),(12,22))
        curve.begin_edit();curve.move_soft(reference,reference['origin']+(20,0));curve.end_edit()
        for frame in (1,8,12,22,24,30,40):
            np.testing.assert_allclose(curve.positions()[frame],original[frame])
        with self.assertRaises(ValueError):
            curve.soft_reference(12,10)

    def test_window_and_preview_history_follow_picture_reconciliation(self):
        original=rows(30)
        for frame,row in original.items():
            row['_picture_refs']=[(('frame',),{'ordinal':frame})]
        curve=CurvePreview(original,1,30,scope=(2,8))
        curve.add_anchor(5);curve.move(5,'point',(50,90))
        curve.set_scope(12,18)
        mapped=curve.remapped(lambda ref:ref['ordinal']+10)
        self.assertEqual(mapped.scope,(22,28))
        self.assertEqual(mapped.edit_frames,list(range(22,29)))
        self.assertEqual(mapped.positions()[15],(50.,90.))
        self.assertTrue(mapped.undo())
        self.assertEqual(mapped.scope,(22,28))
        self.assertEqual(mapped.positions()[15],(original[5]['x'],original[5]['y']))

    def test_moving_window_keeps_edits_and_undo_across_windows(self):
        curve=CurvePreview(rows(30),1,30,scope=(2,8))
        curve.add_anchor(5);curve.move(5,'point',(50,90))
        first=curve.positions()[5]
        curve.set_scope(12,18)
        self.assertEqual(curve.edit_frames,list(range(12,19)))
        self.assertEqual(curve.positions()[5],first)
        curve.add_anchor(15);curve.move(15,'point',(90,110))
        second=curve.positions()[15]
        curve.set_scope(22,28)
        self.assertTrue(curve.undo())
        self.assertEqual(curve.scope,(22,28))
        self.assertEqual(curve.positions()[5],first)
        self.assertEqual(curve.positions()[15],tuple(curve.original[curve.index[15]]))
        self.assertTrue(curve.undo(redo=True))
        self.assertEqual(curve.scope,(22,28))
        self.assertEqual(curve.positions()[15],second)
        before=curve.positions()
        curve.set_positions(curve.edit_positions()+[0,3])
        for frame in list(range(1,22))+[29,30]:
            self.assertEqual(curve.positions()[frame],before[frame])
        self.assertIn(5,curve.changed_positions())
        self.assertIn(15,curve.changed_positions())
        curve.set_scope(100,110)
        self.assertEqual(curve.edit_frames,[])
        self.assertEqual(curve.edit_anchors,{})

    def test_initial_preview_preserves_every_coordinate(self):
        original=rows()
        curve=CurvePreview(original,1,15)
        self.assertFalse(curve.changed_positions())
        for f,p in curve.positions().items():
            np.testing.assert_array_equal(p,(original[f]['x'],original[f]['y']))

    def test_one_drag_many_updates_is_one_delta_undo(self):
        original=rows()
        curve=CurvePreview(original,1,15)
        curve.add_anchor(8)
        initial=copy.deepcopy(curve.positions())
        count=len(curve.undo_steps)
        curve.begin_edit()
        for y in range(55,80): curve.move(8,'point',(52,y))
        curve.end_edit()
        self.assertEqual(len(curve.undo_steps),count+1)
        changed=copy.deepcopy(curve.positions())
        curve.undo()
        self.assertEqual(curve.positions(),initial)
        curve.undo(redo=True)
        self.assertEqual(curve.positions(),changed)
        self.assertLess(len(curve.undo_steps[-1][0]),len(original))

    def test_drag_line_into_sharp_turn_retains_frames_and_endpoints(self):
        original={f:dict(frame=f,x=10.*f,y=40.,w=9,h=9) for f in range(1,10)}
        curve=CurvePreview(original,1,9)
        curve.begin_edit();curve.add_anchor(5);curve.move(5,'point',(50,90));curve.end_edit()
        self.assertEqual(set(curve.positions()),set(original))
        self.assertEqual(curve.positions()[5],(50.,90.))
        self.assertEqual(curve.positions()[1],(10.,40.))
        self.assertGreater(curve.positions()[4][1],40)
        curve.undo()
        self.assertFalse(curve.changed_positions())

    def test_gap_endpoints_do_not_deform_disconnected_segment(self):
        original=rows()
        original={f:r for f,r in original.items() if f not in (6,7,8)}
        curve=CurvePreview(original,1,15)
        curve.move(1,'outgoing',(80,120))
        for f in range(9,16):
            self.assertEqual(curve.positions()[f],(original[f]['x'],original[f]['y']))
        self.assertEqual(set(curve.positions()),set(original))

    def test_explicit_fill_retains_frame_metadata_without_mutating_input(self):
        original={f:r for f,r in rows().items() if f in (1,5,9)}
        curve=CurvePreview(original,1,9,fill=True)
        self.assertEqual(curve.frames,list(range(1,10)))
        self.assertEqual(curve.added,{2,3,4,6,7,8})
        self.assertEqual(set(original),{1,5,9})
        self.assertEqual(curve.rows[3]['w'],9)

    def test_fill_and_anchor_edits_keep_disjoint_scope(self):
        original = {f: row for f, row in rows().items() if f not in (4, 6, 8, 10)}
        curve = CurvePreview(original, 2, 11, fill=True, ranges=[(2,5), (7,9), (11,11)])
        self.assertEqual(curve.frames, [2,3,4,5,7,8,9,11])
        self.assertEqual(curve.added, {4,8})
        curve.move(11, 'point', (65,75))
        self.assertEqual(curve.changed_positions()[11], (65.,75.))
        self.assertEqual(set(curve.changed_positions()), {4,8,11})

    def test_smooth_handles_are_collinear_corner_handles_independent(self):
        curve=CurvePreview(rows(),1,15)
        curve.add_anchor(8);curve.set_anchor_kind('Smooth')
        curve.move(8,'outgoing',(65,80))
        a=curve.anchors[8]
        incoming,outgoing=a['incoming']-a['point'],a['outgoing']-a['point']
        self.assertAlmostEqual(float(incoming[0]*outgoing[1]-incoming[1]*outgoing[0]),0.,places=6)
        curve.set_anchor_kind('Corner')
        incoming=a['incoming'].copy()
        curve.move(8,'outgoing',(55,100))
        np.testing.assert_array_equal(a['incoming'],incoming)

    def test_locked_control_survives_move_and_bulk_fit(self):
        curve=CurvePreview(rows(),1,15)
        curve.add_anchor(8);curve.set_locked(True)
        point=curve.positions()[8]
        curve.move(8,'point',(0,0))
        self.assertEqual(curve.positions()[8],point)
        curve.set_positions(curve.original+10)
        self.assertEqual(curve.positions()[8],point)

    def test_monotone_projection_never_reverses_on_crossing(self):
        t=np.linspace(0,2*np.pi,128)
        path=np.column_stack((np.sin(t),np.sin(2*t)))
        target=path[::3]+.02
        projected=ordered_projection(target,path)
        indices=[int(np.argmin(np.linalg.norm(path-p,axis=1))) for p in projected]
        self.assertTrue(all(a<=b for a,b in zip(indices,indices[1:])))
        np.testing.assert_array_equal(projected[0],path[0])
        np.testing.assert_array_equal(projected[-1],path[-1])

    def test_each_smoothing_method_preserves_count_endpoints_and_maximum_shift(self):
        n=101; frames=np.arange(1,n+1); xy=np.column_stack((frames,np.sin(frames/10)+(-1.)**frames*2))
        for method in ('Median','Savitzky-Golay','Smoothing spline','Simplify controls'):
            with self.subTest(method=method):
                value=smooth_positions(frames,xy,method,window=7,strength=10,tolerance=3,max_deviation=1,preserve_corners=False)
                self.assertEqual(value.shape,xy.shape)
                np.testing.assert_array_equal(value[[0,-1]],xy[[0,-1]])
                self.assertLessEqual(np.max(np.linalg.norm(value-xy,axis=1)),1.000001)
                self.assertLess(np.std(np.diff(value[:,1])),np.std(np.diff(xy[:,1])))

    def test_smoothing_respects_gaps_locked_points_and_short_segments(self):
        frames=np.array([1,2,3,8,9,10,11,12])
        xy=np.column_stack((frames,[0,50,0,10,15,50,15,10]))
        value=smooth_positions(frames,xy,'Smoothing spline',strength=10,locked=(5,),preserve_corners=False)
        np.testing.assert_array_equal(value[:3],xy[:3])
        np.testing.assert_array_equal(value[5],xy[5])

    def test_removing_control_can_be_undone(self):
        curve=CurvePreview(rows(),1,15)
        curve.add_anchor(8);before=copy.deepcopy(curve.positions())
        curve.remove_anchor(8);curve.undo()
        self.assertEqual(curve.positions(),before)

    def test_remove_control_connects_neighbours_with_a_straight_segment(self):
        original={f:dict(frame=f,x=10.*f,y=40.,w=9,h=9) for f in range(1,10)}
        curve=CurvePreview(original,1,9)
        curve.add_anchor(5);curve.move(5,'point',(50,100))
        curve.remove_anchor(5)
        np.testing.assert_allclose([p[1] for p in curve.positions().values()],40.)
        curve.undo()
        self.assertEqual(curve.positions()[5],(50.,100.))

    def test_remove_control_smooths_bridge_without_using_removed_position(self):
        original={f:dict(frame=f,x=10.*f,y=40.+f*f,w=9,h=9) for f in range(1,10)}
        results=[]
        for removed in ((50,160),(10,-200)):
            curve=CurvePreview(original,1,9)
            curve._rebuild_anchors(1000)
            for frame in (3,5,7): curve.add_anchor(frame)
            curve.move(5,'point',removed)
            before=curve.positions()
            a,b=curve.anchors[3],curve.anchors[7]
            left,right=a['point']-a['incoming'],b['outgoing']-b['point']
            curve.remove_anchor(5)
            a,b=curve.anchors[3],curve.anchors[7]
            for old,new in ((left,a['outgoing']-a['point']),(right,b['point']-b['incoming'])):
                self.assertAlmostEqual(float(old[0]*new[1]-old[1]*new[0]),0,places=7)
                self.assertGreater(float(old@new),0)
            positions=curve.positions()
            for frame in (1,2,8,9): self.assertEqual(positions[frame],before[frame])
            chord=(a['point']+b['point'])/2
            self.assertGreater(np.linalg.norm(np.array(positions[5])-chord),.1)
            results.append(positions)
            self.assertTrue(curve.undo())
            self.assertEqual(curve.positions(),before)
        self.assertEqual(results[0],results[1])

    def test_remove_only_interior_control_retains_endpoint_directions(self):
        original={f:dict(frame=f,x=10.*f,y=40.+f*f,w=9,h=9) for f in range(1,10)}
        curve=CurvePreview(original,1,9)
        curve._rebuild_anchors(1000);curve.add_anchor(5)
        curve.move(5,'point',(10,250));curve.remove_anchor(5)
        chord=(np.array(curve.positions()[1])+curve.positions()[9])/2
        self.assertGreater(np.linalg.norm(np.array(curve.positions()[5])-chord),1)
        self.assertEqual(curve.positions()[1],(10.,41.))
        self.assertEqual(curve.positions()[9],(90.,121.))


class TrajectoryGuiTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls:setattr(cls,'app',QApplication.instance() or QApplication([])))
    setUp=fixtures.TrackingInteractiveTests.setUp
    tearDown=fixtures.TrackingInteractiveTests.tearDown
    mouse=fixtures.TrackingInteractiveTests.mouse
    populate=fixtures.TrackingInteractiveTests.populate

    def setup_curve(self):
        self.populate()
        self.panel.curve_start.setValue(1);self.panel.curve_end.setValue(9)
        self.ctrl.start_curve()
        return self.ctrl.curve_preview

    def test_camera_compensated_curve_aligns_with_trail_and_commits_in_source(self):
        w, ctrl = self.window, self.ctrl
        ctrl.cancel()
        reference = {f: (35. + f * 12, 50.) for f in range(1, 6)}
        offsets = {f: (2 * f, dy) for f, dy in enumerate((0, 9, -7, 4, 12), 1)}
        w.session.base_df = pd.DataFrame([
            dict(frame=f, track_id=1, x=x + offsets[f][0], y=y + offsets[f][1], w=9., h=11.,
                 **{'class': 'bee'})
            for f, (x, y) in reference.items()
        ])
        w.session.rebuild()
        w.active_track_id = 1
        w.id_edit.setText('1')
        w.all_frames_check.setChecked(False)
        w.range_edit.setText('1-5')
        w.camera_motion_keyframes = {}
        w.camera_motion_by_frame = {f: dict(active=True, dx=dx, dy=dy) for f, (dx, dy) in offsets.items()}
        self.panel.curve_start.setValue(1)
        self.panel.curve_end.setValue(5)
        with patch.object(w.camera_motion_enable_check, 'isChecked', return_value=True) as camera_enabled:
            ctrl.start_curve()
            preview = ctrl.curve_preview
            self.assertIsNotNone(preview)
            np.testing.assert_allclose(preview.edit_positions(), list(reference.values()))
            w.current_frame = 2
            for expanded in (False, True):
                with self.subTest(expanded=expanded):
                    dx, dy = offsets[2]
                    transform = np.array([[1, 0, 18-dx], [0, 1, 20-dy], [0, 0, 1]]) if expanded else None
                    w.canvas.set_coordinate_transform(transform)
                    w.tracking_input.update_curve_geometry()
                    expected = [w.tracking_input.point(x + dx, y + dy) for x, y in reference.values()]
                    np.testing.assert_allclose(w.tracking_input.curve_screen_points[:, 1:],
                                               [(p.x(), p.y()) for p in expected], atol=1)

            camera_enabled.return_value = False
            w.canvas.set_coordinate_transform(None)
            w.tracking_input.update_curve_geometry()
            raw_points = [w.tracking_input.point(x + offsets[f][0], y + offsets[f][1])
                          for f, (x, y) in reference.items()]
            np.testing.assert_allclose(w.tracking_input.curve_screen_points[:, 1:],
                                       [(p.x(), p.y()) for p in raw_points], atol=1)
            camera_enabled.return_value = True
            w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
            w.edit_tabs.setCurrentWidget(w.trajectory_panel)
            preview.add_anchor(3)
            x, y = reference[3]
            dx, dy = offsets[2]
            self.mouse(QEvent.MouseButtonPress, x + dx, y + dy)
            self.mouse(QEvent.MouseMove, x + dx, y + dy + 10)
            self.mouse(QEvent.MouseButtonRelease, x + dx, y + dy + 10)
            np.testing.assert_allclose(preview.positions()[3], (x, y + 10), atol=.5)
            ctrl.apply_curve()
        result = w.session.frame_rows(3).iloc[0]
        np.testing.assert_allclose((result.x, result.y), (x + offsets[3][0], y + 10 + offsets[3][1]), atol=.5)
        self.assertEqual((result.w, result.h), (9., 11.))

    def test_soft_endpoint_uses_ordinary_edit_without_disabling_soft(self):
        curve=self.setup_curve();w=self.window;tp=w.trajectory_panel
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(tp)
        tp.soft_move.setChecked(True)
        self.mouse(QEvent.MouseButtonPress,*curve.positions()[1])
        self.assertEqual(w.tracking_input.curve_drag,(1,'point'))
        self.mouse(QEvent.MouseMove,35,65)
        self.mouse(QEvent.MouseButtonRelease,35,65)
        self.assertTrue(tp.soft_move.isChecked())
        np.testing.assert_allclose(curve.positions()[1],(35,65),atol=1)
        self.assertEqual(len(curve.undo_steps),1)

    def test_programmatic_selection_refreshes_preview_for_all_scope_combinations(self):
        self.populate();w=self.window;tp=w.trajectory_panel
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(tp)
        for window,all_frames,first,last,ready in ((True,False,'','',True),(False,True,'','',True),
                (False,False,'1','',False),(False,False,'1','9',True)):
            tp.whole_curve.setChecked(window);w.all_frames_check.setChecked(all_frames)
            tp.curve_start.setText(first);tp.curve_end.setText(last)
            w.selected_track_ids=set();w.set_selection_id_edit_text(force=True)
            self.assertFalse(tp.edit_curve.isEnabled())
            w.active_track_id=None
            w.selected_track_ids={1};w.set_selection_id_edit_text(force=True)
            self.assertEqual(tp.edit_curve.isEnabled(),ready)
            if ready:
                tp.edit_curve.click()
                self.assertIsNotNone(self.ctrl.curve_preview)
                self.assertTrue(tp.edit_curve.isEnabled());self.assertTrue(tp.edit_curve.isChecked())
                tp.edit_curve.click()
                self.assertIsNone(self.ctrl.curve_preview)
                self.assertTrue(tp.edit_curve.isEnabled());self.assertFalse(tp.edit_curve.isChecked())

    def test_soft_move_canvas_drag_is_one_undo_step_and_moves_adjacent_points(self):
        curve=self.setup_curve();w=self.window;tp=w.trajectory_panel
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(tp)
        tp.soft_move.setChecked(True);tp.soft_radius.setValue(20)
        original=curve.positions().copy()
        self.mouse(QEvent.Type.MouseButtonPress,*original[5])
        self.assertEqual(w.tracking_input.curve_drag[1],'soft')
        self.mouse(QEvent.Type.MouseMove,original[5][0]+10,original[5][1]+8)
        self.mouse(QEvent.Type.MouseButtonRelease,original[5][0]+10,original[5][1]+8)
        np.testing.assert_allclose(np.asarray(curve.positions()[5])-original[5],(10,8),atol=.5)
        self.assertGreater(curve.positions()[4][1],original[4][1])
        self.assertEqual(len(curve.undo_steps),1)
        np.testing.assert_allclose(curve.positions()[1],original[1])
        curve.undo();np.testing.assert_allclose(curve.positions()[5],original[5])

    def pump(self,condition):
        end=time.monotonic()+10
        while not condition() and time.monotonic()<end:
            self.app.processEvents();time.sleep(.005)
        self.assertTrue(condition(),'background operation timed out')

    def test_hover_default_color_label_and_timeline_marker(self):
        self.populate()
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.window.current_frame=9
        self.window.trail_before_check.setChecked(True)
        self.window.before_trail_simple_check.setChecked(True)
        self.window.before_apply_color_all_check.setChecked(True)
        self.window.before_start_color.setRgb(80,130,190)
        self.mouse(QEvent.Type.MouseMove,50,60)
        interaction=self.window.tracking_input
        self.assertTrue(self.panel.pick_trail.isChecked())
        self.assertEqual(interaction.hover_label,'bee 1 (4)')
        ring,text=interaction.hover_colors()
        self.assertEqual(ring.getRgb()[:3],self.window.id_rgb(1))
        self.assertEqual(text.getRgb()[:3],(80,130,190))
        self.assertEqual(self.window._trajectory_marker.frame,4)
        self.panel.pick_trail.setChecked(False)
        self.assertIsNone(self.window._trajectory_marker.frame)

    def test_gradient_label_interpolates_hover_frame(self):
        self.populate()
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.window.current_frame=9
        self.window.trail_before_check.setChecked(True)
        self.window.before_trail_simple_check.setChecked(False)
        self.window.before_apply_color_all_check.setChecked(True)
        self.window.before_start_color.setRgb(0,0,0);self.window.before_end_color.setRgb(200,160,80)
        self.window.trail_color_bucket_spin.setValue(1)
        self.mouse(QEvent.Type.MouseMove,50,60)
        self.assertEqual(self.window.tracking_input.hover_colors()[1].getRgb()[:3],(125,100,50))

    def test_ctrl_temporarily_suspends_trail_hover_and_picking(self):
        self.populate()
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.window.current_frame=9
        self.window.trail_before_check.setChecked(True)
        self.window.show()
        self.app.processEvents()
        interaction=self.window.tracking_input
        self.mouse(QEvent.Type.MouseMove,50,60)
        self.assertEqual(interaction.hover_point[1],4)
        press=QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_Control,Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(interaction.eventFilter(self.window.canvas,press))
        self.assertIsNone(interaction.hover_point)
        self.assertIsNone(self.window._trajectory_marker.frame)
        self.assertTrue(self.panel.pick_trail.isChecked())
        self.mouse(QEvent.Type.MouseMove,50,60,Qt.KeyboardModifier.ControlModifier)
        self.assertIsNone(interaction.hover_point)
        with patch.object(self.window,'seek_frame') as seek:
            self.assertFalse(self.mouse(QEvent.Type.MouseButtonPress,50,60,Qt.KeyboardModifier.ControlModifier))
        seek.assert_not_called()
        point=interaction.point(50,60)
        screen=self.window.canvas.mapToGlobal(QPoint(round(point.x()),round(point.y())))
        release=QKeyEvent(QEvent.Type.KeyRelease,Qt.Key.Key_Control,Qt.KeyboardModifier.NoModifier)
        with patch('ui.tracking_interaction.QCursor.pos',return_value=screen):
            self.assertFalse(interaction.eventFilter(self.window.canvas,release))
            self.assertIsNone(interaction.hover_point)
            self.assertTrue(interaction.pick_resume_timer.isActive())
            interaction.pick_resume_timer.stop()
            interaction.resume_trail_pick()
        self.assertEqual(interaction.hover_point[1],4)
        self.assertTrue(self.panel.pick_trail.isChecked())
        self.panel.pick_trail.setChecked(False)
        interaction.eventFilter(self.window.canvas,press)
        with patch('ui.tracking_interaction.QCursor.pos',return_value=screen):
            interaction.eventFilter(self.window.canvas,release)
        self.assertFalse(self.panel.pick_trail.isChecked())
        self.assertIsNone(interaction.hover_point)

    def test_window_toggle_preserves_partial_endpoints(self):
        self.populate()
        self.window.active_track_id = 1
        self.window.id_edit.setText('1')
        tp = self.window.trajectory_panel
        tp.curve_start.setValue(3);tp.curve_end.setValue(7)
        tp.whole_curve.click()
        self.assertEqual(self.window.trajectory_range(),(1,100))
        self.assertTrue(tp.whole_curve.isChecked())
        tp.whole_curve.click()
        self.assertEqual((tp.curve_start.value(),tp.curve_end.value()),(3,7))
        self.assertIsNone(self.ctrl.curve_preview)

    def test_window_without_id_or_endpoints_updates_band_before_preview(self):
        w=self.window;tp=w.trajectory_panel
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(tp)
        w.active_track_id=None;w.selected_track_ids.clear();w.id_edit.clear()
        tp.curve_start.clear();tp.curve_end.clear()
        w.session.total_frames=2000;w.current_frame=1000
        w.update_tracking_controls()
        self.assertTrue(tp.whole_curve.isEnabled())
        self.assertFalse(tp.edit_curve.isEnabled())
        tp.whole_curve.click()
        self.assertEqual(w.slider.extra_bands[0][0],[(500,1500)])
        tp.whole_curve.radius=200;tp.whole_curve.radiusChanged.emit(200)
        self.assertEqual(w.slider.extra_bands[0][0],[(800,1200)])
        w.current_frame=1500;w.update_trajectory_window()
        self.assertEqual(w.slider.extra_bands[0][0],[(1300,1700)])
        self.assertIsNone(self.ctrl.curve_preview)

    def test_window_radius_editor_and_navigation_keep_preview_changes(self):
        self.populate();w=self.window;tp=w.trajectory_panel
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(tp);w.show();self.app.processEvents()
        w.active_track_id=1;w.selected_track_ids={1};w.id_edit.setText('1')
        w.update_tracking_controls()
        tp.whole_curve.click();tp.edit_curve.click()
        preview=self.ctrl.curve_preview
        self.assertIsNotNone(preview)
        QTest.mouseDClick(tp.whole_curve,Qt.MouseButton.LeftButton)
        QTest.mouseRelease(tp.whole_curve,Qt.MouseButton.LeftButton)
        self.assertTrue(tp.whole_curve.editor.isVisible())
        tp.whole_curve.editor.setText('2')
        QTest.keyClick(tp.whole_curve.editor,Qt.Key.Key_Return)
        self.assertEqual(tp.whole_curve.text(),'<2>')
        self.assertTrue(tp.whole_curve.isChecked())
        self.assertIs(self.ctrl.curve_preview,preview)
        self.assertEqual(preview.edit_frames,[1,2,3])
        preview.add_anchor(2);preview.move(2,'point',(42,85))
        changed=preview.positions()[2]
        w.set_navigation_widgets_to_frame(8)
        self.assertEqual(preview.edit_frames,[6,7,8,9])
        self.assertEqual(preview.positions()[2],changed)
        w.tracking_input.update_curve_geometry()
        self.assertEqual(list(w.tracking_input.curve_frame_index),[6,7,8,9])
        self.assertEqual(set(preview.edit_anchors)-set(preview.edit_frames),set())
        w.all_frames_check.setChecked(True)
        self.assertIs(self.ctrl.curve_preview,preview)
        with patch.object(preview,'positions',side_effect=AssertionError('whole trajectory rebuilt during navigation')):
            w.set_navigation_widgets_to_frame(7)
            w.tracking_input.update_curve_geometry()
        preview.add_anchor(8);preview.move(8,'point',(72,90))
        self.ctrl.apply_curve()
        self.assertIsNone(self.ctrl.curve_preview)
        self.assertAlmostEqual(w.session.frame_rows(2).iloc[0].y,85)
        self.assertAlmostEqual(w.session.frame_rows(8).iloc[0].y,90)

    def test_tracking_controls_do_not_merge_the_whole_buffer_for_trajectory_scope(self):
        self.populate();w=self.window
        w.active_track_id=1;w.id_edit.setText('1');w.all_frames_check.setChecked(True)
        with patch.object(self.ctrl.buffer,'merged_rows',side_effect=AssertionError('full pending trajectory copied')):
            w.update_tracking_controls()
            self.assertEqual(w.trajectory_range(),(1,9))

    def test_preview_is_explicit_and_button_state_follows_discard_and_apply(self):
        self.populate()
        w=self.window;tp=w.trajectory_panel
        w.active_track_id=1;w.id_edit.setText('1')
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(tp)
        tp.tool.setCurrentText('Smooth')
        tp.curve_start.setValue(1);tp.curve_end.setValue(9)
        self.assertFalse(w._trajectory_smooth_timer.isActive())
        self.assertIsNone(self.ctrl.curve_preview)
        tp.tool.setCurrentText('Edit')
        tp.edit_curve.click()
        self.assertIsNotNone(self.ctrl.curve_preview)
        self.assertEqual(tp.edit_curve.text(),'Discard')
        self.assertTrue(tp.edit_curve.isChecked())
        self.assertTrue(tp.apply_curve.isChecked())
        self.ctrl.curve_preview.move(5 if 5 in self.ctrl.curve_preview.anchors else 1,'point',(55,80))
        tp.apply_curve.click()
        self.assertIsNone(self.ctrl.curve_preview)
        self.assertFalse(tp.apply_curve.isEnabled())
        self.assertFalse(tp.apply_curve.isChecked())
        self.assertEqual(tp.edit_curve.text(),'Preview')
        tp.curve_end.setValue(8)
        self.assertFalse(w._trajectory_smooth_timer.isActive())
        tp.edit_curve.click();tp.edit_curve.click()
        self.assertIsNone(self.ctrl.curve_preview)

    def test_empty_public_id_disables_and_exits_preview(self):
        self.populate();w=self.window;tp=w.trajectory_panel
        w.active_track_id=1;w.id_edit.setText('1')
        tp.curve_start.setValue(1);tp.curve_end.setValue(9)
        tp.edit_curve.click()
        self.assertIsNotNone(self.ctrl.curve_preview)
        w.id_edit.clear()
        self.assertIsNone(self.ctrl.curve_preview)
        self.assertFalse(tp.edit_curve.isEnabled())
        self.assertFalse(tp.edit_curve.isChecked())

    def test_clearing_selection_exits_preview_even_when_field_signals_are_blocked(self):
        self.populate();w=self.window
        w.active_track_id=1;w.id_edit.setText('1')
        w.trajectory_panel.curve_start.setValue(1);w.trajectory_panel.curve_end.setValue(9)
        w.trajectory_panel.edit_curve.click()
        with patch.object(w,'show_frame'):
            w.clear_selection()
        self.assertIsNone(self.ctrl.curve_preview)
        self.assertFalse(w.trajectory_panel.edit_curve.isEnabled())

    def test_preview_double_click_seeks_and_keeps_editing_state(self):
        self.populate();w=self.window;tp=w.trajectory_panel
        w.active_track_id=1;w.id_edit.setText('1')
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(tp)
        tp.curve_start.setValue(1);tp.curve_end.setValue(9);tp.edit_curve.click()
        curve=self.ctrl.curve_preview
        w.frame_cache[5]=scene(pattern())
        self.mouse(QEvent.Type.MouseButtonDblClick,55,60)
        self.assertEqual(w.current_frame,5)
        self.assertIs(self.ctrl.curve_preview,curve)
        self.assertTrue(tp.edit_curve.isChecked())
        self.assertTrue(tp.apply_curve.isEnabled())

    def test_preview_hover_and_double_click_ignore_display_picking_settings(self):
        curve=self.setup_curve();w=self.window
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.trajectory_panel)
        w.pick_trail_check.setChecked(False);w.pick_progress_check.setChecked(False)
        self.mouse(QEvent.Type.MouseMove,55,60)
        self.assertEqual(w.tracking_input.preview_hover,5)
        self.assertEqual(w._preview_trajectory_marker.frame,5)
        self.assertEqual(w._preview_trajectory_marker.color.getRgb()[:3],(255,130,40))
        with patch.object(w,'seek_frame') as seek:
            self.assertTrue(self.mouse(QEvent.Type.MouseButtonDblClick,55,60))
            seek.assert_called_once_with(5)
        w.slider.frameHovered.emit(7)
        self.assertEqual(w.tracking_input.preview_hover,7)
        self.assertIsNone(w.tracking_input.hover_point)
        self.assertEqual(w._preview_trajectory_marker.frame,7)
        w.slider.hoverLeft.emit()
        self.assertIsNone(w.tracking_input.preview_hover)
        w.trajectory_panel.tool.setCurrentText('Draw')
        with patch.object(w,'seek_frame') as seek:
            self.assertTrue(self.mouse(QEvent.Type.MouseButtonDblClick,55,60))
            seek.assert_not_called()

    def test_default_picking_yields_to_existing_canvas_edit_tools(self):
        self.populate();self.window.current_frame=9;self.window.trail_before_check.setChecked(True)
        for owner,attribute,value in ((self.window,'setting_camera_motion_anchor',True),
                                      (self.window,'scale_edit_active',True),
                                      (self.window,'picking_marker_key','origin'),
                                      (self.window.canvas,'draw_mode',True)):
            with self.subTest(tool=attribute), patch.object(owner,attribute,value):
                self.assertFalse(self.mouse(QEvent.Type.MouseButtonPress,50,60))

    def test_untouched_preview_apply_has_no_command(self):
        self.setup_curve()
        before=len(self.window.session.commands)
        self.ctrl.apply_curve()
        self.assertEqual(len(self.window.session.commands),before)
        self.assertIsNone(self.ctrl.curve_preview)

    def test_preview_local_undo_then_one_history_apply(self):
        curve=self.setup_curve()
        self.ctrl.finish()  # must not commit while preview active
        curve.begin_edit();curve.add_anchor(5);curve.move(5,'point',(55,100));curve.end_edit()
        self.window.undo()
        self.assertFalse(curve.changed_positions())
        self.window.redo()
        self.assertEqual(curve.positions()[5],(55.,100.))
        # Commit preexisting pending marks first; curve itself is one extra command.
        count=len(self.window.session.commands)
        self.ctrl.apply_curve()
        self.assertEqual(len(self.window.session.commands),count+2)
        self.window.undo()
        self.assertAlmostEqual(self.window.session.frame_rows(5).iloc[0].y,60)

    def test_common_range_preview_commits_incrementally_with_progress(self):
        w, ctrl = self.window, self.ctrl
        ctrl.cancel()
        w.session.base_df = pd.DataFrame([dict(row, track_id=1, interpolated=int(f in (5,7)))
                                          for f, row in rows(9).items()])
        w.session.rebuild()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentIndex(0)
        w.id_edit.setText('1')
        w.all_frames_check.setChecked(False)
        w.range_edit.setText('2-4,6,8-9')
        tp = w.trajectory_panel
        w.edit_tabs.setCurrentWidget(tp)
        self.assertTrue(tp.edit_curve.isEnabled())
        tp.edit_curve.click()
        preview = ctrl.curve_preview
        self.assertEqual(preview.edit_frames, [2,3,4,6,8,9])
        values = preview.edit_positions()
        values[2:4, 1] = [95, 100]
        preview.set_positions(values)
        apply_edit = w.run_session_edit
        before = w.session.working_df.set_index('frame')['y'].copy()
        materialized = w.session.working_df

        def apply(method, command):
            self.assertEqual(method, 'add_command')
            self.assertFalse(w.processing_bar.isHidden())
            return apply_edit(method, command)

        with patch.object(w, 'run_session_edit', side_effect=apply) as runner:
            ctrl.apply_curve()
        runner.assert_called_once()
        self.assertTrue(w.processing_bar.isHidden())
        self.assertTrue(w.session.last_incremental)
        pd.testing.assert_series_equal(materialized.set_index('frame')['y'], before)
        after = w.session.working_df.set_index('frame')['y'].copy()
        np.testing.assert_allclose(after.loc[[1,5,7]], before.loc[[1,5,7]])
        self.assertEqual(after.loc[[4,6]].tolist(), [95,100])
        w.session.undo()
        np.testing.assert_allclose(w.session.working_df.set_index('frame')['y'], before)
        w.session.redo()
        np.testing.assert_allclose(w.session.working_df.set_index('frame')['y'], after)

    def test_drag_middle_point_creates_control_and_one_preview_step(self):
        curve=self.setup_curve()
        self.mouse(QEvent.Type.MouseButtonPress,55,60)
        self.mouse(QEvent.Type.MouseMove,55,90)
        self.mouse(QEvent.Type.MouseMove,55,100)
        self.mouse(QEvent.Type.MouseButtonRelease,55,100)
        self.assertEqual(len(curve.undo_steps),1)
        self.assertAlmostEqual(curve.positions()[5][1],100,delta=.3)
        self.window.undo()
        self.assertFalse(curve.changed_positions())

    def test_initial_handles_can_be_dragged_without_moving_anchor_first(self):
        curve=self.setup_curve()
        frame=curve.frames[0];curve.selected=frame
        anchor=curve.anchors[frame]
        self.assertGreater(np.linalg.norm(anchor['outgoing']-anchor['point']),5)
        self.mouse(QEvent.Type.MouseButtonPress,*anchor['outgoing'])
        self.assertEqual(self.window.tracking_input.curve_drag,(frame,'outgoing'))
        self.mouse(QEvent.Type.MouseMove,48,85)
        self.mouse(QEvent.Type.MouseButtonRelease,48,85)
        self.assertEqual(curve.positions()[frame],(35.,60.))
        self.assertTrue(curve.changed_positions())

    def test_selected_handle_wins_over_other_anchor_in_hover_and_soft_edit(self):
        curve = self.setup_curve()
        curve.add_anchor(5)
        curve.selected = 1
        handle = curve.anchors[5]['point'].copy()
        curve.anchors[1]['outgoing'] = handle
        self.window.trajectory_panel.soft_move.setChecked(True)
        self.mouse(QEvent.Type.MouseMove, *handle)
        interaction = self.window.tracking_input
        self.assertEqual((interaction.preview_hover, interaction.preview_hover_part), (1,'outgoing'))
        self.mouse(QEvent.Type.MouseButtonPress, *handle)
        self.assertEqual(interaction.curve_drag, (1,'outgoing'))
        self.mouse(QEvent.Type.MouseButtonRelease, *handle)

    def test_smoothing_async_discard_rejects_old_result(self):
        curve=self.setup_curve()
        tp=self.window.trajectory_panel;tp.tool.setCurrentText('Smooth')
        with patch.object(self.ctrl.curve_worker,'submit') as submit:
            self.ctrl.smooth_curve()
        result=submit.call_args.args[0];result['xy']=curve.original+10
        self.ctrl.discard_curve()
        self.ctrl.accept_curve(result)
        self.assertIsNone(self.ctrl.curve_preview)

    def test_background_smoothing_does_not_write_before_apply_and_undo_is_local(self):
        curve=self.setup_curve();tp=self.window.trajectory_panel
        curve.add_anchor(5);curve.move(5,'point',(55,100))
        count=len(self.window.session.commands)
        tp.corners.setChecked(False);tp.algorithm.setCurrentText('Median');tp.max_deviation.setValue(100)
        self.ctrl.smooth_curve()
        self.pump(lambda:not self.ctrl.curve_busy)
        self.assertEqual(len(self.window.session.commands),count)
        after=copy.deepcopy(curve.positions())
        self.window.undo()
        self.assertNotEqual(curve.positions(),after)
        self.window.redo()
        self.assertEqual(curve.positions(),after)

    def test_undo_cancels_scheduled_parameter_fit(self):
        curve=self.setup_curve();curve.move(1,'point',(35,70))
        self.window.trajectory_panel.tool.setCurrentText('Smooth')
        self.window.trajectory_panel.strength.setValue(2)
        self.assertTrue(self.window._trajectory_smooth_timer.isActive())
        self.window.undo()
        self.assertFalse(self.window._trajectory_smooth_timer.isActive())

    def test_queued_fit_from_before_cancel_cannot_replace_preview(self):
        curve=self.setup_curve()
        with patch.object(self.ctrl.curve_worker,'submit') as submit:self.ctrl.smooth_curve()
        result=submit.call_args.args[0]
        result.update(xy=curve.original+10,fit_serial=self.ctrl.curve_worker.serial)
        self.ctrl.curve_worker.cancel()
        self.ctrl.accept_curve(result)
        self.assertFalse(curve.changed_positions())

    def test_selecting_another_id_uses_that_trajectory(self):
        self.populate()
        self.window.session.base_df=pd.DataFrame([dict(frame=f,track_id=2,x=80+f,y=90,w=9,h=11,**{'class':'hornet'}) for f in range(1,10)])
        self.window.session.rebuild()
        self.window.active_track_id=2;self.window.selected_track_ids={2}
        self.window.id_edit.setText('2')
        self.panel.curve_start.setValue(1);self.panel.curve_end.setValue(9)
        self.window.start_trajectory_edit()
        self.assertEqual(self.ctrl.buffer.track_id,2)
        self.assertEqual(self.ctrl.curve_preview.positions()[5],(85.,90.))

    def test_hidden_after_pinned_points_are_not_pickable_as_before(self):
        self.ctrl.cancel()
        self.window.session.base_df=pd.DataFrame([dict(frame=f,track_id=2,x=40+f*5,y=60,w=9,h=11,**{'class':'hornet'}) for f in range(1,10)])
        self.window.session.rebuild();self.window.active_track_id=None;self.window.selected_track_ids=set()
        self.window.persistent_after_trail_ids={2};self.window.current_frame=9
        self.window.trail_before_check.setChecked(True);self.window.trail_after_check.setChecked(True)
        self.window.before_trail_simple_check.setChecked(True);self.window.after_trail_simple_check.setChecked(False)
        pos=self.window.tracking_input.point(60,60)
        self.assertIsNotNone(self.window.tracking_input.nearest_trail_point(pos))
        self.assertIsNone(self.window.tracking_input.nearest_trail_point(pos,visible_only=True))
        with patch.object(self.window,'seek_frame') as seek:
            self.assertFalse(self.window.tracking_input.pick_trail(pos))
        seek.assert_not_called()
        self.window.after_trail_simple_check.setChecked(True)
        self.assertIsNotNone(self.window.tracking_input.nearest_trail_point(pos,visible_only=True))

    def test_curve_paint_cache_preserves_outside_centers(self):
        curve=self.setup_curve();curve.move(1,'point',(-30,-40))
        image=QImage(720,560,QImage.Format.Format_RGB32);painter=QPainter(image)
        try:
            interaction=self.window.tracking_input
            interaction.paint_curve(painter);cached=interaction.curve_paths
            point=interaction.point(-30,-40)
            self.assertAlmostEqual(interaction.curve_dots[0].x(),point.x(),delta=1)
            self.assertAlmostEqual(interaction.curve_dots[0].y(),point.y(),delta=1)
            interaction.paint_curve(painter)
            self.assertIs(interaction.curve_paths,cached)
        finally:painter.end()

    def start_camera(self,slot=1):
        self.ctrl.cancel()
        self.window.camera_anchor_count=2
        self.window.camera_motion_keyframes={1:[(30,40),(70,60)],10:[(40,40),(80,60)]}
        self.window.camera_motion_enable_check.blockSignals(True)
        self.window.camera_motion_enable_check.setChecked(True)
        self.window.camera_motion_enable_check.blockSignals(False)
        self.window.selected_camera_anchor_index=slot
        self.assertTrue(self.ctrl.start_camera(slot))
        self.panel.auto_next.setChecked(False)

    def test_camera_buffer_never_builds_annotation_command(self):
        buffer=CameraAnchorBuffer({1:[(20,30),None],2:[None,(40,50)]},1)
        self.assertEqual(set(buffer.original),{2})
        with self.assertRaises(RuntimeError): buffer.command()

    def test_camera_preview_cancel_restores_all_slots_and_never_adds_object_rows(self):
        self.start_camera()
        original=copy.deepcopy(self.window.camera_motion_keyframes)
        self.window.current_frame=5
        self.ctrl.quick_correct(90,80)
        self.assertEqual(self.window.camera_motion_keyframes[5][1],(90,80))
        self.assertEqual(self.window.camera_motion_keyframes[1][0],(30,40))
        self.assertTrue(self.window.session.working_df.empty)
        self.ctrl.cancel()
        self.assertEqual(self.window.camera_motion_keyframes,original)
        self.assertTrue(self.window.session.working_df.empty)

    def test_camera_finish_uses_one_camera_history_and_undo_restores(self):
        self.start_camera()
        original=copy.deepcopy(self.window.camera_motion_keyframes)
        self.window.current_frame=5;self.ctrl.quick_correct(90,80)
        self.window.current_frame=6;self.ctrl.quick_correct(92,81)
        self.assertEqual(len(self.window.camera_undo_stack),0)
        self.assertTrue(self.ctrl.finish())
        self.assertEqual(len(self.window.camera_undo_stack),1)
        self.assertEqual(len(self.window.session.commands),0)
        self.window.undo()
        self.assertEqual(self.window.camera_motion_keyframes,original)
        self.window.redo()
        self.assertEqual(self.window.camera_motion_keyframes[5][1],(90,80))

    def test_camera_point_undo_and_edge_position(self):
        self.start_camera()
        self.window.current_frame=5;self.ctrl.quick_correct(0,0)
        self.assertEqual(self.window.camera_motion_keyframes[5][1],(0,0))
        self.window.undo()
        self.assertNotIn(5,self.window.camera_motion_keyframes)
        self.window.redo()
        self.assertEqual(self.window.camera_motion_keyframes[5][1],(0,0))

    def test_camera_page_switch_retains_preview_and_alt_click_does_not_mark(self):
        self.start_camera()
        buffer=self.ctrl.buffer
        self.window.show_calibration_page(self.window.camera_tab_widget)
        self.assertIs(self.ctrl.buffer,buffer)
        self.window.command_mode_tabs.setCurrentWidget(self.panel)
        self.mouse(QEvent.Type.MouseButtonPress,70,80,Qt.KeyboardModifier.AltModifier)
        self.assertFalse(self.ctrl.buffer.rows)
        self.assertIs(self.ctrl.buffer,buffer)

    def test_camera_template_preserves_anchor_offset(self):
        self.start_camera()
        with patch.object(self.ctrl.worker,'submit') as submit:
            self.ctrl.set_keyframe(dict(x=60,y=50,w=20,h=20))
        request=submit.call_args.args[0]
        self.assertEqual(request['settings'].mark_offset,(10.,10.))

    def test_camera_offset_reaches_pixel_zero_and_refreshes_preview(self):
        from tracking.tracking_engine import TrackingEngine
        from tracking.tracking_models import TrackingSettings
        self.start_camera()
        self.ctrl.engine=TrackingEngine(scene(pattern()),1,dict(x=90,y=70,w=32,h=24),TrackingSettings())
        self.ctrl.set_mark_offset(0,0)
        self.assertEqual(self.window.camera_motion_keyframes[1][1],(0,0))
        self.assertIsNone(self.window.tracking_input.track_packet())
        self.panel.offset_x.setValue(-80)
        self.assertEqual(self.window.camera_motion_keyframes[1][1],(10,0))

    def test_camera_drag_is_one_local_step(self):
        self.start_camera()
        self.window.current_frame=5
        self.window.begin_camera_motion_anchor_drag(1)
        for x in range(85,90):self.window.move_camera_motion_anchor(1,x,80)
        self.window.finish_camera_motion_anchor_drag(1,89,80)
        self.assertEqual(len(self.ctrl.buffer.undo_steps),1)
        self.assertFalse(self.window.camera_undo_stack)
        self.window.undo()
        self.assertNotIn(5,self.window.camera_motion_keyframes)

    def test_stabilized_smoothing_maps_back_to_source_per_frame(self):
        self.populate()
        self.panel.curve_start.setValue(1);self.panel.curve_end.setValue(9)
        self.ctrl.start_curve()
        tp=self.window.trajectory_panel
        tp.stabilized.setChecked(True)
        self.window.camera_motion_enable_check.blockSignals(True)
        self.window.camera_motion_enable_check.setChecked(True)
        self.window.camera_motion_enable_check.blockSignals(False)
        self.window.camera_motion_keyframes={}
        self.window.camera_motion_by_frame={f:dict(active=True,dx=5*f,dy=0) for f in range(1,10)}
        tp.algorithm.setCurrentText('Smoothing spline');tp.corners.setChecked(False)
        original=copy.deepcopy(self.ctrl.curve_preview.positions())
        self.ctrl.smooth_curve();self.pump(lambda:not self.ctrl.curve_busy)
        for f,p in self.ctrl.curve_preview.positions().items():
            np.testing.assert_allclose(p,original[f],atol=1e-6)

    def test_smoothing_parameter_changes_reuse_seed_instead_of_compounding(self):
        curve=self.setup_curve()
        curve.add_anchor(5);curve.move(5,'point',(55,100))
        tp=self.window.trajectory_panel
        tp.corners.setChecked(False);tp.algorithm.setCurrentText('Median')
        self.ctrl.smooth_curve();self.pump(lambda:not self.ctrl.curve_busy)
        first=copy.deepcopy(curve.positions())
        self.ctrl.smooth_curve();self.pump(lambda:not self.ctrl.curve_busy)
        self.assertEqual(curve.positions(),first)


class CameraVideoTests(unittest.TestCase):
    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)

    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def pump(self,condition):
        deadline=time.monotonic()+12
        while not condition() and time.monotonic()<deadline:
            self.app.processEvents();time.sleep(.005)
        self.assertTrue(condition(),'camera tracking timed out')

    def test_reverse_camera_tracking_expanded_canvas_csv_roundtrip(self):
        from workers.csv_save import CsvSaveWorker
        with tempfile.TemporaryDirectory() as folder:
            video=Path(folder)/'camera.avi'
            writer=cv2.VideoWriter(str(video),cv2.VideoWriter_fourcc(*'MJPG'),25,(180,140))
            self.assertTrue(writer.isOpened())
            feature=np.random.default_rng(4).integers(0,255,(16,16,3),dtype=np.uint8)
            for i in range(12):
                frame=np.full((140,180,3),30,np.uint8)
                frame[50:66,40+2*i:56+2*i]=feature
                writer.write(frame)
            writer.release()
            ini = Path(folder) / 'settings.ini'
            settings = QSettings(str(ini), QSettings.Format.IniFormat)
            settings.setValue('recovery/enabled', '0')
            settings.setValue('decoder/backend', 'opencv')
            settings.sync()
            with patch('ui.window.SETTINGS_INI_PATH', ini), patch('app.config.SETTINGS_INI_PATH', ini):
                w = MainWindow(raster_only=True)
            ctrl=w.tracking_controller
            try:
                w.render_mode_combo.setCurrentText('cpu_frames')
                w.decoder_hwaccel_combo.setCurrentText('none')
                w.load_video(video,auto_open_csv=False)
                try:
                    self.pump(lambda: not w.video_index_pending())
                except AssertionError as error:
                    future = w.video_pts_future
                    raise AssertionError((w._timeline_index_error, getattr(future, 'progress', None))) from error
                w.session.base_df=pd.DataFrame([dict(frame=f,track_id=42,x=120.,y=100.,w=10.,h=10.,detected=True,confidence=1.,**{'class':'bee'}) for f in (1,12)])
                w.session.original_columns=list(w.session.base_df)
                w.session.rebuild()
                original=w.session.working_df.copy(deep=True)
                w.current_frame=12
                w.camera_motion_keyframes={12:[(70,58)]}
                w.camera_anchor_count=1;w.selected_camera_anchor_index=0
                for check in (w.camera_motion_enable_check,w.camera_canvas_expand_check):
                    check.blockSignals(True);check.setChecked(True);check.blockSignals(False)
                self.assertTrue(ctrl.start_camera(0))
                ctrl.panel.reverse.setChecked(True)
                ctrl.set_keyframe(dict(x=70,y=58,w=16,h=16))
                self.pump(lambda:ctrl.template_ready)
                ctrl.start_auto()
                self.pump(lambda:not ctrl.running)
                self.assertEqual(w.current_frame,1,ctrl.panel.status.text())
                self.assertEqual(len(ctrl.buffer.rows),12)
                for f,points in w.camera_motion_keyframes.items():
                    self.assertLessEqual(abs(points[0][0]-(48+(f-1)*2)),1)
                geometry=w.camera_canvas_geometry()
                self.assertGreater(geometry['width'],180)
                self.assertTrue(ctrl.finish())
                expected=copy.deepcopy(w.camera_motion_keyframes)
                self.assertEqual(w.session.track_rows(42).shape,original.shape)
                self.assertEqual(set(w.session.working_df.track_id),{42})
                output=Path(folder)/'anchors.sqlite'
                worker=CsvSaveWorker(copy.copy(w.session),output,[], '{}','[]','',w.camera_save_payload())
                errors=[];worker.failed.connect(errors.append);worker.run()
                self.assertFalse(errors)
                saved=load_annotations(output)[0]
                self.assertEqual(len(saved),2)
                self.assertTrue(saved.camera_anchor_keyframes.iloc[0])
                w.session.load_annotation(str(output))
                w.load_camera_motion_from_working_df()
                self.assertEqual(w.camera_motion_keyframes,expected)
            finally:
                w.idle_layer_cache_check.blockSignals(True);w.idle_layer_cache_check.setChecked(False)
                ctrl.cancel();ctrl.shutdown()
                if ctrl.worker.thread:ctrl.worker.thread.join(timeout=5)
                w.session.dirty=False;w.close();self.app.processEvents()
