import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import pandas as pd
from core.reviewer_core import EditCommand
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog
from ui.widgets import QComboBox
import test_settings_roundtrip


class EditInteractionFollowupTests(unittest.TestCase):


    def test_label_actions_camera_widths_and_header_double_click(self):
        from PySide6.QtCore import QPoint
        w=self.w
        w.split_new_id_edit.setText('123');w.clear_change_id_btn.click()
        self.assertEqual(w.split_new_id_edit.text(),'')
        w.merge_target_edit.setText('1');w.merge_source_edit.setText('2')
        w.merge_label_btn.click()
        self.assertEqual((w.merge_target_edit.text(),w.merge_source_edit.text()),('2','1'))
        w.all_frames_check.setChecked(False);w.range_edit.setText('2-3')
        with patch.object(w,'sync_video_to_frame'):
            w.merge_target_label_btn.click();self.assertEqual(w.selected_track_ids,{2})
            w.merge_source_label_btn.click();self.assertEqual(w.selected_track_ids,{1})
        self.assertFalse(w.all_frames_check.isChecked())
        table=w.camera_motion_table
        w.camera_motion_keyframes={1:[(1,2)],3:[(2,3)],5:[(3,4)]};w.update_camera_motion_table()
        table.horizontalHeader().resizeSection(1,137)
        self.assertEqual([table.columnWidth(i) for i in range(3)],[137]*3)
        w.camera_motion_keyframes[7]=[(4,5)];w.update_camera_motion_table()
        self.assertEqual([table.columnWidth(i) for i in range(4)],[137]*4)
        r=w.identity_review;r.show_source_table(w.merge_source_edit)
        header=r.source_table.horizontalHeader().viewport()
        QApplication.sendEvent(header,QMouseEvent(QEvent.MouseButtonDblClick,QPointF(header.rect().center()),Qt.LeftButton,Qt.LeftButton,Qt.NoModifier))
        self.assertFalse(r.source_popup.isVisible())

    def test_unit_name_is_text_undoable_persisted_and_syncs_only_identity(self):
        from core.reviewer_core import V5AnnotationSession
        w=self.w
        w.session.base_df=w.session.base_df.assign(detected=1.,confidence=.9)
        w.session.original_columns=list(w.session.base_df.columns);w.session.rebuild()
        w.session.metadata['bout_id']='old'
        w._boutlist_field_mapping['bout_id']='Event'
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget);w.refresh_unit_name()
        self.assertEqual(w.unit_name_label.text(),'Event:')
        name='00012345678901234567890'
        w.unit_name_edit.setText(name)
        with patch.object(w,'prepare_for_annotation_edit',return_value=True),patch.object(w,'after_model_changed'):
            self.assertTrue(w.apply_unit_name())
        w.update_window_title();self.assertIn(name,w.windowTitle())
        self.assertEqual(w.compact_session_metadata()['bout_id'],name)
        with patch.object(w,'prompt_update_boutlist_fields',return_value=True) as sync:
            w.sync_unit_name();self.assertEqual(sync.call_args.args[0],{'bout_id':name})
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'named.sqlite'
            snapshot,_=w.session.prepare_save(path)
            snapshot.save_edited_as(path)
            loaded=V5AnnotationSession();loaded.load_annotation(path)
            self.assertEqual(loaded.metadata['bout_id'],name)
            state=w.capture_saved_undo_state()
            self.assertEqual(state['session_fields']['info_points']['bout_id'],'old')
        w.session.undo();w.refresh_unit_name();self.assertEqual(w.unit_name_edit.text(),'old')
        w.session.redo();w.refresh_unit_name();self.assertEqual(w.unit_name_edit.text(),name)

    def test_partial_merge_interpolates_after_merge_without_taking_unmerged_source_endpoints(self):
        w=self.w
        w.session.commands=[];w.session.redo_commands=[]
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=x,y=20.,w=10.,h=10.,analysis_keep=1,raw_track_id=tid*10,**{'class':'bee'})
            for tid,f,x in ((1,1,10.),(1,2,20.),(2,4,99.),(2,5,50.))])
        w.session.rebuild();w.merge_target_edit.setText('1');w.merge_source_edit.setText('2')
        w.all_frames_check.setChecked(False);w.range_edit.setText('5');w.id_interpolate_between_check.setChecked(True)
        with patch.object(w,'confirm_partial_merge',return_value='apply'),patch.object(w,'prepare_for_annotation_edit',return_value=True),patch.object(w,'after_model_changed'):
            w.command_merge()
        target=w.session.track_rows(1,kept_only=True).set_index('frame')
        self.assertEqual(target.index.tolist(),[1,2,3,4,5])
        self.assertEqual(target.loc[[3,4],'x'].tolist(),[30.,40.])
        source=w.session.track_rows(2,kept_only=True)
        self.assertEqual(source.frame.tolist(),[4]);self.assertEqual(source.iloc[0].x,99.)
        self.assertEqual(source.iloc[0].raw_track_id,20)
        w.session.undo();self.assertEqual(w.session.track_frames(1),[1,2])
        w.session.redo();self.assertEqual(w.session.track_frames(1),[1,2,3,4,5])

    def test_partial_merge_multiple_ranges_only_uses_transferred_source_endpoints(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=float(f)*10,y=20.,w=10.,h=10.,**{'class':'bee'})
            for tid,frames in ((1,[1,2,12,14]),(2,[4,5,7,8,10])) for f in frames])
        w.session.commands=[];w.session.redo_commands=[];w.session.rebuild()
        w.merge_target_edit.setText('1');w.merge_source_edit.setText('2')
        w.all_frames_check.setChecked(False);w.range_edit.setText('5,8')
        with patch.object(w,'confirm_partial_merge',return_value='apply'),patch.object(w,'prepare_for_annotation_edit',return_value=True),patch.object(w,'after_model_changed'):
            w.command_merge()
        self.assertEqual(w.session.track_frames(1),list(range(1,13))+[14])
        self.assertEqual(w.session.track_frames(2),[4,7,10])

    def test_color_buttons_and_clear_class_and_shared_event_width(self):
        from PySide6.QtGui import QColor
        w=self.w
        for color,foreground in (('#ffff00','black'),('#000080','white')):
            for button in (w.point_fill_color_btn,w.axis_color_btn,w.before_start_color_btn,w.after_end_color_btn):
                w.update_color_button(button,QColor(color))
                self.assertIn('color: '+foreground+';',button.styleSheet())
        w.class_combo.setCurrentIndex(0);w.clear_class_btn.click();self.assertEqual(w.class_combo.currentText(),'')
        table=w.info_events_table;table.setColumnCount(4);table.horizontalHeader().resizeSection(2,123)
        self.assertEqual([table.columnWidth(i) for i in range(4)],[123]*4)
        table.setColumnCount(5);self.assertEqual(table.columnWidth(4),123)

    def test_mini_table_header_drag_pins_until_closed_then_resets(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest
        w=self.w;r=w.identity_review
        w.show();QTest.qWait(50)
        for edit in (w.id_edit,w.range_edit,w.merge_source_edit):
            edit.setText('1-2' if edit is w.range_edit else '1,2')
            r.show_source_table(edit);self.app.processEvents();origin=QPoint(r.source_popup.pos())
            header=r.source_table.horizontalHeader().viewport();local=header.rect().center();global_start=header.mapToGlobal(local)
            QApplication.sendEvent(header,QMouseEvent(QEvent.MouseButtonPress,QPointF(local),QPointF(global_start),Qt.LeftButton,Qt.LeftButton,Qt.NoModifier))
            delta=QPoint(45,25)
            QApplication.sendEvent(header,QMouseEvent(QEvent.MouseMove,QPointF(local+delta),QPointF(global_start+delta),Qt.NoButton,Qt.LeftButton,Qt.NoModifier))
            QApplication.sendEvent(header,QMouseEvent(QEvent.MouseButtonRelease,QPointF(local+delta),QPointF(global_start+delta),Qt.LeftButton,Qt.NoButton,Qt.NoModifier))
            self.assertTrue(r._mini_pinned);self.assertEqual(r.source_popup.pos(),origin+delta)
            r.mini_tab_changed();self.assertTrue(r.source_popup.isVisible())
            r.hide_source_table();r.show_source_table(edit);self.assertEqual(r.source_popup.pos(),origin)
            self.assertFalse(r._mini_pinned);self.assertFalse(r.source_table.selectedItems())
            r.mini_tab_changed();self.assertFalse(r.source_popup.isVisible())

    def test_escape_cancels_match_with_text_focus_and_late_match_is_ignored(self):
        from unittest.mock import Mock
        w=self.w;worker=Mock()
        w.manual_worker=worker;w._manual_match_context={'_source_annotation_revision':w._annotation_revision}
        w.begin_loading('Matching manual track...')
        try:
            with patch.object(w,'manual_worker_running',return_value=True),patch.object(w,'manual_local_match_running',return_value=False):
                QApplication.sendEvent(w.id_edit,QKeyEvent(QEvent.KeyPress,Qt.Key_Escape,Qt.NoModifier))
                worker.cancel.assert_called_once()
            self.assertIsNone(w._manual_match_context);self.assertEqual(w._loading_depth,0)
            with patch.object(w,'finish_manual_match') as commit:
                w.handle_manual_match_finished(None,pd.DataFrame(),{})
                commit.assert_not_called()
        finally:
            w.manual_worker=None;w._manual_loading_released=False

    def test_range_label_resets_frame_and_selection_does_not_enable_all_frames(self):
        w=self.w
        for checked in (False,True):
            w.all_frames_check.setChecked(checked);w.range_edit.setText('1-3,8-9');w.range_edit.setModified(True)
            w._local_box_selection={'old':True}
            w.range_current_btn.click()
            self.assertEqual(w.range_edit.text(),'5')
            self.assertFalse(w.range_edit.isModified());self.assertIsNone(w._local_box_selection)
            self.assertEqual(w.all_frames_check.isChecked(),checked)
        w.all_frames_check.setChecked(False);w.range_edit.setText('2-3');w.range_edit.setModified(True)
        w.id_edit.setText('2')
        for select in (w.id_edit.returnPressed.emit,w.id_jump_btn.click):
            with patch.object(w,'sync_video_to_frame'):
                select()
            self.assertEqual(w.selected_track_ids,{2})
            self.assertFalse(w.all_frames_check.isChecked())
            self.assertEqual(w.range_edit.text(),'2-3')

    def test_escape_cancels_edit_without_publishing_data_history_or_late_results(self):
        from threading import Event
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtTest import QTest
        from core.reviewer_core import V5AnnotationSession
        import time
        w=self.w;started=Event();release=Event();finished=Event()
        w.edit_tabs.setCurrentIndex(0)
        w.slider.setRange(1,100)
        w.slider.resize(300,w.slider.height())
        track=w.slider.track_rect()
        seeks=[]
        w.slider.seekRequested.connect(seeks.append)
        before=w.session.working_df.copy();revision=w.session.navigation_revision
        redo=EditCommand('class',dict(track_id=1,**{'class':'bee'}));w.session.redo_commands=[redo]
        def slow(session,command):
            try:
                self.assertIsNot(session,w.session)
                session.working_df.loc[:,'x']=-999.
                session.working_info_points['pending']='discard'
                started.set();release.wait(3)
                return True
            finally:finished.set()
        def cancel_when_started():
            if not started.is_set():
                QTimer.singleShot(2,cancel_when_started);return
            tabs=w.edit_tabs.tabBar()
            QTest.mouseClick(tabs,Qt.LeftButton,pos=tabs.tabRect(2).center())
            start=QPoint(track.left()+track.width()//4,track.center().y())
            end=QPoint(track.left()+track.width()//2,track.center().y())
            QTest.mousePress(w.slider,Qt.LeftButton,pos=start)
            QTest.mouseMove(w.slider,end)
            QTest.mouseRelease(w.slider,Qt.LeftButton,pos=end)
            QApplication.sendEvent(w.id_edit,QKeyEvent(QEvent.KeyPress,Qt.Key_Escape,Qt.NoModifier))
        QTimer.singleShot(2,cancel_when_started)
        try:
            with patch.object(V5AnnotationSession,'apply_incremental',slow),patch.object(w,'after_model_changed') as changed, \
                 patch.object(w,'prepare_for_annotation_edit',return_value=True),patch('ui.edit_commands.QMessageBox.critical') as error:
                start=time.perf_counter()
                self.assertFalse(w.confirm_and_apply(EditCommand('class',dict(track_id=1,**{'class':'hornet'})),confirm=False))
                self.assertLess(time.perf_counter()-start,1)
                self.assertEqual(w.edit_tabs.currentIndex(),2)
                self.assertGreaterEqual(len(seeks),2)
                self.assertGreater(seeks[-1],seeks[0])
                changed.assert_not_called();error.assert_not_called()
                pd.testing.assert_frame_equal(w.session.working_df,before)
                self.assertEqual(w.session.commands,[]);self.assertEqual(w.session.redo_commands,[redo])
                self.assertEqual(w.session.navigation_revision,revision)
                self.assertNotIn('pending',w.session.working_info_points)
                self.assertIn('canceled',w.statusBar().currentMessage())
                release.set();self.assertTrue(finished.wait(2));self.app.processEvents()
                pd.testing.assert_frame_equal(w.session.working_df,before)
        finally:
            release.set()

    def test_loading_allows_tab_click_and_escape_before_the_worker_finishes(self):
        from threading import Event
        from PySide6.QtCore import QTimer
        from PySide6.QtTest import QTest
        from workers.document_load import DocumentLoadJob

        w = self.w
        started, release = Event(), Event()
        observed = []
        source = w.session
        def slow(_cancelled):
            started.set()
            release.wait(3)
        job = DocumentLoadJob(slow)
        def use_controls():
            if not started.is_set():
                QTimer.singleShot(2, use_controls)
                return
            tabs = w.command_mode_tabs
            position = tabs.tabBar().tabRect(tabs.indexOf(w.file_tab_widget)).center()
            QTest.mouseClick(tabs.tabBar(), Qt.LeftButton, pos=position)
            observed.append(tabs.currentWidget() is w.file_tab_widget)
            observed.append(not job.done.is_set())
            observed.append(not w.confirm_and_apply(EditCommand('delete', {}), confirm=False))
            QTest.keyClick(w.canvas, Qt.Key_Escape)
        QTimer.singleShot(2, use_controls)
        try:
            with self.assertRaises(InterruptedError):
                w.wait_document_load(job, getattr(w, '_document_load_generation', 0))
            self.assertEqual(observed, [True, True, True])
            self.assertTrue(job.cancelled.is_set())
            self.assertIs(w.session, source)
        finally:
            release.set()
            job.done.wait(3)

    def test_change_and_split_scopes_in_both_directions(self):
        w = self.w
        cases = ((False, False, '5', [5]), (True, False, '5', list(range(5, 11))),
                 (True, True, '5', list(range(1, 6))), (True, True, '4-6,8', [4, 5, 6, 8]))
        for split, reverse, text, expected in cases:
            with self.subTest(split=split, reverse=reverse, text=text):
                w.session.commands.clear()
                w.session.rebuild()
                w.selected_track_ids = {1}
                w.id_edit.setText('1')
                w.range_edit.setText(text)
                w.split_new_id_edit.setText('9')
                w.all_frames_check.setChecked(False)
                w.reverse_play_check.setChecked(reverse)
                with patch.object(w,'ask_confirm_edit',return_value='apply') as confirm, \
                        patch.object(w,'after_model_changed'):
                    (w.split_btn if split else w.change_id_btn).click()
                self.assertEqual(w.session.track_frames(9), expected)
                self.assertTrue(confirm.call_args.kwargs['allow_all'])
                self.assertTrue(confirm.call_args.kwargs['default_yes'])

    def test_split_with_all_frames_defaults_to_apply_on_range(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        w = self.w
        w.selected_track_ids = {1}
        w.id_edit.setText('1')
        w.range_edit.setText('5')
        w.split_new_id_edit.setText('9')
        observed = []

        def inspect_dialog():
            dialog = QApplication.activeModalWidget()
            focus = dialog.focusWidget()
            observed.append((focus.text(), focus.isDefault()))
            dialog.reject()

        for action in (w.split_btn, w.change_id_btn):
            w.all_frames_check.setChecked(True)
            QTimer.singleShot(0, inspect_dialog)
            action.click()
        self.assertEqual(observed[0], ('Apply on Range', True))
        self.assertEqual(observed[1][0].replace('&', ''), 'Yes')
        self.assertTrue(observed[1][1])

    def test_apply_on_all_checks_new_conflicts_and_can_keep_either_or_skip(self):
        from PySide6.QtWidgets import QMessageBox
        w = self.w
        df = w.session.base_df
        w.session.base_df = df.loc[df.track_id.ne(2) | df.frame.between(7, 8)].copy()
        choices = ((QMessageBox.Yes, (2, 7), False), (QMessageBox.No, (1, 7), False),
                   (QMessageBox.Ignore, (2, 7), True), (QMessageBox.Cancel, (2, 7), True))
        for answer, keep, preserve_source in choices:
            with self.subTest(answer=answer):
                w.session.commands.clear()
                w.session.rebuild()
                w.selected_track_ids = {1}
                w.id_edit.setText('1')
                w.range_edit.setText('5')
                w.split_new_id_edit.setText('2')
                w.all_frames_check.setChecked(False)
                source_uid = w.session.track_rows(1).loc[lambda rows:rows.frame.eq(7),'_review_uid'].iloc[0]
                target_uid = w.session.track_rows(2).loc[lambda rows:rows.frame.eq(7),'_review_uid'].iloc[0]
                with patch.object(w, 'ask_confirm_edit', return_value='all'), \
                        patch.object(w,'after_model_changed'), \
                        patch.object(w,'confirm_merge_overlap',return_value=answer) as conflict:
                    w.change_id_btn.click()
                self.assertEqual(conflict.call_args.args, (2,1,(7,8)))
                row = w.session.track_rows(2).loc[lambda rows: rows.frame.eq(keep[1])]
                self.assertEqual(row['_review_uid'].tolist(),[source_uid if keep[0]==1 else target_uid])
                self.assertEqual(7 in w.session.track_frames(1), preserve_source)
                if answer != QMessageBox.Cancel:
                    self.assertEqual(len(w.session.commands), 1)
                    with patch.object(w.session, 'rebuild', side_effect=AssertionError('Undo replayed history')):
                        w.session.undo()
                    self.assertEqual(w.session.track_frames(1), list(range(1, 11)))
                    self.assertEqual(w.session.track_frames(2), [7, 8])
                    w.session.redo()
                    self.assertEqual(w.session.track_rows(2).loc[lambda rows:rows.frame.eq(7),'_review_uid'].tolist(),
                                     [source_uid if keep[0] == 1 else target_uid])
                else:
                    self.assertFalse(w.session.commands)

    def test_successful_isolated_edit_keeps_fast_undo_and_does_not_copy_old_commands(self):
        w=self.w;before=w.session.working_df
        command=EditCommand('class',dict(track_id=1,**{'class':'hornet'}))
        with patch.object(w,'prepare_for_annotation_edit',return_value=True),patch.object(w,'after_model_changed'), \
             patch('ui.edit_commands.QMessageBox.critical') as error:
            self.assertTrue(w.confirm_and_apply(command,confirm=False));error.assert_not_called()
        self.assertIs(w.session.commands[-1],command)
        self.assertTrue(w.session.track_rows(1)['class'].eq('hornet').all())
        self.assertTrue(before.loc[before.track_id.eq(1),'class'].eq('bee').all())
        w.begin_processing()
        try:
            with patch.object(type(w.session),'rebuild',side_effect=AssertionError('undo replayed History')):
                self.assertIs(w.session.undo(),command)
        finally:w.end_processing()
        self.assertTrue(w.session.track_rows(1)['class'].eq('bee').all())


    def test_canceled_continuous_finalize_retains_pending_commands_and_step_undo(self):
        from workers.annotation_edit import EditCancelled
        w=self.w
        command=EditCommand('update_box',dict(track_id=1,ranges=[(5,5)],box={'x':88.}))
        w.session.stage_position_command(command)
        w._continuous_change_commands=[command];w._continuous_change_track_id=1
        step={'pending':True};w._continuous_steps=[step]
        before=w.session.working_df.copy()
        with patch.object(w,'run_session_edit',side_effect=EditCancelled()),patch.object(w,'after_model_changed') as changed:
            self.assertFalse(w.finalize_continuous_change())
            changed.assert_not_called()
        self.assertEqual(w._continuous_change_commands,[command])
        self.assertEqual(w._continuous_steps,[step]);self.assertEqual(w._continuous_change_track_id,1)
        self.assertFalse(w.session.commands)
        pd.testing.assert_frame_equal(w.session.working_df,before)

    def test_edit_error_discards_partial_mutations(self):
        from core.reviewer_core import V5AnnotationSession
        w=self.w;before=w.session.working_df.copy()
        def broken(session,command):
            session.working_df.loc[:,'x']=-1.
            session.working_info_points['temporary']='not published'
            raise ValueError('test edit failure')
        with patch.object(V5AnnotationSession,'apply_incremental',broken),patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch('ui.edit_commands.QMessageBox.critical') as error:
            self.assertFalse(w.confirm_and_apply(EditCommand('delete',dict(track_id=1)),confirm=False))
            error.assert_called_once()
        pd.testing.assert_frame_equal(w.session.working_df,before)
        self.assertFalse(w.session.commands);self.assertNotIn('temporary',w.session.working_info_points)


    def test_deleted_merge_rows_do_not_produce_overlap_or_arrow_and_gaps_can_refill(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=float(f),y=20.,w=10.,h=10.,analysis_keep=keep,**{'class':'bee'})
            for tid,f,keep in ((1,1,1),(1,2,0),(1,3,1),(2,2,0),(2,4,1))])
        w.session.rebuild();w.current_frame=2;w.active_track_id=1;w.selected_track_ids={1}
        w.active_uid=str(w.session.track_rows(1).loc[lambda x:x.frame.eq(2)].iloc[0]['_review_uid'])
        self.assertEqual(w._merge_slider_ranges(1,[2]), ([(1,1),(3,3)],[(4,4)],[]))
        self.assertIsNone(w.selection_indicator_target_for_frame(2))
        self.assertIsNone(w.selection_indicator_target_for_uid(w.active_uid))
        w.anchor_field_edits['a']['id'].setText('1');w.anchor_field_edits['b']['id'].setText('1')
        w.anchor_field_edits['a']['frame'].setText('1');w.anchor_field_edits['b']['frame'].setText('3')
        with patch.object(w,'after_model_changed'),patch.object(w,'ask_confirm_edit',return_value='apply'):
            w.command_interpolate()
        self.assertEqual(len(w.session.frame_rows(2,drawable_only=True)),1)

    def test_merge_interpolation_ignores_range_but_skips_target_to_target_gaps(self):
        w=self.w
        frames={1:(1,2,7,8,14,15,18,19),2:(4,5),3:(11,12)}
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=float(f),y=20.,w=10.,h=10.,**{'class':'bee'})
                                      for tid,values in frames.items() for f in values]+
                                     [dict(frame=f,track_id=1,x=0.,y=0.,w=10.,h=10.,analysis_keep=0,**{'class':'bee'}) for f in (3,6,9,10,13,16,17)])
        w.session.base_df['analysis_keep']=w.session.base_df.analysis_keep.fillna(1)
        w.session.rebuild();w.id_interpolate_between_check.setChecked(True)
        anchors,gaps=w.merge_interpolation_plan(1,[2,3],[(4,5),(11,12)])
        self.assertEqual(gaps,[(3,3),(6,6),(9,10),(13,13)])
        w.session.add_command(EditCommand('interpolate',dict(track_id=1,anchors=anchors,gap_ranges=gaps,override_existing=False)))
        self.assertTrue({3,6,9,10,13}.issubset(w.session.track_frames(1)))
        self.assertTrue({16,17}.isdisjoint(w.session.track_frames(1)))

    def test_multiple_selection_uses_id_colors_and_merge_bands_have_id_labels(self):
        w=self.w
        w.selected_track_ids={1,2};w.merge_target_edit.setText('1');w.merge_source_edit.setText('2')
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(w.id_tab_widget)
        w.id_color_overrides={1:(240,10,10),2:(10,180,50)}
        w.update_slider_marks()
        self.assertEqual({rgb for a,b,rgb in w.slider.id_segments},{(240,10,10),(10,180,50)})
        self.assertEqual({segment[3] for segment in w.slider.merge_id_segments},{'001','002'})
        w.selected_track_ids={1};w.update_slider_marks();self.assertEqual(w.slider.id_segments,[])

    def test_swap_open_and_huge_endpoints_share_bounded_preview_and_submit(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=f,y=20,w=10,h=10,**{'class':'bee'})
            for tid,start,end in ((848,10002,10300),(959,10002,10354)) for f in (start,end)])
        w.session.rebuild()
        w.swap_mode_combo.setCurrentText('Exchange')
        w.swap_field_edits['begin']['frame'].setText('10002')
        w.swap_field_edits['begin']['ids'].setText('848,959')
        w.swap_field_edits['end']['ids'].clear()
        for end in ('',str(10**30),'99999'):
            w.swap_field_edits['end']['frame'].setText(end)
            mode,ids,anchors,ranges=w.identity_review.inputs()
            self.assertEqual(ranges,[(10002,10354)])
            with patch.object(w,'confirm_and_apply') as apply:
                w.command_swap_rows()
            command=apply.call_args.args[0]
            self.assertEqual(command.params['ranges'],ranges)
            self.assertIn('10002-10354',w.session.preview_command(command))
            if end:
                self.assertNotIn(end,w.session.preview_command(command))
        w.swap_field_edits['begin']['frame'].clear()
        self.assertEqual(w.identity_review.inputs()[3],[(10002,10354)])
        for fields in w.swap_field_edits.values():
            fields['frame'].clear();fields['ids'].clear()
        w.selected_track_ids={848,959};w.id_edit.setText("848,959")
        self.assertEqual(w.identity_review.inputs()[1:4],([848,959],[10002,10354],[(10002,10354)]))

    def test_open_scope_confirmation_counts_only_actual_selected_frames(self):
        w=self.w
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=f,y=20,w=10,h=10,**{'class':'bee'})
            for tid,frames in ((1,[2,4,9]),(2,[1,50])) for f in frames])
        w.session.rebuild();w.selected_track_ids={1};w.id_edit.setText('1')
        w.all_frames_check.setChecked(False);w.range_edit.setText('4-')
        self.assertEqual(w.selected_edit_scope_text(w.current_ranges()),'4-9 (2 frame(s))')
        text=w.session.preview_command(EditCommand('set_id',dict(track_id=1,ranges=[(4,10**30)],new_id=3)))
        self.assertIn('4-9 (2 frame(s))',text)
        self.assertNotIn('50',text)

    def test_post_edit_invalidation_visits_existing_frames_only_with_manual_tracks(self):
        from contextlib import ExitStack
        from unittest.mock import Mock
        import ui.edit_commands
        w=self.w
        w.manual_bundle=object()
        model=Mock()
        model.candidates=pd.DataFrame(dict(manual_frame_aligned=[1,17]))
        w.manual_binding_model=model
        w.manual_points_by_frame={12:[]}
        w.manual_match_preview_active=False
        def bounded_range(*args):
            r=range(*args)
            if r.stop-r.start>10000:raise AssertionError('expanded an unbounded edit range')
            return r
        patched=('capture_edit_selection_state','restore_edit_selection_state','sync_manual_match_button_state',
            'invalidate_binding_overlay_caches','update_manual_match_summary','refresh_bounds','refresh_filter_fields',
            'schedule_overlay_snapshot_rebuild','show_frame','update_selected_info','refresh_display',
            'update_window_title','schedule_local_manual_match','update_history_table')
        try:
            with ExitStack() as stack:
                stack.enter_context(patch.object(ui.edit_commands,'range',bounded_range,create=True))
                mocks={name:stack.enter_context(patch.object(w,name)) for name in patched}
                w.after_model_changed('huge range',command=EditCommand('swap_range',dict(id_a=1,id_b=2,ranges=[(1,10**30)])))
                frames=mocks['schedule_local_manual_match'].call_args.kwargs['frames']
                self.assertEqual(frames,set(w.session.frame_index)|{12,17})
                mocks['update_history_table'].assert_not_called()
        finally:
            w.manual_bundle=None

    def test_continuous_batch_collects_intervals_without_enumerating_frame_values(self):
        command=self.w.combined_change_command([
            EditCommand('update_box',dict(track_id=1,ranges=[(1,10**12)],box=dict(x=1.))),
            EditCommand('update_box',dict(track_id=2,ranges=[(5,8)],box=dict(x=2.)))],
            manual_frames={-1,0})
        self.assertEqual(command.params['ranges'],[(-1,10**12)])

    def test_continuity_bands_cover_whole_ids_but_duplicates_keep_matched_frames(self):
        w=self.w;review=w.identity_review
        spans={1:((1,4),(9,11),(21,23)),2:((30,35),(45,48)),3:((60,80),)}
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=f,y=20,w=10,h=10,**{'class':'bee'})
            for tid,ranges in spans.items() for a,b in ranges for f in range(a,b+1)])
        w.session.rebuild()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(w.id_tab_widget)
        review.show_merge()
        records=[dict(id=tid,start=a,end=b,gap=0,distance=0,from_id=1,**extra)
            for tid,a,b,extra in ((1,10,11,{'reference':True}),(2,32,33,{}),
                                  (2,46,47,{}),(3,70,71,{'duplicate':True}))]
        review.merge_table.set_candidates(records)
        review.update_candidate_bands()
        actual={(label,int(a),int(b)) for a,b,_color,label,_id_color in review.candidate_segments()}
        self.assertEqual(actual,{('001',1,4),('001',9,11),('001',21,23),('002',30,35),('002',45,48),('003',70,71)})
        colors={rgb for a,b,rgb,label,_color in review.merge_segments if label=='002'}
        self.assertEqual(len(colors),1)
        w.session.base_df=w.session.base_df.loc[~w.session.base_df.frame.between(45,48)].copy()
        w.session.rebuild()
        self.assertNotIn(('002',45,48),{(label,a,b) for a,b,_rgb,label,_color in review.candidate_segments()})
        review.merge_dialog.close()

    def test_background_repaint_cannot_replace_pending_review_navigation(self):
        from unittest.mock import Mock
        from media.video_frame_reader import OrdinalVideoCapture
        w=self.w;w.cap=Mock(spec=OrdinalVideoCapture);w.frame_cache.clear();w.exact_paused_pending_frame=9
        with patch.object(w,'native_playback_enabled',return_value=False),patch.object(w,'request_exact_paused_frame') as request:
            w.show_frame(w.current_frame,update_panels=False);request.assert_not_called()
            self.assertEqual(w.exact_paused_pending_frame,9)
            w.show_frame(9,update_panels=True);self.assertEqual(request.call_args.args[0],9)
        w.exact_paused_pending_frame=None;w.cap=None

    def test_all_frame_confirmation_can_apply_only_visible_range_for_edit_commands(self):
        from PySide6.QtWidgets import QMessageBox
        w=self.w
        for operation in ('class','delete','set_id','merge'):
            w.session.commands=[];w.session.redo_commands=[];w.session.rebuild()
            w.active_track_id=1;w.selected_track_ids={1};w.id_edit.setText('1')
            w.all_frames_check.setChecked(True);w.range_edit.setText('5')
            w.class_combo.setCurrentText('hornet');w.split_new_id_edit.setText('7')
            w.merge_target_edit.setText('2');w.merge_source_edit.setText('1');w.id_interpolate_between_check.setChecked(False)
            with patch.object(w,'ask_confirm_edit',return_value='range') as ask,patch.object(w,'after_model_changed'), \
                    patch.object(w,'edit_confirmation_required',return_value=True), \
                    patch.object(w,'confirm_merge_overlap',return_value=QMessageBox.Yes):
                if operation=='merge':w.command_merge()
                elif operation=='set_id':w.command_change_id()
                else:getattr(w,'command_'+operation)()
            self.assertTrue(ask.call_args.kwargs.get('allow_range'))
            self.assertFalse(w.all_frames_check.isChecked())
            rows=w.session.working_df
            if operation=='delete':self.assertTrue(rows[rows.track_id.eq(1)&rows.frame.eq(5)].empty)
            elif operation=='class':self.assertEqual(rows.loc[rows.track_id.eq(1)&rows.frame.eq(5),'class'].iloc[0],'hornet')
            else:self.assertEqual(rows.loc[rows.frame.eq(5)&rows.track_id.eq(7 if operation=='set_id' else 2)].shape[0],1)
            self.assertTrue(rows.loc[rows.frame.ne(5)&rows.track_id.eq(1),'class'].eq('bee').all())

    def test_each_search_appends_batches_and_deduplicates_repeated_results(self):
        w=self.w;review=w.identity_review
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=x,y=20,w=10,h=10,**{'class':'bee'})
            for tid,start,end,x in ((1,1,3,0),(2,4,6,1),(3,20,22,200),(4,23,25,201)) for f in range(start,end+1)])
        w.session.rebuild();w.current_frame=3
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))):
            review.show_merge();review.merge_search_btn.click()
            self.assertEqual({r['id'] for r in review.merge_table.results},{1,2})
            w.active_track_id=3;w.active_uid=None;w.selected_track_ids={3};w.current_frame=22
            review.merge_search_btn.click()
            self.assertEqual({(r['id'],r['batch']) for r in review.merge_table.results},{(1,1),(2,1),(3,2),(4,2)})
            review.merge_search_btn.click()
            self.assertEqual(len(review.merge_table.results),4);self.assertEqual(review.merge_batch,3)
            self.assertIn('No new candidates',review.merge_status.text())
        review.merge_dialog.close()

    def test_duplicate_candidates_apply_only_each_source_matched_frames(self):
        from core.reviewer_core import EditCommand
        w=self.w;review=w.identity_review
        rows=[dict(frame=f,track_id=tid,x=0 if tid==1 or tid==2 and f in (2,3) or tid==3 and f in (6,7) else 100,
                   y=20,w=10,h=10,raw_track_id=tid,**{'class':'bee'}) for tid in (1,2,3) for f in range(1,11)]
        for operation in ('delete','merge'):
            w.session.commands=[];w.session.base_df=pd.DataFrame(rows);w.session.rebuild()
            w.active_track_id=1;w.active_uid=None;w.selected_track_ids={1};w.current_frame=1
            w.id_edit.setText('1');w.range_edit.setText('1-10');w.all_frames_check.setChecked(False)
            with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))),patch.object(w,'show_frame'):
                review.show_merge();review.merge_mode.setCurrentText('Duplicates');review.merge_search_btn.click()
                self.assertEqual([(r['id'],r['start'],r['end']) for r in review.merge_table.results],[(1,1,10),(2,2,3),(3,6,7)])
                self.assertEqual(review.merge_table.checked_ids(),{1})
                review.merge_table.selectAll();review.merge_matched_frames_btn.click()
                self.assertEqual(w._local_box_selection['merge_ranges'],{2:[(2,3)],3:[(6,7)]})
                self.assertEqual(len(w._local_box_selection['uids']),4)
                if operation=='delete':
                    command=EditCommand('delete',dict(track_ids=[2,3],ranges=w.current_ranges_quiet()))
                    w.mark_command_scope(command,all_frames=False);w.session.add_command(command)
                else:
                    with patch.object(w,'confirm_partial_merge',return_value='apply'),patch.object(w,'confirm_merge_overlap',return_value=__import__('PySide6.QtWidgets',fromlist=['QMessageBox']).QMessageBox.Yes),patch.object(w,'after_model_changed'):
                        w.command_merge()
                result=w.session.working_df
                self.assertEqual(set(result.loc[result.track_id.eq(2),'frame']),{1,4,5,6,7,8,9,10})
                self.assertEqual(set(result.loc[result.track_id.eq(3),'frame']),{1,2,3,4,5,8,9,10})
                self.assertEqual(len(result[result.track_id.eq(1)]),10)
            review.merge_dialog.close()

    def test_position_auto_next_uses_reverse_and_final_submit_stays_put(self):
        w=self.w
        w.change_continuous_check.setChecked(True);w.change_next_frame_check.setChecked(True)
        with patch.object(w,'command_apply_change',return_value=True), \
                patch.object(w,'change_edit_has_input',return_value=True), \
                patch.object(w,'step_continuous_change_frame') as step, \
                patch.object(w,'finalize_continuous_change'),patch.object(w,'set_change_edit_active'):
            w.submit_change_edit('apply');w.submit_change_edit('enter')
            step.assert_not_called()
            w.submit_change_edit('right');step.assert_called_once()
        w.set_widget_value_quietly(w.reverse_play_check,True)
        with patch.object(w,'sync_video_to_frame') as seek,patch.object(w,'schedule_continuous_change_fields'):
            w.step_continuous_change_frame()
        seek.assert_called_once_with(4,update_panels=False)
        with patch.object(w,'submit_change_edit',return_value=True) as submit:
            w.apply_change_btn.setChecked(True)
            w.apply_current_pending_operation()
        submit.assert_called_once_with('enter')

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        scope = test_settings_roundtrip.SettingsRoundtripTests.window(self, Path(folder.name)/'settings.ini')
        self.w = scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        w = self.w
        w._recovery_enabled = False
        w.session.set_video_info('sample.mp4', fps=25, total_frames=100, width=200, height=100)
        w.session.base_df = pd.DataFrame([
            dict(frame=f, track_id=tid, x=f*10, y=tid*20, w=5, h=5, **{'class': 'bee'})
            for tid in (1, 2) for f in range(1, 11)])
        w.session.rebuild()
        w.current_frame = 5
        w.active_track_id = 1
        w.selected_track_ids = {1}
        w.canvas.set_image(QImage(200, 100, QImage.Format.Format_RGB32))

    def test_partial_interpolation_capture_keeps_frame_without_selection(self):
        w = self.w
        w.selected_track_ids.clear()
        w.active_track_id = None
        w.active_manual_track_name = 'old manual track'
        w.active_manual_frame = 9
        w.selected_manual_keys.clear()
        w.selected_manual_whole_track_names.clear()
        with patch.object(w, 'current_active_row', return_value=None), \
             patch.object(w, 'manual_track_rows', return_value=pd.DataFrame()) as rows, \
             patch('ui.operations.interpolate.QMessageBox.warning') as warning:
            w.use_a_btn.click()
            w.use_b_btn.click()
        self.assertNotIn(unittest.mock.call('old manual track'), rows.call_args_list)
        for fields in w.anchor_field_edits.values():
            self.assertEqual(fields['frame'].text(), '5')
            self.assertEqual(fields['id'].text(), '')
        warning.assert_not_called()

    def test_partial_capture_does_not_reuse_geometry_from_another_frame(self):
        w = self.w
        fields = w.anchor_field_edits['a']
        fields['frame'].setText('1')
        fields['x'].setText('99')
        with patch.object(w, 'current_active_row', return_value=None), \
             patch.object(w, 'current_active_manual_point', return_value=None):
            w.use_a_btn.click()
        self.assertEqual(fields['id'].text(), '001')
        self.assertEqual(fields['frame'].text(), '5')
        self.assertEqual(fields['x'].text(), '')

    def test_swap_accepts_zero_one_then_two_ids(self):
        w = self.w
        with patch.object(w, 'current_swap_selection_rows', return_value=[]), \
             patch('ui.operations.interpolate.QMessageBox.warning') as warning:
            w.selected_track_ids.clear()
            w.active_track_id = None
            w.use_swap_a_btn.click()
            self.assertEqual(w.swap_field_edits['begin']['frame'].text(), '5')
            w.selected_track_ids = {1}
            w.use_swap_a_btn.click()
            self.assertEqual(w.swap_field_edits['begin']['a'].text(), '001')
            self.assertEqual(w.swap_field_edits['begin']['b'].text(), '')
            w.selected_track_ids = {2}
            w.use_swap_a_btn.click()
            self.assertEqual(w.swap_field_edits['begin']['b'].text(), '002')
        warning.assert_not_called()

    def delete_interval(self, *, include=False, target=None, accept=True):
        w = self.w
        class ConfirmDialog(QDialog):
            def exec(dialog):
                from PySide6.QtWidgets import QDialogButtonBox
                delete = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
                self.assertTrue(delete.isDefault())
                self.assertIs(dialog.focusWidget(), delete)
                dialog.findChild(QCheckBox).setChecked(include)
                if target is not None:
                    dialog.findChild(QComboBox).setEditText(target)
                return QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected
        def apply(command, **kwargs):
            w.session.add_command(command)
            return True
        with patch('ui.operations.interpolate.QDialog', ConfirmDialog), \
             patch.object(w, 'confirm_and_apply', side_effect=apply) as applied:
            w.command_delete_interpolation_interval()
        return applied

    def endpoints(self, a=3, b=7, id_a='1', id_b='1'):
        for which, frame, tid in (('a', a, id_a), ('b', b, id_b)):
            fields = self.w.anchor_field_edits[which]
            fields['frame'].setText(str(frame))
            fields['id'].setText(tid)

    def test_interpolation_range_capture_keeps_disjoint_delete_scope(self):
        w = self.w
        w.id_edit.setText('1')
        w.range_edit.setText('2, 9')
        w.use_a_btn.click()
        self.delete_interval(include=False).assert_not_called()
        w.range_edit.setText('7-9, 2, 4-5')
        w.use_b_btn.click()
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(), '2')
        self.assertEqual(w.anchor_field_edits['b']['frame'].text(), '9')
        self.assertEqual(w.interpolation_range_draft(), (1, [(2,2), (4,5), (7,9)]))
        w.range_edit.setText('1-10')
        history = w.operation_input_history
        draft = history.draft('interpolate', history.values('interpolate'), w.current_frame)
        w.clear_interpolation_fields()
        self.assertTrue(history.restore(draft))
        applied = self.delete_interval(include=True)
        self.assertEqual(applied.call_args.args[0].params['ranges'], [(2,2), (4,5), (7,9)])
        self.assertEqual(w.session.track_frames(1), [1,3,6,10])
        self.assertEqual(w.session.track_frames(2), list(range(1,11)))

    def test_selected_interpolation_replaces_each_run_and_singleton(self):
        w = self.w
        source = w.session.base_df
        for frame, x in ((4,140), (6,160), (8,180)):
            source.loc[source.track_id.eq(1) & source.frame.eq(frame),'x'] = x
        w.session.rebuild()
        w.id_edit.setText('1')
        w.range_edit.setText('3-5, 8')
        w.use_a_btn.click()
        with patch.object(w, 'ask_confirm_edit', return_value='apply'):
            w.interpolate_btn.click()
        values = w.session.track_rows(1).set_index('frame')['x']
        self.assertEqual(values.loc[[4,6,8]].tolist(), [40,160,80])
        self.assertEqual(w.session.commands[-1].params['gap_ranges'], [(3,5), (8,8)])

    def test_selected_interpolation_fills_only_selected_part_of_gap(self):
        w = self.w
        source = w.session.base_df
        w.session.base_df = source.loc[~(source.track_id.eq(1) & source.frame.between(3,5))]
        w.session.rebuild()
        w.id_edit.setText('1')
        w.range_edit.setText('3, 8')
        w.use_a_btn.click()
        with patch.object(w, 'ask_confirm_edit', return_value='apply'):
            w.interpolate_btn.click()
        self.assertEqual(w.session.track_frames(1), [1,2,3,6,7,8,9,10])
        self.assertEqual(w.session.commands[-1].params['gap_ranges'], [(3,3)])

    def test_endpoint_delete_preserves_common_scope_and_other_id(self):
        w = self.w
        self.endpoints(a=7, b=3)
        w.id_edit.setText('2')
        w.range_edit.setText('1-100')
        w.set_widget_value_quietly(w.all_frames_check, True)
        applied = self.delete_interval()
        command = applied.call_args.args[0]
        self.assertEqual(command.params, {'track_id': 1, 'ranges': [(4, 6)]})
        self.assertEqual(w.session.track_rows(1).frame.tolist(), [1, 2, 3, 7, 8, 9, 10])
        self.assertEqual(len(w.session.track_rows(2)), 10)
        self.assertEqual(len(w.session.commands), 1)
        self.assertEqual(w.id_edit.text(), '2')
        self.assertEqual(w.range_edit.text(), '1-100')
        self.assertTrue(w.all_frames_check.isChecked())
        w.session.undo()
        self.assertEqual(len(w.session.track_rows(1)), 10)

    def test_endpoint_delete_explicit_target_and_include_endpoints(self):
        self.endpoints(id_a='1', id_b='2')
        applied = self.delete_interval(include=True, target='2')
        self.assertEqual(applied.call_args.args[0].params, {'track_id': 2, 'ranges': [(3, 7)]})
        self.assertEqual(len(self.w.session.track_rows(1)), 10)

    def test_cancel_delete_and_empty_interior_leave_data_unchanged(self):
        self.endpoints()
        self.delete_interval(accept=False).assert_not_called()
        self.endpoints(a=3, b=4)
        self.delete_interval().assert_not_called()
        self.assertEqual(len(self.w.session.commands), 0)

    def test_partial_anchors_show_only_on_interpolate_page(self):
        w = self.w
        self.endpoints()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        w.update_slider_marks()
        self.assertEqual(w.slider.interpolation_anchors, [('A', 3), ('B', 7)])
        w.edit_tabs.setCurrentIndex(0)
        self.assertEqual(w.slider.interpolation_anchors, [])

    def test_continuous_right_click_ignores_visible_page_and_camera_selection(self):
        w = self.w
        w.change_continuous_check.setChecked(True)
        w.apply_change_btn.setChecked(True)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        w.show_calibration_page(w.camera_tab_widget)
        w.selected_camera_anchor_index = 0
        with patch.object(w, 'submit_change_edit', return_value=True) as submit, \
             patch.object(w, 'add_camera_motion_keyframe') as camera:
            w.handle_canvas_confirm_requested()
        submit.assert_called_once_with('right')
        camera.assert_not_called()

    def test_goto_hive_symbol_does_not_intercept_canvas_selection(self):
        w = self.w
        w.session.working_hive_x_px = 50
        w.session.working_hive_y_px = 20
        with patch.object(w, 'show_frame'), patch.object(w, 'request_selection_indicator'):
            w.handle_canvas_click(50, 20, False, False)
        self.assertIsNone(w.picking_marker_key)
        self.assertEqual(w.active_track_id, 1)

    def test_continuous_right_click_reaches_canvas_with_pending_tracking(self):
        from tracking.tracking_models import TrackingBuffer
        w = self.w
        w.change_continuous_check.setChecked(True)
        w.apply_change_btn.setChecked(True)
        ctrl = w.tracking_controller
        ctrl.buffer = TrackingBuffer(w.session,1,'bee','manual')
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(20,20), QPointF(20,20),
                           Qt.MouseButton.RightButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
        try:
            with patch.object(w,'submit_change_edit',return_value=True) as submit, patch.object(ctrl,'finish') as finish:
                QApplication.sendEvent(w.canvas,event)
            submit.assert_called_once_with('right')
            finish.assert_not_called()
        finally:
            ctrl.buffer = None

    def test_manual_interval_delete_uses_named_target_not_current_selection(self):
        w = self.w
        w.manual_bundle = SimpleNamespace(tracks=[pd.DataFrame([
            dict(manual_track_name=name,frame=f,x_px=20,y_px=20) for f in range(1,6)])
            for name in ('target','other')])
        w.selected_manual_keys = {('other',3,0)}
        with patch.object(w,'manual_aligned_frames_for_track',side_effect=lambda track: track['frame']), \
             patch.object(w,'push_manual_undo') as undo, patch.object(w,'rebuild_manual_track_views'):
            self.assertEqual(w.apply_manual_delete([(2,4)],names={'target'}),3)
        undo.assert_called_once()
        self.assertEqual(w.manual_bundle.tracks[0].frame.tolist(),[1,5])
        self.assertEqual(w.manual_bundle.tracks[1].frame.tolist(),[1,2,3,4,5])

    def test_ctrl_release_delays_trail_picking_and_second_press_restarts_wait(self):
        w = self.w
        w.trail_before_check.setChecked(True)
        w.before_trail_simple_check.setChecked(True)
        w.pick_trail_check.setChecked(True)
        w.pick_all_check.setChecked(True)
        interaction = w.tracking_input
        pos = interaction.point(40, 20)
        self.assertIsNotNone(interaction.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier))
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            interaction.eventFilter(w.canvas, QKeyEvent(kind, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        self.assertTrue(interaction.pick_resume_timer.isActive())
        self.assertEqual(interaction.pick_resume_timer.interval(), 3000)
        self.assertIsNone(interaction.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier))
        interaction.eventFilter(w.canvas, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        self.assertFalse(interaction.pick_resume_timer.isActive())
        interaction.eventFilter(w.canvas, QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier))
        self.assertTrue(interaction.pick_resume_timer.isActive())
        interaction.pick_resume_timer.stop()
        self.assertIsNotNone(interaction.nearest_trail_point(pos, modifiers=Qt.KeyboardModifier.NoModifier))
        self.assertTrue(w.pick_trail_check.isChecked())

    def test_continuous_add_updates_yellow_and_green_bands_immediately(self):
        w = self.w
        w.change_continuous_check.setChecked(True)
        w.apply_change_btn.setChecked(True)
        w.id_edit.setText('1')
        w.range_edit.setText('20')
        w.current_frame = 20
        w.set_widget_value_quietly(w.all_frames_check, False)
        for widget, value in ((w.x_edit, 40), (w.y_edit, 50), (w.w_edit, 9), (w.h_edit, 11)):
            widget.setText(str(value))
        with patch.object(w, 'edit_confirmation_required', return_value=False), \
             patch.object(w, 'update_change_preview'), patch.object(w, 'restore_continuous_draw_preview'):
            self.assertTrue(w.command_update_box(['x','y','w','h']))
        self.assertIn((20, 20), w.slider.id_ranges)
        self.assertEqual(w.slider.extra_bands, [([(20, 20)], (40,210,80), 10)])
        with patch.object(w, 'seek_frame'):
            self.assertTrue(w.undo_continuous_step())
            self.assertNotIn((20, 20), w.slider.id_ranges)
            self.assertEqual(w.slider.extra_bands, [])
            self.assertTrue(w.undo_continuous_step(redo=True))
        self.assertIn((20, 20), w.slider.id_ranges)
        self.assertEqual(w.slider.extra_bands[0][0], [(20, 20)])


    def test_over_time_merge_many_ids_keeps_last_source_and_only_fills_bounded_gap(self):
        w = self.w
        rows = [dict(frame=f, track_id=10000+f, x=float(f), y=20., w=8., h=6.,
                     analysis_keep=1, **{'class': 'bee'}) for f in range(1, 604) if f != 601]
        rows.append(dict(rows[-1], track_id=10001, y=80., frame=605))
        w.session.base_df = pd.DataFrame(rows)
        w.session.rebuild()
        w.all_ids_check.setChecked(True)
        w.all_frames_check.setChecked(False)
        w.range_edit.setText('1-603')
        w.choose_range_over_time_check.setChecked(True)
        w.choose_range_mode_combo.setCurrentIndex(w.choose_range_mode_combo.findData('center'))
        with patch.object(w, 'show_frame'), patch.object(w, 'update_slider_marks'):
            w.start_box_range_select()
            w.select_boxes_in_video_rect(dict(x=310, y=20, w=620, h=30))
            w.start_id_pair_select()
        self.assertEqual(len(w.parse_id_text(w.merge_source_edit.text())), 601)
        w.id_interpolate_between_check.setChecked(True)
        with patch.object(w, 'confirm_partial_merge', return_value='apply') as confirm, \
                patch.object(w, 'prepare_for_annotation_edit', return_value=True), \
                patch.object(w, 'after_model_changed'):
            w.command_merge()
        self.assertEqual(confirm.call_args.args[0].count('1-600, 602-603'), 1)
        target = w.session.track_rows(10001, kept_only=True).set_index('frame')
        # Interpolate between also joins the last transferred fragment to
        # the existing target at 605, even outside the selected source range.
        self.assertEqual(sorted(target.index), list(range(1, 606)))
        self.assertEqual(target.loc[604, 'y'], 50.)
        self.assertEqual(target.loc[[600, 601, 602, 603], 'x'].tolist(), [600., 601., 602., 603.])
        self.assertEqual(target.loc[605, 'y'], 80.)
        self.assertEqual(len(w.session.working_df), len(target))

    def test_select_many_merge_sources_preserves_complete_ids_and_ranges(self):
        w = self.w
        ids = set(range(10000, 36000, 2))
        w.selected_track_ids = ids
        w.active_track_id = min(ids)
        w.merge_target_edit.clear()
        # The default QLineEdit limit truncates this selection in the middle of an ID.
        text = ', '.join(map(str, sorted(ids)))
        self.assertGreater(len(text), 32767)
        for field in (w.merge_source_edit, w.id_edit, w.range_edit):
            field.setText(text)
            self.assertEqual(len(field.text()), len(text))
            field.clear()
        changes = []
        w.merge_source_edit.textChanged.connect(changes.append)
        with patch.object(w, 'update_slider_marks'):
            w.start_id_pair_select()
        self.assertEqual(int(w.merge_target_edit.text()), min(ids))
        self.assertEqual(w.parse_id_text(w.merge_source_edit.text()), ids - {min(ids)})
        self.assertEqual(len(changes), 1)

    def test_merge_m_adds_n_removes_and_marks_update_immediately(self):
        w=self.w
        with patch.object(w,'refresh_display'),patch.object(w,'show_frame'):
            w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(w.id_tab_widget)
            w.active_track_id=2;w.selected_track_ids={2};w.merge_target_edit.setText('1')
            event=lambda key:QKeyEvent(QEvent.KeyPress,key,Qt.NoModifier)
            w.keyPressEvent(event(Qt.Key_M))
            self.assertEqual(w.parse_id_text(w.merge_source_edit.text()),{2})
            self.assertEqual(w.slider.source_ranges,[(1,10)])
            w.keyPressEvent(event(Qt.Key_M))
            self.assertEqual(w.parse_id_text(w.merge_source_edit.text()),{2})
            w.keyPressEvent(event(Qt.Key_N))
            self.assertEqual(w.merge_source_edit.text(),'')
            self.assertEqual(w.slider.source_ranges,[])
            w.merge_source_edit.setText('2');w.current_frame=20
            w.keyPressEvent(event(Qt.Key_N))
            self.assertEqual(w.parse_id_text(w.merge_source_edit.text()),{2})

    def test_merge_shortcuts_and_outlines_work_across_all_edit_subpages(self):
        from PySide6.QtGui import QPainter
        w = self.w
        image = QImage(720, 420, QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        event = lambda key: QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier)
        try:
            with patch.object(w, 'show_frame'), patch.object(w, 'refresh_display'), \
                    patch.object(w.identity_review, 'frame_items', return_value=[]), \
                    patch.object(painter, 'drawPolygon') as draw:
                for page in range(w.edit_tabs.count()):
                    with self.subTest(page=w.edit_tabs.tabText(page)):
                        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
                        w.edit_tabs.setCurrentIndex(page)
                        w.current_frame=5;w.active_track_id=2;w.selected_track_ids={2}
                        w.merge_target_edit.setText('1');w.merge_source_edit.clear()
                        w.keyPressEvent(event(Qt.Key_M))
                        self.assertEqual(w.parse_id_text(w.merge_source_edit.text()), {2})
                        draw.reset_mock()
                        w.identity_review.paint(painter)
                        self.assertEqual(draw.call_count, 2)
                        w.keyPressEvent(event(Qt.Key_N))
                        self.assertEqual(w.merge_source_edit.text(), '')
                w.command_mode_tabs.setCurrentWidget(w.filter_tab_widget)
                w.keyPressEvent(event(Qt.Key_M))
                self.assertEqual(w.merge_source_edit.text(), '')
                draw.reset_mock()
                w.identity_review.paint(painter)
                self.assertEqual(draw.call_count, 0)
        finally:
            painter.end()

    def test_reverse_r_toggles_without_repeating(self):
        w=self.w
        with patch.object(w,'refresh_display'):
            event=QKeyEvent(QEvent.KeyPress,Qt.Key_R,Qt.NoModifier)
            self.assertTrue(w.playback_shortcut(event));self.assertTrue(w.reverse_play_check.isChecked())
            self.assertTrue(w.playback_shortcut(event));self.assertFalse(w.reverse_play_check.isChecked())
            repeated=QKeyEvent(QEvent.KeyPress,Qt.Key_R,Qt.NoModifier,'r',True)
            w.playback_shortcut(repeated);self.assertFalse(w.reverse_play_check.isChecked())

    def test_edge_and_segment_shortcuts_reuse_buttons_and_preserve_input(self):
        from ui.input import PlaybackFocusFilter
        w=self.w
        keys=((Qt.Key_Comma,Qt.NoModifier,',',True),
              (Qt.Key_Period,Qt.NoModifier,'.',False))
        with patch.object(w,'jump_edge') as jump:
            for key,mods,text,first in keys:
                self.assertTrue(w.playback_shortcut(QKeyEvent(QEvent.KeyPress,key,mods,text)))
                jump.assert_called_with(first=first)
            self.assertEqual(jump.call_count,2)
            self.assertFalse(w.playback_shortcut(QKeyEvent(QEvent.KeyPress,Qt.Key_Less,Qt.ShiftModifier,'<')))
            self.assertFalse(w.playback_shortcut(QKeyEvent(QEvent.KeyPress,Qt.Key_Greater,Qt.ShiftModifier,'>')))
            self.assertFalse(w.playback_shortcut(QKeyEvent(QEvent.KeyPress,Qt.Key_Less,Qt.ControlModifier,'<')))
        with patch.object(w,'jump_segment_edge') as segment:
            for key,first in ((Qt.Key_BracketLeft,True),(Qt.Key_BracketRight,False)):
                self.assertTrue(w.playback_shortcut(QKeyEvent(QEvent.KeyPress,key,Qt.NoModifier)))
                segment.assert_called_with(first=first)
            w.active_track_id=None;w.selected_track_ids.clear()
            w.playback_shortcut(QKeyEvent(QEvent.KeyPress,Qt.Key_BracketLeft,Qt.NoModifier))
            self.assertEqual(segment.call_count,2)
        focus_filter=PlaybackFocusFilter(w)
        event=QKeyEvent(QEvent.KeyPress,Qt.Key_BracketLeft,Qt.NoModifier,'[')
        with patch('ui.input.QApplication.focusWidget',return_value=w.id_edit),patch.object(w,'playback_shortcut') as shortcut:
            self.assertFalse(focus_filter.eventFilter(w.id_edit,event));shortcut.assert_not_called()
        dialog=QDialog(w)
        with patch.object(w,'playback_shortcut') as shortcut:
            self.assertFalse(focus_filter.eventFilter(dialog,event));shortcut.assert_not_called()

    def test_long_confirmation_scrolls_while_all_action_buttons_remain_visible(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QDialogButtonBox,QLabel,QPlainTextEdit
        w=self.w
        message='\n'.join(f'Merge ID {tid} into 3704 on 450.' for tid in range(500))
        for choice,expected in (('Yes','apply'),('No','cancel'),('Apply on all','all'),('Apply on Range','range')):
            errors=[]
            def inspect():
                dialog=QApplication.activeModalWidget()
                try:
                    text=dialog.findChild(QPlainTextEdit)
                    buttons=dialog.findChild(QDialogButtonBox)
                    self.assertEqual(text.toPlainText(),message)
                    notices=dialog.findChildren(QLabel)
                    self.assertTrue(any('Apply this command?' in label.text() and not text.isAncestorOf(label) for label in notices))
                    if choice=='Apply on all':
                        self.assertTrue(any('Current Range is not All frames.' in label.text() for label in notices))
                    self.assertTrue(text.isReadOnly())
                    self.assertGreater(text.verticalScrollBar().maximum(),0)
                    self.assertLess(dialog.height(),w.screen().availableGeometry().height())
                    self.assertLessEqual(dialog.width(),400)
                    default=next(button for button in buttons.buttons() if button.text()=='Apply on all') if choice=='Apply on all' else buttons.button(QDialogButtonBox.Yes)
                    self.assertIs(dialog.focusWidget(),default);self.assertTrue(default.isDefault())
                    for button in buttons.buttons():
                        self.assertTrue(button.isVisible())
                        self.assertLessEqual(button.mapTo(dialog,button.rect().bottomRight()).y(),dialog.height())
                    selected=(next(button for button in buttons.buttons() if button.text()=='Apply on all')
                              if choice=='Apply on all' else next(button for button in buttons.buttons() if button.text()=='Apply on Range')
                              if choice=='Apply on Range' else buttons.button(QDialogButtonBox.Yes if choice=='Yes' else QDialogButtonBox.No))
                    selected.click()
                except BaseException as exc:
                    errors.append(exc);dialog.reject()
            QTimer.singleShot(0,inspect)
            outcome=w.ask_confirm_edit(message,allow_all=choice=='Apply on all',allow_range=choice=='Apply on Range')
            if errors:raise errors[0]
            self.assertEqual(outcome,expected)
        self.assertFalse(w.session.commands)

    def test_over_time_rectangle_keeps_only_matched_frames_and_uid_scope(self):
        from core.reviewer_core import EditCommand
        w=self.w
        w.all_frames_check.setChecked(False);w.id_edit.setText('1');w.range_edit.setText('1-10')
        w.choose_range_over_time_check.setChecked(True)
        w.choose_range_mode_combo.setCurrentIndex(w.choose_range_mode_combo.findData('center'))
        w.start_box_range_select()
        with patch.object(w,'show_frame'):
            w.select_boxes_in_video_rect(dict(x=50,y=20,w=40,h=10))
        self.assertFalse(w.all_frames_check.isChecked())
        self.assertEqual(w.current_ranges(),[(3,7)])
        self.assertEqual(w.current_selected_ranges(),[(3,7)])
        self.assertEqual(len(w.selected_uids),5)
        command=EditCommand('delete',dict(track_id=1,ranges=[(1,10)]))
        w.mark_command_scope(command)
        self.assertEqual(len(command.params['target_uids']),5)
        mask=w.session._affected_mask(w.session.working_df,command)
        self.assertEqual(set(w.session.working_df.loc[mask,'frame']),set(range(3,8)))
        old=set(w.selected_uids)
        w.select_boxes_in_video_rect(dict(x=1000,y=1000,w=20,h=20))
        self.assertEqual(w.selected_uids,old)
        self.assertIn('No matching',w.statusBar().currentMessage())
        w.canvas.boxDrawRejected.emit()
        self.assertIn('Selection failed',w.statusBar().currentMessage())

    def test_over_time_selection_excludes_deleted_rows(self):
        from core.reviewer_core import EditCommand
        w=self.w
        w.session.add_command(EditCommand('delete',dict(track_id=1,ranges=[(5,5)])))
        w.all_frames_check.setChecked(False);w.id_edit.setText('1');w.range_edit.setText('1-10')
        w.choose_range_over_time_check.setChecked(True)
        w.choose_range_mode_combo.setCurrentIndex(w.choose_range_mode_combo.findData('center'))
        w.start_box_range_select()
        with patch.object(w,'show_frame'):w.select_boxes_in_video_rect(dict(x=50,y=20,w=40,h=10))
        self.assertEqual(w.current_selected_ranges(),[(3,4),(6,7)])
        self.assertEqual(len(w.selected_uids),4)

    def test_shift_accumulation_subtracts_matched_rows_without_dropping_the_id(self):
        w = self.w
        w.all_frames_check.setChecked(False)
        w.id_edit.setText('1')
        w.range_edit.setText('1-10')
        w.choose_range_over_time_check.setChecked(True)
        w.choose_range_add_check.setChecked(True)
        w.choose_range_mode_combo.setCurrentIndex(w.choose_range_mode_combo.findData('center'))
        w.start_box_range_select()
        with patch.object(w, 'show_frame'):
            w.handle_drawn_box(dict(x=50, y=20, w=60, h=10))
            self.assertEqual(w.current_selected_ranges(), [(2,8)])
            w.handle_drawn_box(dict(x=55, y=20, w=12, h=10, shift=True))
            self.assertEqual(w.current_selected_ranges(), [(2,4), (7,8)])
            self.assertEqual(w.selected_track_ids, {1})
            w.handle_drawn_box(dict(x=50, y=20, w=60, h=10, shift=True))
        self.assertEqual(w.selected_track_ids, set())
        self.assertEqual(w.range_edit.text(), '')
        self.assertTrue(w.choose_range_btn.isChecked())

    def test_over_time_highlight_uses_only_selected_points_and_id_colors(self):
        from unittest.mock import Mock
        w = self.w
        w.choose_range_over_time_check.setChecked(True)
        w.choose_range_mode_combo.setCurrentIndex(w.choose_range_mode_combo.findData('center'))
        w.id_edit.setText('1')
        w.start_box_range_select()
        with patch.object(w, 'show_frame'):
            w.select_boxes_in_video_rect(dict(x=50,y=20,w=40,h=10))
        painter = Mock()
        w.tracking_input.paint_range_selection(painter)
        self.assertEqual(painter.setPen.call_args_list[0].args[0].color().getRgb()[:3], (255,230,0))
        self.assertEqual(w.tracking_input.range_selection_points[1][:,0].tolist(), [3,4,5,6,7])
        w.exit_box_range_select()
        w.all_ids_check.setChecked(True)
        w.all_frames_check.setChecked(False)
        w.range_edit.setText('1-10')
        w.start_box_range_select()
        with patch.object(w, 'show_frame'):
            w.select_boxes_in_video_rect(dict(x=50,y=30,w=40,h=30))
        painter.reset_mock()
        w.tracking_input.paint_range_selection(painter)
        colors = {args[0].color().getRgb()[:3] for args, _ in painter.setPen.call_args_list if hasattr(args[0], 'color')}
        self.assertEqual(colors, {w.id_rgb(1), w.id_rgb(2)})

    def test_resolved_auto_popup_expands_to_full_labels(self):
        from ui.widgets import ResolvedComboBox
        combo=ResolvedComboBox(self.w);combo.addItems(['auto','cuda_auto'])
        combo.setResolution('cuda_auto','a_long_resolved_decoder_name_for_this_video')
        combo.resize(65,25);combo.show()
        combo.showPopup()
        width=combo.fontMetrics().horizontalAdvance(combo.displayText('cuda_auto'))+48
        self.assertGreaterEqual(combo.view().minimumWidth(),min(width,combo.screen().availableGeometry().width()-20))
        self.assertEqual(combo.currentText(),'auto')
        combo.hidePopup();combo.close()

    def prepare_position_preview(self):
        from test_identity_review import tracks
        w=self.w
        w.session.base_df=tracks([(10,20),(70,20)],permutations={5:[2,1],7:[2,1]})
        w.session.rebuild()
        with patch.object(w,'refresh_display'),patch.object(w,'show_frame'):
            w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(w.swap_tab_widget)
            w.swap_mode_combo.setCurrentText('Position')
            for which,frame in (('begin',1),('end',21)):
                w.swap_field_edits[which]['frame'].setText(str(frame));w.swap_field_edits[which]['ids'].setText('1,2')
            w.set_widget_value_quietly(w.all_frames_check,False);w.range_edit.setText('1-21')
        return w.identity_review

    def test_position_preview_cancel_apply_and_undo_preserve_geometry_and_raw_ids(self):
        review=self.prepare_position_preview();w=self.w
        before=w.session.working_df.copy(deep=True)
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))),patch.object(w,'refresh_display'):
            w.swap_preview_btn.click()
            self.assertTrue(w.swap_preview_btn.isChecked());self.assertTrue(w.swap_btn.isEnabled())
            self.assertEqual(review.plan['changed_frames'],[5,7])
            from PySide6.QtGui import QPainter
            image=QImage(400,200,QImage.Format_ARGB32);image.fill(Qt.transparent)
            painter=QPainter(image)
            try:review.paint(painter)
            finally:painter.end()
            pd.testing.assert_frame_equal(w.session.working_df,before)
            w.swap_preview_btn.click();self.assertIsNone(review.plan);self.assertFalse(w.swap_btn.isEnabled())
            w.swap_preview_btn.click()
            def apply(command):w.session.add_command(command);return True
            with patch.object(w,'confirm_and_apply',side_effect=apply):w.command_swap_rows()
        self.assertFalse(w.swap_preview_btn.isChecked());self.assertIsNone(review.plan)
        self.assertEqual(len(w.session.commands),1)
        after=w.session.working_df
        for column in ('x','y','w','h','raw_track_id','class'):
            self.assertEqual(before.set_index('_review_uid')[column].to_dict(),after.set_index('_review_uid')[column].to_dict())
        self.assertEqual(after[after.frame.eq(5)].sort_values('x').track_id.tolist(),[1,2])
        w.session.undo()
        self.assertEqual(w.session.working_df.set_index('_review_uid').track_id.to_dict(),before.set_index('_review_uid').track_id.to_dict())
        w.session.redo()
        self.assertEqual(w.session.working_df[w.session.working_df.frame.eq(7)].sort_values('x').track_id.tolist(),[1,2])

    def test_position_invalid_drafts_do_not_raise_dialogs_and_edits_cancel_preview(self):
        review=self.prepare_position_preview();w=self.w
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))),patch.object(w,'refresh_display'):
            w.swap_preview_btn.click();self.assertIsNotNone(review.plan)
            w.swap_field_edits['end']['ids'].setText('1')
            self.assertFalse(w.swap_preview_btn.isChecked());self.assertIsNone(review.plan)
            with patch('ui.operations.interpolate.QMessageBox.warning') as warning:w.swap_preview_btn.click()
            warning.assert_not_called();self.assertFalse(w.swap_preview_btn.isChecked())
            self.assertIn('same two or more IDs',w.statusBar().currentMessage())

    def test_exchange_can_preview_and_apply_one_frame_without_position_anchors(self):
        w=self.w;review=w.identity_review
        with patch.object(w,'refresh_display'):
            w.swap_mode_combo.setCurrentText('Exchange')
            for fields in w.swap_field_edits.values():
                fields['frame'].setText('5');fields['ids'].setText('1,2')
            review.mid_anchors=[dict(frame='10',ids='3,4')]
            with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))):w.swap_preview_btn.click()
            self.assertTrue(w.swap_preview_btn.isChecked())
            self.assertEqual(review.plan['changed_frames'],[5])
            self.assertEqual(len(review.plan['updates']),2)
            commands=[]
            with patch.object(w,'confirm_and_apply',side_effect=lambda command:commands.append(command)):
                w.command_swap_rows()
            self.assertEqual(commands[0].params,dict(id_a=1,id_b=2,ranges=[(5,5)]))

    def test_merge_candidate_fill_is_read_only_until_merge(self):
        w=self.w;review=w.identity_review
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=10+tid,y=20,w=10,h=10,**{'class':'bee'})
            for tid,frames in ((1,range(1,6)),(2,range(6,11))) for f in frames])
        w.session.rebuild();w.merge_target_edit.setText('1')
        before=w.session.working_df.copy(deep=True)
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))):
            review.show_merge()
            self.assertTrue(review.merge_search_btn.isEnabled())
            self.assertEqual(review.merge_direction.currentText(),'Forward')
            self.assertEqual(review.merge_distance.value(),.4)
            review.merge_direction.setCurrentText('Forward');review.merge_search_btn.click()
        dialog=review.merge_dialog
        table=dialog.findChild(__import__('PySide6.QtWidgets',fromlist=['QTableWidget']).QTableWidget)
        self.assertEqual(len(table.results),2)
        fill=next(b for b in dialog.findChildren(__import__('PySide6.QtWidgets',fromlist=['QPushButton']).QPushButton) if b.text()=='Fill candidates')
        fill.click()
        self.assertEqual(w.parse_id_text(w.merge_source_edit.text()),{2})
        self.assertEqual(w.session.commands,[])
        pd.testing.assert_frame_equal(w.session.working_df,before)
        dialog.close()

    def test_merge_candidate_selection_bands_and_delete_are_draft_only(self):
        from PySide6.QtCore import QItemSelectionModel
        w=self.w;review=w.identity_review
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=10+tid,y=20,w=10,h=10,**{'class':'bee'})
            for tid,frames in ((1,range(1,6)),(2,range(6,11)),(3,range(12,15))) for f in frames])
        w.session.rebuild();w.merge_target_edit.setText('1');w.current_frame=5
        w.slider.setRange(1,100)
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget);w.edit_tabs.setCurrentWidget(w.id_tab_widget)
        before=w.session.working_df.copy(deep=True)
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))),patch.object(w,'show_frame'):
            review.show_merge();review.merge_search_btn.click()
            table=review.merge_table
            self.assertEqual([table.horizontalHeaderItem(col).text() for col in range(table.columnCount())],
                             ['ID','Use','Range','Frames','Gap','Distance','IoU','From ID','Batch'])
            self.assertEqual(len(w.slider.merge_candidates),3)
            colors={band.label:band.color.getRgb()[:3] for band in w.slider.band_layout() if band.label}
            self.assertEqual(colors['002'],next(item[2] for item in w.slider.merge_candidates if item[3]=='002'))
            first=next(row for row in range(table.rowCount()) if table.candidate(row) and table.candidate(row)['id']==2)
            second=next(row for row in range(table.rowCount()) if table.candidate(row) and table.candidate(row)['id']==3)
            self.assertEqual(table.item(first,3).text(),'5')
            self.assertTrue(table.item(first,0).font().bold())
            self.assertEqual(table.item(first,0).foreground().color().getRgb()[:3],w.id_rgb(2))
            self.assertEqual(next(b for b in w.slider.band_layout() if b.label=='002').label_color.getRgb()[:3],w.id_rgb(2))
            table.setCurrentCell(first,1);table.selectRow(first)
            with patch.object(w,'sync_video_to_frame') as jump:
                table.cellClicked.emit(first,1)
                jump.assert_called_with(6,update_panels=True)
            self.assertEqual(w.selected_track_ids,{2});self.assertEqual(w.parse_id_text(w.id_edit.text()),{2})
            table.follow_frame(13)
            self.assertEqual({table.candidate(index.row())['id'] for index in table.selectionModel().selectedRows()},{2})
            second=next(row for row in range(table.rowCount()) if table.candidate(row) and table.candidate(row)['id']==3)
            table.selectionModel().select(table.model().index(second,1),QItemSelectionModel.Select|QItemSelectionModel.Rows)
            self.assertEqual(w.selected_track_ids,{2,3})
            table.follow_frame(13)
            self.assertEqual(len(table.selectionModel().selectedRows()),2)
            review.merge_select_all.setChecked(False);review.merge_select_all.setChecked(True)
            self.assertEqual(w.selected_track_ids,{1,2,3})
            self.assertFalse(table.selected_keys())
            review.merge_select_rows_btn.click()
            self.assertEqual(len(table.selected_keys()),3)
            self.assertTrue(w.trail_ids_for_mode('before') >= {2,3})
            review.merge_remove_btn.click()
            self.assertEqual(table.results,[]);self.assertFalse(w.slider.merge_candidates)
        pd.testing.assert_frame_equal(w.session.working_df,before);self.assertFalse(w.session.commands)
        review.merge_dialog.close()

    def test_source_mini_table_preserves_text_editing_and_multi_selects_ids(self):
        from PySide6.QtCore import QItemSelectionModel
        w=self.w;review=w.identity_review
        w.merge_source_edit.setText('1, 2');w.merge_source_edit.selectAll()
        before=w.session.working_df.copy(deep=True)
        with patch.object(w,'show_frame'),patch.object(w,'sync_video_to_frame') as jump:
            review.show_source_table();table=review.source_table
            self.assertTrue(review.source_popup.isVisible())
            self.assertEqual(w.merge_source_edit.selectedText(),'1, 2')
            table.setCurrentCell(1,0);table.selectRow(1);table.cellClicked.emit(1,0)
            self.assertEqual(w.selected_track_ids,{2});self.assertEqual(w.parse_id_text(w.id_edit.text()),{2})
            jump.assert_called_with(5,update_panels=True)
            table.selectionModel().select(table.model().index(0,0),QItemSelectionModel.Select|QItemSelectionModel.Rows)
            self.assertEqual(w.selected_track_ids,{1,2})
            review.eventFilter(table,QKeyEvent(QEvent.KeyPress,Qt.Key_Delete,Qt.NoModifier))
            self.assertEqual(w.merge_source_edit.text(),'');self.assertFalse(review.source_popup.isVisible())
        pd.testing.assert_frame_equal(w.session.working_df,before);self.assertFalse(w.session.commands)

    def test_mini_table_toggles_on_double_click_and_supports_common_id_and_ranges(self):
        w=self.w;review=w.identity_review
        event=QEvent(QEvent.MouseButtonDblClick)
        w.merge_source_edit.setText('1,2')
        review.eventFilter(w.merge_source_edit,event);self.assertTrue(review.source_popup.isVisible())
        review.eventFilter(w.merge_source_edit,event);self.assertFalse(review.source_popup.isVisible())
        w.id_edit.setText('1,2')
        with patch.object(w,'show_frame'),patch.object(w,'sync_video_to_frame') as jump:
            review.eventFilter(w.id_edit,event);self.assertTrue(review.source_popup.isVisible())
            self.assertEqual(review.source_table.rowCount(),2)
            table=review.source_table;table.selectRow(1);table.cellClicked.emit(1,0)
            self.assertEqual(w.selected_track_ids,{2});jump.assert_called_with(5,update_panels=True)
            self.assertEqual(table.rowCount(),2)
            review.eventFilter(w.id_edit,event);self.assertFalse(review.source_popup.isVisible())
            w.range_edit.setText('1-3,7-9');review.eventFilter(w.range_edit,event)
            self.assertEqual(table.horizontalHeaderItem(0).text(),'Range')
            table.selectRow(1);table.cellClicked.emit(1,0)
            self.assertEqual(w.range_edit.text(),'7-9');self.assertFalse(w.all_frames_check.isChecked())
            jump.assert_called_with(7,update_panels=True)
            self.assertEqual(table.rowCount(),2)
            review.eventFilter(w.range_edit,event);self.assertFalse(review.source_popup.isVisible())
        self.assertFalse(w.session.commands)

    def test_candidate_direction_follows_reverse_changes_and_disconnects_on_close(self):
        w=self.w;review=w.identity_review
        review.show_merge();w.reverse_play_check.toggled.emit(True)
        self.assertEqual(review.merge_direction.currentText(),'Backward')
        w.reverse_play_check.toggled.emit(False)
        self.assertEqual(review.merge_direction.currentText(),'Forward')
        review.merge_dialog.close();w.reverse_play_check.toggled.emit(True)

    def test_stash_band_uses_thirty_percent_black(self):
        w=self.w;w.slider.setRange(1,100);w._stash_preview_ranges=[(2,6)];w.update_tracking_timeline()
        bands=[band for band in w.slider.band_layout() if band.first==2 and band.last==6 and band.color.getRgb()[:3]==(0,0,0)]
        self.assertEqual(len(bands),1);self.assertEqual(bands[0].color.alpha(),round(255*.3))

    def test_candidate_direction_defaults_to_reverse_without_starting_a_search(self):
        w=self.w;w.merge_target_edit.setText('1')
        w.set_widget_value_quietly(w.reverse_play_check,True)
        with patch.object(w.identity_review,'calculate') as calculate:
            w.identity_review.show_merge()
            self.assertEqual(w.identity_review.merge_direction.currentText(),'Backward')
            calculate.assert_not_called()
        w.identity_review.merge_dialog.close()

    def test_candidates_search_from_selected_box_even_when_target_is_old_or_empty(self):
        w=self.w;review=w.identity_review
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=x,y=20,w=10,h=10,**{'class':'bee'})
            for tid,frames,x in ((1,range(1,4),0),(2,range(50,54),200),(3,range(54,58),205)) for f in frames])
        w.session.rebuild();w.current_frame=52;w.active_track_id=2;w.selected_track_ids={2}
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))):
            for target in ('1',''):
                w.merge_target_edit.setText(target);review.show_merge();review.merge_search_btn.click()
                self.assertEqual({r['id'] for r in review.merge_table.results},{2,3})
                review.merge_dialog.close()

    def test_class_multi_selection_applies_one_command_and_skips_unused_preview(self):
        from core.reviewer_core import EditCommand
        w=self.w;w.selected_track_ids={1,2};w.id_edit.setText('1,2');w.range_edit.setText('1-10')
        w.change_confirm_check.setCheckState(Qt.Unchecked)
        w.class_combo.setCurrentText('hornet')
        with patch.object(w,'after_model_changed'),patch.object(w.session,'preview_command',side_effect=AssertionError('unused preview')):
            w.command_class()
            self.assertEqual(len(w.session.commands),1)
            self.assertEqual(set(w.session.working_df['class']),{'hornet'})
            self.assertTrue(w.confirm_and_apply(EditCommand('set_id',dict(track_id=2,new_id=8,ranges=[(1,10)])),confirm=False))

    def test_candidates_branch_choice_continues_and_appends_without_editing(self):
        w=self.w;review=w.identity_review
        w.session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=tid,y=20,w=10,h=10,**{'class':'bee'})
            for tid,start,end in ((1,1,3),(2,4,6),(3,7,10),(4,7,10),(5,11,14)) for f in range(start,end+1)])
        w.session.rebuild();w.current_frame=3
        before=w.session.working_df.copy(deep=True)
        with patch.object(review,'calculate',side_effect=lambda work,done:done(work(lambda:False))),patch.object(w,'show_frame'):
            review.show_merge();review.merge_search_btn.click();table=review.merge_table
            self.assertEqual(table.checked_ids(),{1,2})
            self.assertEqual({item['id'] for item in table.results if item['branch']},{3,4})
            self.assertIn('Stopped',review.merge_status.text())
            review.merge_continue_btn.click()
            self.assertIn('remove',review.merge_status.text())
            row=next(row for row in range(table.rowCount()) if table.candidate(row) and table.candidate(row)['id']==4)
            self.assertEqual(table.item(row,2).foreground().color().getRgb()[:3],(190,30,30))
            self.assertEqual(table.item(row,0).foreground().color().getRgb()[:3],w.id_rgb(4))
            table.selectRow(row);self.assertTrue(review.merge_remove_btn.isEnabled())
            review.merge_use_btn.click();self.assertEqual(table.checked_ids(),{1,2,4})
            review.merge_unuse_btn.click();self.assertEqual(table.checked_ids(),{1,2})
            review.merge_remove_btn.click();review.merge_continue_btn.click()
            self.assertEqual({item['id'] for item in table.results},{1,2,3,5})
            self.assertEqual(table.checked_ids(),{1,2,3,5})
            self.assertEqual({item['batch'] for item in table.results},{1,2})
            review.merge_continue_btn.click();self.assertIn('No new candidates',review.merge_status.text())
            self.assertEqual(len(table.results),4)
            review.merge_select_all.setChecked(True)
            self.assertEqual(w.selected_track_ids,{1,2,3,5})
            self.assertFalse(table.selected_keys())
            w.selected_track_ids={1};review.merge_update_controls()
            self.assertFalse(review.merge_select_all.isChecked())
        pd.testing.assert_frame_equal(w.session.working_df,before);self.assertFalse(w.session.commands)
        review.merge_dialog.close()

    def test_candidate_search_displays_busy_empty_status_and_keeps_playback_focus(self):
        w=self.w;review=w.identity_review;pending=[]
        with patch.object(review,'calculate',side_effect=lambda work,done:pending.append(done)):
            review.show_merge();review.merge_search_btn.click()
        self.assertIn('Searching',review.merge_status.text())
        self.assertFalse(review.merge_search_btn.isEnabled())
        self.assertTrue(review.merge_dialog.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertNotEqual(review.merge_distance.focusPolicy(),Qt.NoFocus)
        pending[0]([])
        self.assertIn('No candidates found.',review.merge_status.text())
        self.assertTrue(review.merge_search_btn.isEnabled())
        self.assertFalse(review.merge_continue_btn.isEnabled())
        self.assertEqual(w.merge_auto_btn.text(),'Find')
        self.assertLess(w.merge_auto_btn.width(),w.merge_auto_btn.sizeHint().width())
        review.merge_dialog.close()

    def test_candidate_thresholds_use_resizable_text_fields_and_two_row_layout(self):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QAbstractSpinBox, QLabel, QLineEdit
        w=self.w;review=w.identity_review;review.show_merge()
        try:
            for field,text,expected in ((review.merge_gap,'17',17),(review.merge_overlap,'3',3),
                                        (review.merge_distance,'0.725',.725)):
                self.assertIsInstance(field,QLineEdit);self.assertNotIsInstance(field,QAbstractSpinBox)
                field.setFocus();field.selectAll();QTest.keyClicks(field,text)
                self.assertEqual(field.value(),expected)
                self.assertEqual(field.geometry().center().y(),review.merge_mode.geometry().center().y())
            review.merge_mode.setCurrentText('Duplicates');self.app.processEvents()
            self.assertGreater(review.merge_status.geometry().top(),review.merge_mode.geometry().bottom())
            self.assertEqual(review.merge_search_btn.geometry().center().y(),review.merge_status.geometry().center().y())
            self.assertAlmostEqual(review.merge_same_class.geometry().center().y(),review.merge_status.geometry().center().y(),delta=1)
            self.assertEqual(review.merge_same_class.geometry().right(),review.merge_table.geometry().right())
            self.assertTrue(review.merge_direction.isEnabled())
            for control in (review.merge_area_w,review.merge_area_h):
                control.setFocus();control.selectAll();QTest.keyClicks(control,'1.375')
                self.assertEqual(control.value(),1.375)
            for control,text in ((review.merge_dx,'-24'),(review.merge_dy,'13')):
                control.setFocus();control.selectAll();QTest.keyClicks(control,text)
                self.assertEqual(control.value(),int(text));self.assertIsInstance(control.value(),int)
                control.setText('1.5');self.assertFalse(control.hasAcceptableInput());control.setValue(0)
            for label in review.merge_dialog.findChildren(QLabel):
                if label.text() in ('Mode:','Direction:','Max gap frames:','Overlap frames:',
                                    'Distance (× diagonals):','Area W/H (× diagonal):','x/y offset:'):
                    self.assertTrue(label.alignment() & Qt.AlignRight,label.text())
            fields=(review.merge_area_w,review.merge_area_h,review.merge_iou,review.merge_dx,review.merge_dy)
            widths=[field.width() for field in fields]
            review.merge_dialog.resize(review.merge_dialog.width()+350,review.merge_dialog.height());self.app.processEvents()
            self.assertTrue(all(field.width()>width for field,width in zip(fields,widths)))
            text='Found candidates · '+('long duplicate search status '*12)
            review.merge_status.setText(text)
            self.assertEqual(review.merge_status.toolTip(),text)
            self.assertFalse(review.merge_status.wordWrap())
        finally:review.merge_dialog.close()

    def test_qt_raster_refresh_retains_decoded_video_and_frame_ownership_after_reverse_pause(self):
        import numpy as np
        w=self.w;w.set_widget_value_quietly(w.overlay_preview_backend_combo,'Qt raster')
        w.set_widget_value_quietly(w.render_mode_combo,'mpv_gl');w.mpv_available=True
        w.canvas.set_native_video_mode(True)
        w.set_widget_value_quietly(w.reverse_play_check,True)
        with patch.object(w.canvas,'set_image',side_effect=AssertionError('Do not discard the native decoded surface')):
            w.show_frame(5,frame_override=np.zeros((100,200,3),np.uint8))
            w.show_frame(5,update_panels=True)
        self.assertTrue(w.canvas.gl_video_enabled);self.assertTrue(w.canvas.gl_video_renderer.has_frame)
        self.assertTrue(w.canvas.exact_paused_video_active)
        self.assertEqual(w.current_frame,w.canvas.overlay_frame_id)

    def test_current_frame_table_reuses_cells_for_selection_and_invalidates_on_edits(self):
        w=self.w
        with patch.object(w,'populate_table',wraps=w.populate_table) as populate:
            w.update_frame_table();item=w.frame_table.item(0,0)
            w.selected_track_ids={2};w.selected_uids=set();w.update_frame_table()
            self.assertEqual(populate.call_count,1)
            self.assertIs(w.frame_table.item(0,0),item)
            self.assertEqual({w.frame_table.item(index.row(),0).data(Qt.UserRole+1)
                              for index in w.frame_table.selectionModel().selectedRows()},{2})
            w.current_frame=6;w.update_frame_table();self.assertEqual(populate.call_count,2)
            w._filter_revision+=1;w.update_frame_table();self.assertEqual(populate.call_count,3)
            w.session.working_df.loc[w.session.working_df['frame'].eq(6),'x']=123.
            w._continuous_steps.append({});w.update_frame_table();self.assertEqual(populate.call_count,4)
            x_column=next(col for col in range(w.frame_table.columnCount()) if w.frame_table.horizontalHeaderItem(col).text()=='x')
            self.assertEqual(float(w.frame_table.item(0,x_column).text()),123.)
            w._continuous_steps.pop();w.session.working_df.loc[w.session.working_df['frame'].eq(6),'x']=60.
            w.update_frame_table();self.assertEqual(populate.call_count,5)
            self.assertEqual(float(w.frame_table.item(0,x_column).text()),60.)

    def test_merge_candidates_follow_frame_and_gap_without_changing_checkboxes(self):
        from ui.identity_review import MergeCandidateTable
        table=MergeCandidateTable();self.addCleanup(table.close)
        table.resize(700,240);table.show();self.app.processEvents()
        records=[dict(id=i,start=i*10,end=i*10+3,gap=0,distance=.1,from_id=1,score=.1) for i in range(1,31)]
        table.set_candidates(records);table.item(5,1).setCheckState(Qt.Unchecked)
        table.selectRow(12)
        checked=table.checked_ids()
        table.follow_frame(122)
        self.assertEqual(table.candidate(table.frame_row)['id'],12)
        self.assertEqual(len(table.selectionModel().selectedRows()),1)
        color = table.palette().highlight().color()
        self.assertIn(f'rgb({color.red()}, {color.green()}, {color.blue()})',table.styleSheet())
        table.follow_frame(115)
        self.assertEqual(table.gap_row,12)
        self.assertEqual(table.rowHeight(table.gap_row),4)
        self.assertEqual(table.item(table.gap_row,0).background().color().getRgb()[:3],(255,230,0))
        self.assertEqual(table.candidate(table.selectionModel().selectedRows()[0].row())['id'],12)
        center=table.visualItemRect(table.item(table.gap_row,0)).center().y()
        self.assertLess(abs(center-table.viewport().height()/2),3)
        self.assertEqual(table.checked_ids(),checked)
        table.follow_frame(122)
        self.assertIsNone(table.gap_row);self.assertEqual(table.rowCount(),32)
        self.assertEqual(table.candidate(table.frame_row)['id'],12)
        self.assertEqual(table.checked_ids(),checked)
        for frame in (0,10,303,1000):
            table.follow_frame(frame);self.app.processEvents()
            item=table.item(table.gap_row,0) if table.gap_row is not None else next(table.item(row,1) for row in range(table.rowCount())
                if table.candidate(row) is not None and table.candidate(row)['start']<=frame<=table.candidate(row)['end'])
            self.assertLess(abs(table.visualItemRect(item).center().y()-table.viewport().height()/2),3)
            self.assertEqual(table.checked_ids(),checked)
        table.set_candidates(records)
        self.assertTrue(all(table.columnSpan(row,0)==1 for row in range(1,table.rowCount()-1)))

    def test_identity_preview_discards_a_result_from_an_old_document_revision(self):
        from concurrent.futures import Future
        from unittest.mock import Mock
        w=self.w;review=w.identity_review
        review.future=Future();review.future.set_result({})
        review.document=w.session,w.session.navigation_revision
        review.done=Mock();w.session.rebuild()
        review.poll();review.done.assert_not_called();self.assertIsNone(review.plan)


if __name__ == '__main__':
    unittest.main()
