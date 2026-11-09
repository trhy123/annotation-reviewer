import json
import sqlite3
import unittest
from unittest.mock import patch
import test_mixed_preview as fixtures
from detection.raw_detection_cache import RawCacheReader, read_metadata, preview_frame


class EditStoreTests(unittest.TestCase):
    setUp = fixtures.MixedSourceTests.setUp
    result = fixtures.MixedSourceTests.result

    def test_deleted_ordinal_is_not_reused_after_restart(self):
        from detection.preview_edits import PreviewEdits
        row = preview_frame(self.raw,5)[0]
        self.source.edits.replace(None,{5:[]},'delete')
        self.source.edits = PreviewEdits(self.source)
        self.source.edits.replace(None,{5:[dict(row,raw_det_index=-1)]},'add')
        self.assertGreater(preview_frame(self.raw,5)[0]['raw_det_index'],row['raw_det_index'])

    def test_identical_edit_is_noop_and_undo_clears_dirty(self):
        self.source.install(self.result(1,4,8))
        rows = preview_frame(self.raw,5)
        _, changed = self.source.edits.replace(None,{5:rows},'no change')
        self.assertFalse(changed)
        self.source.edits.replace(None,{5:[dict(rows[0],x=99)]},'move')
        self.source.edits.undo()
        self.assertFalse(self.source.edits.dirty_frames)

    def test_raw_edit_undo_revision_and_minimal_dirty(self):
        self.source.install(self.result(1,4,8))
        before = preview_frame(self.raw,5)
        rows = [dict(before[0],x=88)]
        self.source.edits.replace(None,{5:rows},'move')
        self.assertEqual(self.source.edits.dirty_frames,{5})
        self.assertEqual(preview_frame(self.raw,5)[0]['x'],88)
        self.assertEqual(read_metadata(self.raw)['edit_revision'],1)
        self.source.edits.undo()
        self.assertEqual(preview_frame(self.raw,5)[0]['x'],5)
        self.source.edits.undo(redo=True)
        self.assertEqual(preview_frame(self.raw,5)[0]['x'],88)
        self.assertEqual(self.source.rows(5)[0]['x'],105)  # loaded result is not hidden
        self.assertEqual(self.source.rows(9)[0]['x'],9)
        reader = RawCacheReader(self.raw)
        try:
            self.assertEqual(len(list(reader.frames())),20)
        finally:
            reader.close()

    def test_result_copy_never_changes_raw_or_trial_and_undo(self):
        reader = self.result(1,4,8)
        self.source.install(reader)
        self.lab.focus_key = ('post',str(reader.path),7)
        original = reader.rows(5)
        token, _ = self.source.edits.replace(str(reader.path),{5:[dict(original[0],x=555)]},'move')
        self.assertNotEqual(token,str(reader.path))
        self.assertEqual(reader.rows(5)[0]['x'],105)
        self.assertEqual(preview_frame(self.raw,5)[0]['x'],5)
        self.assertEqual(self.source.rows(5)[0]['x'],555)
        self.assertEqual(self.source.rows(5)[0]['x1'],553)
        self.assertFalse(self.source.edits.dirty_frames)
        self.source.edits.undo()
        self.assertEqual(self.source.rows(5)[0]['x'],105)

    def test_invalid_class_rolls_back_all_rows(self):
        before = preview_frame(self.raw,5)
        with self.assertRaises(ValueError):
            self.source.edits.replace(None,{5:[dict(before[0],**{'class':'unknown'})]},'bad')
        self.assertEqual(preview_frame(self.raw,5),before)
        self.assertNotIn('edit_revision',read_metadata(self.raw))

    def test_deleted_detection_indices_remain_stable_for_replay(self):
        row = preview_frame(self.raw,5)[0]
        self.source.edits.replace(None,{5:[dict(row,raw_det_index=3),dict(row,raw_det_index=8,track_id=9)]},'add')
        self.source.edits.replace(None,{5:[preview_frame(self.raw,5)[1]]},'delete')
        reader = RawCacheReader(self.raw)
        try:
            payload = dict(reader.frames())[5]
            self.assertEqual(list(payload['det_index']),[8])
            self.assertEqual(list(payload['id']),[9])
        finally:
            reader.close()

    def test_changes_ignores_id_renumbering(self):
        reader = self.result(1,4,8,empty=(6,))
        self.source.install(reader)
        with sqlite3.connect(reader.path) as db:
            row = dict(frame=5,track_id=800,raw_track_id=7,raw_det_index=0,x=5,y=10,w=4,h=6,detected=1,**{'class':'bee'})
            db.execute('UPDATE preview_rows SET track_id=?,data=? WHERE frame=5',(800,json.dumps(row)))
        db.close()
        self.lab.view = 'Changes'
        row = self.source.rows(5)[0]
        self.assertTrue(row['_preview_dim'])
        self.assertEqual(row['track_id'],800)
        discarded = self.source.rows(6)[0]
        self.assertTrue(discarded['_preview_discarded'])
        self.assertEqual(discarded['Source'],'Raw')
        self.assertEqual(self.source.rows(9)[0]['Source'],'Raw')


class EditWindowTests(unittest.TestCase):
    setUp = fixtures.MixedWindowTests.setUp
    close_window = fixtures.MixedWindowTests.close_window

    def test_close_settings_preserves_edited_result_and_source_selection(self):
        from ui.detection_dialogs import DetectionSettingsDialog
        from ui.preview_editing import PreviewEditing
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(5)[0])
        dialog = DetectionSettingsDialog(w.detection_ui)
        w.range_edit.setText('5')
        with patch.object(w,'change_box_values',return_value={'x':444}):
            PreviewEditing(lab).command('update_box',keys=['x'],confirm=False)
        selected = lab.focus_key
        dialog.reject()
        self.assertEqual(lab.focus_key,selected)
        self.assertEqual(lab.source.rows(5)[0]['x'],444)
        self.assertEqual(lab.source.rows(5)[0]['_preview_key'],selected)

    def test_multiple_same_number_sources_have_distinct_pick_trails(self):
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(1)[0])
        lab.focus(lab.source.rows(5)[0],accumulate=True)
        self.assertEqual(len(lab.selected_keys),2)
        points = w.tracking_input.pickable_trail_points(visible_only=False)
        self.assertEqual(len(w.tracking_input.preview_pick_keys),2)
        self.assertEqual(len(set(points[:,0])),2)

    def test_merge_preview_keeps_existing_overlap_and_interpolation_choices(self):
        from PySide6.QtWidgets import QMessageBox
        from ui.preview_editing import PreviewEditing
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(5)[0]);w.range_edit.setText('5');w.id_edit.setText('90')
        with patch.object(w,'box_values',return_value=dict(x=350,y=20,w=8,h=10)):
            PreviewEditing(lab).command('add',confirm=False)
        w.merge_target_edit.setText('90');w.merge_source_edit.setText('7')
        w.id_interpolate_between_check.setChecked(True)
        with patch.object(w,'ask_confirm_edit',return_value='apply'), patch.object(w, 'confirm_merge_overlap', return_value=QMessageBox.StandardButton.Yes), patch.object(
                QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes), patch.object(QMessageBox,'warning') as warning:
            w.command_merge(force_all=True)
        self.assertFalse(warning.called,warning.call_args)
        self.assertEqual([r['track_id'] for r in lab.source.rows(5)],[90])
        self.assertEqual(lab.source.rows(5)[0]['x'],350)

    def test_swap_uses_result_not_review(self):
        from PySide6.QtWidgets import QMessageBox
        from ui.preview_editing import PreviewEditing
        import pandas as pd
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(5)[0])
        w.range_edit.setText('5');w.id_edit.setText('90')
        with patch.object(w,'box_values',return_value=dict(x=350,y=20,w=8,h=10)):
            PreviewEditing(lab).command('add',confirm=False)
        for fields in w.swap_field_edits.values():
            fields['frame'].setText('5');fields['a'].setText('7');fields['b'].setText('90')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes), patch.object(QMessageBox,'warning') as warning:
            w.command_swap_rows()
        self.assertFalse(warning.called,warning.call_args)
        self.assertEqual({r['track_id']:r['x'] for r in lab.source.rows(5)},{7:350,90:105})
        pd.testing.assert_frame_equal(w.session.working_df,self.reviewed)

    def test_identity_proposals_do_not_read_review_rows_while_preview_source_is_active(self):
        import pandas as pd
        w,lab=self.window,self.lab
        lab.focus(lab.source.rows(5)[0])
        before=lab.source.rows(5)
        w.swap_mode_combo.setCurrentText('Position')
        with patch.object(w.identity_review,'calculate') as calculate:
            w.swap_preview_btn.click()
            self.assertFalse(w.swap_preview_btn.isChecked())
            self.assertIn('Load result',w.statusBar().currentMessage())
            w.merge_auto_btn.click()
            calculate.assert_not_called()
        self.assertEqual(lab.source.rows(5),before)
        pd.testing.assert_frame_equal(w.session.working_df,self.reviewed)

    def test_interpolation_uses_isolated_result_session(self):
        import pandas as pd
        from PySide6.QtWidgets import QMessageBox
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(5)[0])
        w.set_anchor_from_row('a',pd.Series(lab.source.rows(5)[0]))
        w.set_anchor_from_row('b',pd.Series(lab.source.rows(7)[0]))
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes), patch.object(QMessageBox,'warning') as warning:
            w.command_interpolate()
        self.assertFalse(warning.called,warning.call_args)
        self.assertEqual(len(lab.source.rows(6)),1)
        self.assertEqual(lab.source.rows(6)[0]['detected'],0)
        pd.testing.assert_frame_equal(w.session.working_df,self.reviewed)

    def test_rectangle_selection_does_not_stage_an_edit(self):
        w,lab = self.window,self.lab
        w.pending_draw_context = 'select_range'
        w._box_select_scope = {}
        w.handle_drawn_box(dict(x=105,y=10,w=20,h=30))
        self.assertEqual(lab.focused_id(),7)
        self.assertFalse(lab.source.edits.undo_stack)
        self.assertTrue(lab.selected_keys)
        w.choose_range_add_check.setChecked(True)
        w.pending_draw_context = 'select_range'
        w.handle_drawn_box(dict(x=105, y=10, w=20, h=30, shift=True))
        self.assertFalse(lab.selected_keys)
        self.assertFalse(lab.source.edits.undo_stack)

    def test_add_estimate_apply_raw_idempotent_and_blue(self):
        from ui.preview_editing import PreviewEditing
        from rendering.overlay_data_store import records_to_arrays,colors_for_annotations,OverlayStyle
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(5)[0])
        w.range_edit.setText('5')
        w.id_edit.setText('90')
        edit = PreviewEditing(lab)
        with patch.object(w,'box_values',return_value=dict(x=350,y=20,w=8,h=10)):
            self.assertTrue(edit.command('add',confirm=False))
        added = next(r for r in lab.source.rows(5) if r['track_id']==90)
        self.assertEqual(added['detected'],0)
        arrays = records_to_arrays([added])
        self.assertEqual(tuple(colors_for_annotations(arrays['class_codes'],arrays['flags'],OverlayStyle())[0]),(70,130,255,255))
        edit.apply_to_raw(confirm=False)
        self.assertEqual(len(preview_frame(self.fixture.raw,5)),2)
        edit.apply_to_raw(confirm=False)
        raw = preview_frame(self.fixture.raw,5)
        self.assertEqual(len(raw),2)
        self.assertEqual(raw[-1]['detected'],0)
        w.range_edit.setText('5');w.id_edit.setText('90')
        self.assertTrue(edit.command('delete',confirm=False))
        edit.apply_to_raw(confirm=False)
        self.assertEqual(len(preview_frame(self.fixture.raw,5)),1)

    def test_provisional_partition_cancel_and_late_result(self):
        lab = self.lab
        pending = self.fixture.result(3,4,6,empty=(6,))
        original = list(lab.source.parts)
        lab.active_id = 9
        lab.request_video = str(lab.main.session.video_path)
        payload = dict(pending.result,event='progress',request_id=9,preview_path=str(pending.path),
                       frame=6,total=20,compute_start=1,provisional=True)
        lab.handle_event(payload)
        self.assertEqual(lab.source.rows(5)[0]['x'],305)
        self.assertEqual(lab.source.rows(6),[])
        self.assertEqual(lab.source.rows(9)[0]['Source'],'Raw')
        self.assertEqual(lab.source.rows(12)[0]['x'],212)
        lab.cancel()
        self.assertEqual(lab.source.parts,original)
        lab.handle_event(dict(payload,event='result',result_path=str(pending.path)))
        self.assertEqual(lab.source.parts,original)

    def test_manual_reprocess_uses_range_config_and_clears_only_success(self):
        lab = self.lab
        lab.source.edits.dirty_frames = {5,13}
        with patch.object(lab,'update') as update:
            lab.reprocess_ranges()
        args = update.call_args.kwargs['reprocess']
        self.assertEqual(args[:2],(4,8))
        self.assertEqual(lab._reprocess_queue[0][:2],(12,15))
        lab._reprocess_current = args
        lab.active_id = 7
        lab.request_video = str(lab.main.session.video_path)
        reader = self.fixture.result(9,4,8)
        with patch('ui.postprocess_lab.QTimer.singleShot'):
            lab.handle_event(dict(reader.result,event='result',request_id=7))
        self.assertEqual(lab.source.edits.dirty_frames,{13})
        self.assertEqual(lab.source.rows(12)[0]['x'],212)

    def test_edit_bar_result_edit_raw_apply_and_save(self):
        import pandas as pd
        from ui.preview_editing import PreviewEditing
        from core.annotation_store import load_annotations
        w,lab = self.window,self.lab
        lab.focus(lab.source.rows(5)[0])
        self.assertEqual(w.id_edit.text(),'7')
        self.assertEqual(float(w.x_edit.text()),105)
        w.range_edit.setText('5')
        edit = PreviewEditing(lab)
        with patch.object(w,'change_box_values',return_value={'x':444}):
            self.assertTrue(edit.command('update_box',keys=['x'],confirm=False))
        self.assertEqual(lab.source.rows(5)[0]['x'],444)
        self.assertEqual(preview_frame(self.fixture.raw,5)[0]['x'],5)
        edit.apply_to_raw(confirm=False)
        self.assertEqual(preview_frame(self.fixture.raw,5)[0]['x'],444)
        self.assertEqual(lab.source.edits.dirty_frames,{5})
        bands = lab.timeline_bands()
        self.assertTrue(any(c==(40,190,80) and offset==10 for _,_,c,offset in bands))
        self.assertIn((5,5,(155,75,55),15),bands)
        with patch('ui.preview_editing.QMessageBox.warning') as warning:
            path = edit.save(self.fixture.root/'saved.sqlite')
            self.assertIsNotNone(path,warning.call_args)
        loaded = load_annotations(path)
        self.assertTrue(len(loaded[0]) > 0)
        pd.testing.assert_frame_equal(w.session.working_df,self.reviewed)

    def test_raw_delete_and_undo_using_existing_buttons(self):
        from PySide6.QtWidgets import QMessageBox
        w,lab = self.window,self.lab
        lab.select_view('Raw')
        lab.focus(lab.source.rows(5)[0])
        w.range_edit.setText('5')
        with patch('ui.preview_editing.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            w.command_delete()
        self.assertEqual(preview_frame(self.fixture.raw,5),[])
        w.undo()
        self.assertEqual(len(preview_frame(self.fixture.raw,5)),1)


if __name__ == '__main__':
    unittest.main()
