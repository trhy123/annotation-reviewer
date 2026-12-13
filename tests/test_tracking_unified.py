import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

import numpy as np
import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QPainter, QKeyEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtTest import QTest, QSignalSpy

from workers.csv_save import CsvSaveWorker
from rendering.overlay_data_store import OverlayDataStore, OverlayStyle
from tracking.local_refine import bounded_assist_box
from tracking.tracking_models import TrackingBuffer
from tracking.tracking_matcher import Match
from tracking.trajectory_edit import CurvePreview
import test_tracking_interactive as fixtures
from test_tracking_pose import pattern, scene


class UnifiedBackendTests(unittest.TestCase):
    def test_disabled_templates_never_enter_matcher(self):
        engine = fixtures.TemplateBankTests().engine()
        engine.add_template(scene(pattern()), 2, engine.box)
        engine.templates[0]['enabled'] = False
        with patch('tracking.tracking_engine.match_templates', return_value=[Match(90,70,.95,.2,.75)]) as match:
            box, result, _ = engine.step(scene(pattern()), 3)
        self.assertIsNotNone(box)
        self.assertEqual(match.call_count, 1)
        self.assertEqual(len(match.call_args.args[1]), 1)
        self.assertEqual(result.template_frame, 2)

    def test_score_and_margin_equality_are_accepted(self):
        engine = fixtures.TemplateBankTests().engine(threshold=.75, margin=.25)
        with patch('tracking.tracking_engine.match_templates', return_value=[Match(90,70,.75,.5,.25)]):
            box, _, stop = engine.step(scene(pattern()), 2)
        self.assertIsNotNone(box)
        self.assertFalse(stop)

    def test_assist_contains_clicked_point_and_rejects_large_or_far_boxes(self):
        seed = dict(x=50., y=60., w=12., h=10.)
        self.assertIsNotNone(bounded_assist_box(dict(x=53,y=61,w=16,h=12), seed,180,140))
        for box in (dict(x=70,y=60,w=12,h=10),dict(x=50,y=60,w=80,h=80),dict(x=56,y=60,w=5,h=5)):
            self.assertIsNone(bounded_assist_box(box,seed,180,140))
        # An edge-clamped seed center differs from the actual clicked point.
        seed=dict(x=4.5,y=4.5,w=9,h=9)
        self.assertIsNone(bounded_assist_box(dict(x=6,y=6,w=4,h=4),seed,180,140,anchor=(1,1)))

    def test_polyline_uses_frame_time_and_preserves_missing_frames(self):
        rows = {f:dict(x=float(f),y=10.,w=9,h=9) for f in (1,2,4,9)}
        preview = CurvePreview(rows,1,9,mode='Polyline')
        preview.add_anchor(4)
        preview.move(4,'point',(4,40))
        positions = preview.positions()
        self.assertEqual(set(positions),set(rows))
        np.testing.assert_allclose(positions[2],(2,10))
        self.assertEqual(rows[4]['y'],10.)

    def test_gl_snapshot_hides_only_superseded_track_and_cache_respects_it(self):
        store=OverlayDataStore()
        rows=pd.DataFrame([dict(frame=1,track_id=i,x=20.,y=30.,w=9.,h=11.,**{'class':'bee'}) for i in (1,2)])
        store.rebuild(rows,revision=1)
        args=dict(generation=1,image_size=(180,140),style=OverlayStyle())
        normal=store.build_packet(1,**args)
        hidden=store.build_packet(1,hidden_track_ids=(1,),**args)
        self.assertEqual(list(normal.track_ids),[1,2])
        self.assertEqual(list(hidden.track_ids),[2])
        store.packet_cache.invalidate_frames([1])
        self.assertEqual(store.packet_cache.stats()['entries'],0)


class UnifiedGuiTests(unittest.TestCase):
    setUpClass=classmethod(lambda cls: setattr(cls,'app',QApplication.instance() or QApplication([])))
    setUp=fixtures.TrackingInteractiveTests.setUp
    tearDown=fixtures.TrackingInteractiveTests.tearDown
    mouse=fixtures.TrackingInteractiveTests.mouse
    populate=fixtures.TrackingInteractiveTests.populate
    result=fixtures.TrackingInteractiveTests.result

    def test_percent_fields_convert_to_backend_ratios(self):
        self.panel.threshold.setValue(60)
        self.panel.margin.setValue(7)
        self.panel.evolution.setValue(25)
        self.panel.tether.setValue(15)
        settings=self.window.tracking_settings()
        self.assertEqual((settings.threshold,settings.margin,settings.evolution,settings.tether),(.6,.07,.25,.15))

    def test_live_score_and_margin_have_independent_pass_colors(self):
        self.panel.threshold.setValue(70)
        self.panel.margin.setValue(10)
        self.window.show_tracking_match(Match(90,70,.8,.75,.05))
        self.assertIn('80.0%',self.panel.score_value.text())
        self.assertIn('#18843b',self.panel.score_value.styleSheet())
        self.assertIn('#d33838',self.panel.margin_value.styleSheet())
        self.window.show_tracking_match(Match(90,70,.7,.6,.1))
        self.assertIn('#18843b',self.panel.margin_value.styleSheet())

    def test_ctrl_click_does_not_select_boxes_during_tracking(self):
        canvas=self.window.canvas
        spy=QSignalSpy(canvas.mouseVideoClicked)
        QTest.mouseClick(canvas,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.ControlModifier,self.window.tracking_input.point(50,60))
        QTest.keyRelease(canvas, Qt.Key.Key_Control)
        self.assertEqual(spy.count(),0)
        self.assertFalse(self.ctrl.buffer.rows)

    def test_alt_takeover_then_normal_click_share_manual_flow_and_fixed_size(self):
        self.panel.manual_width.setValue(20);self.panel.manual_height.setValue(14)
        self.ctrl.buffer.put(1,dict(x=40,y=50,w=13,h=17),'template_track')
        self.window.current_frame=2
        self.ctrl.running=self.ctrl.busy=True
        self.mouse(QEvent.Type.MouseButtonPress,50,60,Qt.KeyboardModifier.AltModifier)
        self.assertFalse(self.ctrl.running)
        self.assertTrue(self.ctrl.manual_active)
        self.assertEqual(self.panel.auto_start.text(),'Resume')
        self.assertEqual((self.panel.manual_width.value(),self.panel.manual_height.value()),(20,14))
        self.window.current_frame=3
        self.mouse(QEvent.Type.MouseButtonPress,55,65)
        self.assertEqual((self.ctrl.buffer.rows[3]['w'],self.ctrl.buffer.rows[3]['h']),(20,14))
        self.assertEqual(len(self.ctrl.engine.templates),1)
        self.assertEqual(self.ctrl.engine.predictor.frame,3)
        np.testing.assert_allclose(self.ctrl.fixed_search_center,(55.,65.))

    def test_takeover_invalidates_late_auto_result(self):
        late=self.result()
        self.ctrl.quick_correct(50,60)
        self.ctrl.accept(late)
        self.assertNotIn(2,self.ctrl.buffer.rows)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],50.)

    def test_late_overlay_callback_cannot_restart_workers_after_close(self):
        self.ctrl.cancel()
        self.window.session.dirty=False
        self.window.close()
        with patch.object(self.window.overlay_snapshot_executor,'submit',side_effect=AssertionError('closed executor')):
            self.window.show_frame(1,frame_override=scene(pattern()))
            self.window.accept_overlay_snapshot_layer('auto',SimpleNamespace(revision=self.window._annotation_revision),self.window.overlay_snapshot_generation,1.)
            self.app.processEvents()

    def test_manual_auto_next_resumes_at_displayed_unmarked_frame(self):
        self.ctrl.quick_correct(50,60)
        self.window.current_frame=2
        with patch.object(self.ctrl.worker,'submit') as submit:
            self.ctrl.start_auto()
        self.assertEqual(submit.call_args.args[0]['frame'],2)

    def test_resume_on_occupied_displayed_frame_can_confirm_overwrite(self):
        self.ctrl.quick_correct(50,60)
        self.ctrl.buffer.original[2]=[dict(self.ctrl.buffer.rows[1],frame=2)]
        self.window.current_frame=2
        with patch.object(self.ctrl.worker,'submit') as submit:
            self.ctrl.start_auto()
            self.assertEqual(self.ctrl.blocked_frame,2)
            submit.assert_not_called()
            with patch.object(self.window,'confirm_tracking_overwrite',return_value=True) as confirm:
                self.ctrl.start_auto()
                confirm.assert_called_once_with(2)
            self.assertEqual(submit.call_args.args[0]['frame'],2)

    def test_speed_suffix_only_appears_when_result_waited_for_cap(self):
        self.ctrl.running=self.ctrl.busy=True
        self.ctrl.last_display_time=10.
        self.ctrl.rate_points.append((10.,1))
        with patch.object(self.window,'playback_interval_sec',return_value=.04),patch.object(self.window,'playback_speed',return_value=1.),patch.object(self.ctrl,'display'),patch.object(self.ctrl.worker,'submit'):
            with patch('ui.tracking_controller.time.perf_counter',return_value=10.01):
                self.ctrl.accept(self.result())
            with patch('ui.tracking_controller.time.perf_counter',return_value=10.041):
                self.ctrl.tick()
            self.assertIn('(limit 1x)',self.panel.rate_label.text())
            with patch('ui.tracking_controller.time.perf_counter',return_value=10.12):
                self.ctrl.accept(self.result(frame=3))
            self.assertNotIn('(',self.panel.rate_label.text())

    def test_local_undo_redo_delete_and_single_commit(self):
        self.ctrl.quick_correct(50,60)
        self.window.current_frame=2
        self.ctrl.manual_point(55,65)
        self.window.undo()
        self.assertEqual(set(self.ctrl.buffer.rows),{1})
        self.window.redo()
        self.assertEqual(set(self.ctrl.buffer.rows),{1,2})
        self.ctrl.delete_point()
        self.assertEqual(set(self.ctrl.buffer.rows),{1})
        self.window.undo()
        self.assertEqual(set(self.ctrl.buffer.rows),{1,2})
        self.assertFalse(self.window.session.commands)
        with patch.object(self.window,'after_model_changed'):
            self.ctrl.finish()
        self.assertEqual(len(self.window.session.commands),1)
        self.window.session.undo()
        self.assertTrue(self.window.session.working_df.empty)

    def test_deleting_original_point_and_undo_restore_only_that_frame(self):
        self.populate()
        with patch.object(self.window,'after_model_changed'):
            self.ctrl.finish()
        self.ctrl.buffer=TrackingBuffer(self.window.session,1,'bee','Manual')
        self.window.current_frame=4
        self.ctrl.delete_point()
        self.assertNotIn(4,self.ctrl.buffer.merged_rows())
        command=self.ctrl.buffer.command()
        self.assertEqual(len(command.params['removed_rows']),1)
        self.ctrl.undo_point()
        self.assertIn(4,self.ctrl.buffer.merged_rows())

    def test_async_assist_amends_the_originating_local_step(self):
        self.panel.assist.setCurrentText('Edge')
        with patch.object(self.ctrl.refiner,'submit') as submit:
            self.ctrl.quick_correct(50,60)
        request=dict(submit.call_args.args[0])
        request['box']=dict(x=51,y=60,w=8,h=10)
        self.ctrl.accept_refine(request)
        self.assertEqual(len(self.ctrl.buffer.undo_steps),1)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],51.)
        self.ctrl.undo_point()
        self.assertNotIn(1,self.ctrl.buffer.rows)
        self.ctrl.undo_point(redo=True)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],51.)

    def test_templates_have_thumbnails_and_enable_remove_actions_keep_points(self):
        self.ctrl.engine.add_template(scene(pattern()),20,self.ctrl.engine.box)
        self.window.update_tracking_controls()
        self.assertEqual(self.panel.template_list.count(),2)
        self.assertFalse(self.panel.template_list.item(0).icon().isNull())
        self.assertFalse(self.panel.template_preview.pixmap().isNull())
        self.panel.template_list.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.assertFalse(self.ctrl.engine.templates[0]['enabled'])
        self.populate()
        self.panel.template_list.clearSelection()
        self.panel.template_list.item(0).setSelected(True)
        self.window.remove_tracking_templates()
        self.assertEqual(len(self.ctrl.engine.templates),1)
        self.assertEqual(len(self.ctrl.buffer.rows),9)

    def test_public_trajectory_follows_swap_and_works_outside_track(self):
        panel=self.window.trajectory_panel
        tabs=panel.parentWidget().parentWidget()
        index=tabs.indexOf(panel)
        self.assertEqual(tabs.tabText(index-1),'Swap')
        self.assertEqual(tabs.tabText(index+1),'Markers')
        self.assertEqual(self.window.calibrate_tab_widget.indexOf(self.window.scale_tab_widget),0)
        self.populate()
        self.panel.pick_trail.setChecked(True)
        self.window.trail_before_check.setChecked(True)
        self.window.current_frame=9
        self.window.command_mode_tabs.setCurrentIndex(0)
        self.mouse(QEvent.Type.MouseMove,50,60)
        self.assertEqual(int(self.window.tracking_input.hover_point[1]),4)
        with patch.object(self.window,'seek_frame') as seek:
            self.mouse(QEvent.Type.MouseButtonPress,50,60)
        seek.assert_called_once_with(4)
        painter=MagicMock()
        painter.fontMetrics.return_value=self.window.fontMetrics()
        self.window.tracking_input.paint(painter)
        self.assertEqual(painter.drawEllipse.call_args.args[1:],(5,5))

    def test_selected_box_prefills_track_id_and_manual_dimensions(self):
        self.ctrl.cancel()
        self.window.session.base_df=pd.DataFrame([dict(frame=1,track_id=98765,x=40.,y=50.,w=17.,h=23.,**{'class':'hornet'})])
        self.window.session.rebuild()
        self.window.active_track_id=98765
        self.window.selected_track_ids={98765}
        self.window.sync_range_after_id_selection()
        self.assertEqual(self.panel.track_id.text(),'98765')
        self.assertEqual((self.panel.manual_width.value(),self.panel.manual_height.value()),(17,23))

    def test_qt_frame_overlay_excludes_original_box_after_pending_replacement(self):
        self.window.session.base_df=pd.DataFrame([dict(frame=1,track_id=i,x=30.*i,y=40.,w=9.,h=11.,**{'class':'bee'}) for i in (1,2)])
        self.window.session.rebuild()
        self.ctrl.buffer=TrackingBuffer(self.window.session,1,'bee','Manual')
        self.ctrl.quick_correct(80,90)
        with patch.object(self.window,'opengl_overlay_requested',return_value=False):
            self.window.show_frame(1,update_panels=False,frame_override=scene(pattern()))
        self.assertNotIn(1,[int(row['track_id']) for row in self.window.canvas.overlay_items])
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],80.)

    def test_qt_current_draft_diagonal_no_previous_frame_template_and_gl_packet(self):
        self.ctrl.quick_correct(50,60)
        canvas=self.window.canvas
        image=QImage(720,560,QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter=QPainter(image)
        with patch.object(self.window.tracking_input,'paint_box',wraps=self.window.tracking_input.paint_box) as boxes:
            self.window.tracking_input.paint(painter)
            self.assertGreater(boxes.call_count,0)
            boxes.reset_mock()
            self.window.current_frame=2
            self.window.tracking_input.paint(painter)
            boxes.assert_not_called()
        painter.end()
        self.window.current_frame=1
        packet=self.window.tracking_input.track_packet()
        self.assertEqual(packet.rects.shape,(1,4))
        np.testing.assert_allclose(packet.trail_segments[-2],packet.rects[0])
        np.testing.assert_allclose(packet.trail_segments[-1],packet.rects[0][[0,3,2,1]])
        self.assertEqual(packet.trail_widths[-1],packet.widths[0])
        self.assertEqual(self.window.tracking_hidden_ids(1),(1,))
        self.assertEqual(self.window.tracking_hidden_ids(2),())

    def test_right_click_and_enter_finish_escape_cancels(self):
        self.ctrl.quick_correct(50,60)
        event=QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_Escape,Qt.KeyboardModifier.NoModifier)
        with patch.object(QApplication,'focusWidget',return_value=self.window.canvas):
            self.window.keyPressEvent(event)
        self.assertIsNone(self.ctrl.buffer)
        self.assertFalse(self.window.session.commands)
        self.ctrl.quick_correct(50,60)
        # Enter on Tracking starts/resumes; other pages use Enter to Finish.
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        event=QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_Return,Qt.KeyboardModifier.NoModifier)
        with patch.object(QApplication,'focusWidget',return_value=self.window.canvas),patch.object(self.window,'after_model_changed'):
            self.window.keyPressEvent(event)
        self.assertIsNone(self.ctrl.buffer)
        self.assertEqual(len(self.window.session.commands),1)

    def test_save_worker_real_csv_roundtrip_preserves_scale_and_source(self):
        self.ctrl.quick_correct(50,60)
        with patch.object(self.window,'after_model_changed'):
            self.ctrl.finish()
        original=self.window.session.working_df.copy(deep=True)
        snapshot=copy.copy(self.window.session)
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'saved.sqlite'
            scale='{"type":"constant","px_per_cm":50.123456789012}'
            worker=CsvSaveWorker(snapshot,output,[],'{"capture_frame":1}','[]',scale,
                dict(enabled=True,motion_by_frame={1:(4,-3)},keyframes_text='{"enabled":true}'))
            results=[]
            worker.finished.connect(results.append)
            worker.run()
            self.assertTrue(output.exists(),repr(results))
            saved=load_annotations(output)[0]
            self.assertEqual(saved.loc[0,'scale_calibration'],scale)
            self.assertEqual(saved.loc[0,'camera_motion_dx'],4)
            reloaded=type(self.window.session)()
            reloaded.load_annotation(str(output))
            self.assertEqual(float(reloaded.frame_rows(1).iloc[0].x),50.)
        pd.testing.assert_frame_equal(original,self.window.session.working_df)

    def test_continuous_change_local_undo_redo_without_history_rebuild(self):
        self.ctrl.cancel()
        self.window.command_mode_tabs.setCurrentIndex(0)
        session=self.window.session
        session.base_df=pd.DataFrame([dict(frame=f,track_id=7,x=10.*f,y=11.,w=30.,h=40.,analysis_keep=1,**{'class':'bee'}) for f in (1,2)])
        session.original_columns=list(session.base_df.columns)
        session.rebuild()
        self.window.selected_track_ids={7}
        self.window.active_track_id=7
        self.window.id_edit.setText('7')
        self.window.change_continuous_check.setChecked(True)
        self.window.change_next_frame_check.setChecked(False)
        self.window.set_change_edit_active(True)
        self.window.change_mode_combo.setCurrentIndex(self.window.change_mode_combo.findData('xy'))
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes),patch.object(self.window,'after_model_changed'),patch.object(session,'rebuild',side_effect=AssertionError('full rebuild')):
            for frame in (1,2):
                self.window.current_frame=frame
                self.window.x_edit.setText(str(frame*50))
                self.window.y_edit.setText('60')
                self.assertTrue(self.window.submit_change_edit('right'))
            self.window.undo()
            self.assertEqual(session.frame_rows(2).iloc[0].x,20.)
            self.assertEqual(session.frame_rows(1).iloc[0].x,50.)
            self.window.redo()
            self.assertEqual(session.frame_rows(2).iloc[0].x,100.)
            self.assertFalse(session.commands)
            self.window.finalize_continuous_change()
        self.assertEqual(len(session.commands),1)


if __name__=='__main__':
    unittest.main()
