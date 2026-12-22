import os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import numpy as np
import pandas as pd
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtWidgets import QApplication
from ui.window import MainWindow

class PickingContinuousTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        settings = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'settings.ini'
        with patch('ui.window.SETTINGS_INI_PATH', settings), patch('app.config.SETTINGS_INI_PATH', settings):
            self.w=MainWindow();self.w._recovery_enabled=False
        s=self.w.session
        s.set_video_info('sample.mp4',fps=25,total_frames=100,width=200,height=100)
        s.base_df=pd.DataFrame([dict(frame=f,track_id=1,x=f*10,y=30,w=5,h=5,**{'class':'bee'}) for f in range(1,11)])
        s.rebuild();self.w.current_frame=5;self.w.active_track_id=1;self.w.selected_track_ids={1}
        self.w.canvas.set_image(QImage(200,100,QImage.Format.Format_RGB32))
        self.w.trail_before_check.setChecked(True);self.w.trail_after_check.setChecked(True)
        self.w.before_trail_simple_check.setChecked(True);self.w.after_trail_simple_check.setChecked(True)
        self.w.pick_trail_check.setChecked(True);self.w.pick_all_check.setChecked(False)
    def tearDown(self):
        self.w.clear_file_visual_state()
        self.w.remember_project_display_styles()
        self.w.session.dirty=False
        self.w.recovery_timer.stop();self.w.recovery_debounce_timer.stop();self.w.close();self.app.processEvents()
    def stage(self, frame):
        self.w.current_frame=frame
        for widget,value in ((self.w.x_edit,40+frame),(self.w.y_edit,50),(self.w.w_edit,9),(self.w.h_edit,11)):
            widget.setText(str(value))
        with patch.object(self.w,'edit_confirmation_required',return_value=False),patch.object(self.w,'refresh_continuous_change_preview'):
            self.assertTrue(self.w.command_update_box(['x','y','w','h']))
    def test_typed_new_id_survives_normalization_and_continuous_commit(self):
        w=self.w;w.selected_track_ids.clear();w.active_track_id=None
        w.id_edit.setText('12345');w.id_text_edited();w.normalize_id_edit_text()
        self.assertEqual(w.id_edit.text(),'12345')
        w.change_continuous_check.setChecked(True)
        for f in (20,21,22):self.stage(f)
        with patch.object(w,'after_model_changed'):w.finalize_continuous_change()
        self.assertEqual(w.session.track_rows(12345).frame.tolist(),[20,21,22])
        self.assertEqual(len(w.session.commands),1)
    def test_blank_id_is_reserved_once_per_continuous_submission(self):
        w=self.w;w.selected_track_ids.clear();w.active_track_id=None
        w.id_edit.clear();w.id_text_edited();w.change_continuous_check.setChecked(True)
        for f in (20,21,22):
            w.id_edit.clear();self.stage(f)
        ids=w.session.working_df.query('frame >= 20').track_id.unique().tolist()
        self.assertEqual(ids,[2])
        with patch.object(w,'after_model_changed'):w.finalize_continuous_change()
        w.session.undo();self.assertEqual(set(w.session.working_df.track_id),{1})
        w.session.redo();self.assertEqual(w.session.track_rows(2).frame.tolist(),[20,21,22])
    def test_default_pressed_set_and_short_endpoint_labels(self):
        p=self.w.trajectory_panel
        self.assertTrue(p.pick_segment.isChecked());self.assertEqual(p.pick_segment.text(),'Set')
        self.assertEqual(p.curve_from_current.text(),'A:');self.assertEqual(p.curve_to_current.text(),'B:')
        p.curve_from_current.click();self.assertEqual(p.curve_start.value(),5)
        p.pick_segment.click();self.assertFalse(p.pick_segment.isChecked());self.assertEqual(p.pick_segment.text(),'Set')
        with patch.object(self.w,'seek_frame') as seek:p.curve_from_current.click();seek.assert_called_once_with(5)
    def test_independent_before_after_limits_and_all(self):
        w=self.w;w.pick_before_edit.setValue(2);w.pick_after_edit.setValue(1)
        self.assertEqual(w.tracking_input.pickable_trail_points()[:,1].tolist(),[3,4,5,6])
        w.pick_all_check.setChecked(True)
        self.assertEqual(len(w.tracking_input.pickable_trail_points()),10)
        w.trail_after_check.setChecked(False);w.before_trail_simple_check.setChecked(False)
        self.assertTrue(all(w.tracking_input.pickable_trail_points()[:,1] <= 5))
    def test_progress_hover_is_independent_of_trail_pick_and_does_not_seek(self):
        w=self.w;w.pick_progress_check.setChecked(True);w.pick_trail_check.setChecked(False)
        w.pick_before_edit.setValue(10);w.pick_after_edit.setValue(10)
        with patch.object(w,'seek_frame') as seek:
            w.slider.frameHovered.emit(8)
            self.assertEqual(w.tracking_input.hover_point[:2],(1,8))
            self.assertEqual(w.tracking_input.hover_label,'bee 1 (8)')
            self.assertEqual(w.current_frame,5);seek.assert_not_called()
            w.slider.hoverLeft.emit();self.assertIsNone(w.tracking_input.hover_point)

    def test_visible_trail_click_requires_hover_range_and_visible_trails(self):
        w=self.w
        w.pick_before_edit.setValue(0);w.pick_after_edit.setValue(0)
        pos=w.tracking_input.point(90,30)
        self.assertIsNone(w.tracking_input.nearest_trail_point(pos))
        with patch.object(w,'seek_frame') as seek:
            self.assertFalse(w.tracking_input.pick_trail(pos))
        seek.assert_not_called()
        w.pick_after_edit.setValue(4)
        self.assertEqual(w.tracking_input.nearest_trail_point(pos)[:2],(1,9))
        with patch.object(w,'seek_frame') as seek:
            self.assertTrue(w.tracking_input.pick_trail(pos))
        seek.assert_called_once_with(9)
        w.trail_before_check.setChecked(False);w.trail_after_check.setChecked(False)
        with patch.object(w,'seek_frame') as seek:
            self.assertFalse(w.tracking_input.pick_trail(pos))
        seek.assert_not_called()

    def test_close_trail_click_prioritizes_nearest_time_over_nearest_pixel(self):
        w=self.w
        w.session.base_df=pd.DataFrame([
            dict(frame=f,track_id=tid,x=50.,y=y,w=5,h=5,**{'class':'bee'})
            for tid,frames,y in ((1,(1,2),30.),(2,(50,51),31.)) for f in frames])
        w.session.rebuild();w._annotation_revision+=1
        w.selected_track_ids={1,2};w.current_frame=50;w.pick_all_check.setChecked(True)
        self.assertEqual(w.tracking_input.nearest_trail_point(w.tracking_input.point(50,30))[:2],(2,50))
        with patch.object(w,'seek_frame') as seek:
            self.assertTrue(w.tracking_input.pick_trail(w.tracking_input.point(50,30)))
        seek.assert_called_once_with(50)
        self.assertEqual(w.active_track_id,2)

    def test_hidden_hover_does_not_click_a_different_visible_neighbour(self):
        w=self.w
        w.session.base_df=pd.DataFrame([
            dict(frame=f,track_id=tid,x=50.,y=y,w=5,h=5,**{'class':'bee'})
            for tid,frames,y in ((1,(6,7),30.),(2,(2,3),31.)) for f in frames])
        w.session.rebuild();w._annotation_revision+=1
        w.selected_track_ids={1,2};w.pick_all_check.setChecked(True)
        w.before_trail_simple_check.setChecked(False);w.trail_after_check.setChecked(False)
        pos=w.tracking_input.point(50,30)
        self.assertEqual(w.tracking_input.nearest_trail_point(pos)[:2],(1,6))
        with patch.object(w,'seek_frame') as seek:
            self.assertFalse(w.tracking_input.pick_trail(pos))
        seek.assert_not_called()
    def test_picking_after_is_not_capped_by_display_trail_length(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=1,x=10,y=30,w=5,h=5,**{'class':'bee'}) for f in range(1,2001)])
        w.session.rebuild();w._annotation_revision+=1;w.current_frame=600
        w.after_trail_simple_check.setChecked(False)
        w.after_trail_frames_all_check.setChecked(False);w.after_trail_frames_spin.setValue(500)
        w.pick_progress_check.setChecked(True);w.pick_after_edit.setValue(900)
        w.tracking_input.progress_hover(1400)
        self.assertEqual(w.tracking_input.hover_point[1],1400)
        w.pick_after_edit.setValue(100);w.tracking_input.progress_hover(1400)
        self.assertEqual(w.tracking_input.hover_point[1],700)
        w.pick_all_check.setChecked(True);w.tracking_input.progress_hover(1900)
        self.assertEqual(w.tracking_input.hover_point[1],1900)

    def test_slider_mouse_hover_emits_without_changing_value(self):
        slider=self.w.slider;slider.setRange(1,100);slider.resize(500,24);slider.setValue(5)
        seen=[];slider.frameHovered.connect(seen.append)
        event=QMouseEvent(QEvent.Type.MouseMove,QPointF(250,12),QPointF(250,12),Qt.MouseButton.NoButton,Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier)
        slider.mouseMoveEvent(event)
        self.assertEqual(seen,[slider.frame_for_x(250)]);self.assertEqual(slider.value(),5)
    def test_new_csv_clears_old_axis_and_file_local_tools(self):
        w=self.w;w.session.working_info_points['axis_origin']={'x':99,'y':88,'frame':1}
        w.canvas.axis_origin_point=(99,88)
        w.anchor_a={'frame':10};w.trajectory_panel.curve_start.setValue(10)
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'new.csv';w.session.base_df.assign(detected=True, confidence=1.0).to_csv(p,index=False)
            with patch.object(w,'show_frame'),patch.object(w,'schedule_overlay_snapshot_rebuild'), patch('PySide6.QtWidgets.QMessageBox.critical', side_effect=lambda *a: self.fail(str(a[-1]))):
                w.load_annotation(p,preserve_manual=False)
        self.assertIsNone(w.marker_reference_point('origin'));self.assertIsNone(w.canvas.axis_origin_point)
        self.assertIsNone(w.anchor_a);self.assertEqual(w.trajectory_panel.curve_start.text(),'')
        self.assertTrue(w.pick_trail_check.isChecked())

if __name__=='__main__':unittest.main()
