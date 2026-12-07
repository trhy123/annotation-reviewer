"""Save As cloning, selection summaries, coordinate ranges and Hive drafts."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication

from core.annotation_import import tag_loaded_sources
from core.annotation_store import (ResultStore, SaveRevisionConflict, _row_digest, load_annotations,
                                   packed, reader, read_commands, scalar)
from core.reviewer_core import EditCommand, V5AnnotationSession
from inference.raw_inference_cache import RawCacheWriter, read_metadata
import test_annotation_store as store_fixtures
import test_edit_interaction_followup as ui_fixtures


class SaveAsCloneTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root/'source.sqlite'
        self.target = self.root/'copy.sqlite'
        self.raw = self.root/'raw.sqlite'
        writer = RawCacheWriter(self.raw, {'total_frames': 3})
        for frame in (1,2,3):
            writer.add_frame(frame, {'xywh': [[frame,20,5,6]], 'id': [1], 'cls': [0], 'conf': [.9]})
        writer.finish()
        writer.close()
        with ResultStore(self.source) as store:
            store.save(store_fixtures.rows().assign(source_annotation_path=str(self.source)),
                       raw_cache=self.raw, raw_metadata=read_metadata(self.raw),
                       metadata_values={'custom_metadata': {'unchanged': [1,2,3]}},
                       history=[{'op': 'initial', 'details': 'initial data'}],
                       commands=[{'op': 'initial', 'params': {'note': 'preserve'}}])
        self.session = V5AnnotationSession()
        self.session.load_annotation(self.source)
        tag_loaded_sources(self.session,self.source)

    def edit(self, x=70):
        self.session.add_command(EditCommand('update_box',
            dict(track_id=1,uid='orig:1',box=dict(x=x))))

    def test_new_copy_freezes_only_dirty_rows_and_preserves_raw_metadata_and_history(self):
        s = self.session
        self.edit()
        s.add_command(EditCommand('delete',dict(track_id=1,uid='orig:2',ranges=[(2,2)])))
        s.add_command(EditCommand('add',dict(track_id=2,ranges=[(4,4)],**{'class':'bee'},box=dict(x=40,y=20,w=5,h=6))))
        snapshot, _ = s.prepare_save(self.target)
        self.assertEqual(snapshot.save_mode,'delta')
        self.assertEqual(len(snapshot.working_df),2)
        self.assertEqual(snapshot.deleted_save_uids,('orig:2',))
        with patch.object(ResultStore,'save',side_effect=AssertionError('full snapshot comparison')):
            snapshot.save_edited_as(self.target,copy_working=False)
        self.raw.unlink()
        data, meta = load_annotations(self.target)
        self.assertEqual(sorted(data.frame.tolist()),[1,3,4])
        self.assertEqual(data.loc[data._review_uid.eq('orig:1'),'x'].iloc[0],70)
        self.assertEqual(meta['custom_metadata'],{'unchanged':[1,2,3]})
        self.assertEqual(len(read_commands(self.target)),4)
        with reader(self.target) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM raw_detections').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0],3)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        original,_ = load_annotations(self.source)
        self.assertEqual(original.frame.tolist(),[1,2,3])
        self.assertEqual(original.x.iloc[0],11)
        self.assertFalse(Path(str(self.target)+'-wal').exists())
        self.assertFalse(Path(str(self.target)+'-shm').exists())

    def test_unchanged_copy_keeps_existing_commands_and_does_not_add_row_audit(self):
        snapshot,_ = self.session.prepare_save(self.target)
        self.assertEqual(len(snapshot.working_df),0)
        snapshot.save_edited_as(self.target,copy_working=False)
        self.assertEqual(read_commands(self.target),read_commands(self.source))
        with reader(self.target) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0],0)
        original,_ = load_annotations(self.source)
        copied,_ = load_annotations(self.target)
        pd.testing.assert_frame_equal(copied[original.columns],original)

    def test_source_revision_conflict_leaves_no_published_or_staged_copy(self):
        self.edit()
        snapshot,_ = self.session.prepare_save(self.target)
        with ResultStore(self.source) as store:
            store.save_delta(pd.DataFrame([{'_review_uid':'orig:1','x':90}]))
        with self.assertRaises(SaveRevisionConflict):
            snapshot.save_edited_as(self.target,copy_working=False)
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.root.glob('.ar-save-*')),[])
        self.assertEqual(load_annotations(self.source)[0].x.iloc[0],90)

    def test_new_destination_created_after_preparation_is_not_overwritten(self):
        snapshot,_ = self.session.prepare_save(self.target)
        with ResultStore(self.target) as store:
            store.save(store_fixtures.rows().assign(x=900))
        with self.assertRaisesRegex(ValueError,'target already exists'):
            snapshot.save_edited_as(self.target,copy_working=False)
        self.assertTrue(load_annotations(self.target)[0].x.eq(900).all())

    def test_force_full_rebuild_and_provenance_upgrade_do_not_use_sparse_clone(self):
        s = self.session
        snapshot,_ = s.prepare_save(self.target,force_full=True)
        self.assertEqual(snapshot.save_mode,'full')
        s._source_provenance_needs_upgrade = True
        self.assertEqual(s.prepare_save(self.target)[0].save_mode,'full')
        s._source_provenance_needs_upgrade = False
        s.rebuild()
        self.assertEqual(s.prepare_save(self.target)[0].save_mode,'full')

    def test_clone_is_frozen_and_later_live_changes_remain_dirty(self):
        s = self.session
        self.edit(70)
        snapshot,token = s.prepare_save(self.target)
        self.edit(80)
        snapshot.save_edited_as(self.target,copy_working=False)
        s.mark_saved(token,snapshot.saved_store_revision,self.target)
        self.assertEqual(load_annotations(self.target)[0].x.iloc[0],70)
        self.assertEqual(s.working_df.x.iloc[0],80)
        self.assertTrue(s.dirty)
        self.assertEqual(s.prepare_save(self.target)[0].working_df.x.iloc[0],80)

    def test_row_hash_codec_preserves_existing_hashes_for_normalized_scalars(self):
        values = [0,1,-1,2.0,2.125,-0.,np.int64(5),np.float32(1.25),True,None,pd.NA,
                  np.nan,np.inf,'中文','001','null',{'x':[1,2]},pd.Timestamp('2026-01-01')]
        for encoded in (False,True):
            for value in values:
                row = {'z':scalar(value,json_encoded=encoded),'a':'unchanged'}
                expected = hashlib.sha256(packed(dict(sorted(row.items()))).encode()).hexdigest()
                self.assertEqual(_row_digest(row),expected)


class SummaryAndHivePreviewTests(unittest.TestCase):
    setUpClass = ui_fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = ui_fixtures.EditInteractionFollowupTests.setUp

    def place_origin(self):
        w = self.w
        w.axis_check.setChecked(False)
        w.edit_tabs.setCurrentWidget(w.markers_tab_widget)
        w.marker_table.setCurrentCell(0, w._marker_columns.index('origin'))
        w.set_selected_marker()
        return w

    def test_selected_boxes_counts_working_rows_across_frames_and_tracks(self):
        w = self.w
        w.update_selected_info()
        self.assertIn('Selected boxes: 10',w.id_info.toPlainText())
        w.current_frame = 50
        w.update_selected_info()
        self.assertIn('Selected boxes: 10',w.id_info.toPlainText())
        w.selected_track_ids = {1,2}
        w.update_selected_info()
        self.assertIn('Selected boxes: 20',w.id_info.toPlainText())
        w.session.add_command(EditCommand('delete',dict(track_id=1,ranges=[(5,5)])))
        w.update_selected_info()
        self.assertIn('Selected boxes: 19',w.id_info.toPlainText())

    def test_ids_coordinate_ranges_ignore_nonfinite_values_and_follow_row_filter(self):
        w = self.w
        data = store_fixtures.rows()
        data['x'] = [-2.5,1.25,np.nan]
        data['y'] = [40,-5,np.inf]
        w.session.base_df = data
        w.session.rebuild()
        w.update_ids_table()
        table = w.ids_bee_table
        columns = [table.horizontalHeaderItem(i).text() for i in range(table.columnCount())]
        self.assertEqual(table.item(0,columns.index('x')).text(),'-2.5, 1.25')
        self.assertEqual(table.item(0,columns.index('y')).text(),'-5, 40')
        w._filter_revision = getattr(w,'_filter_revision',0)+1
        with patch.object(w,'filter_rows_for_view',side_effect=lambda rows:rows.loc[rows.frame.eq(2)]):
            w.update_ids_table()
        self.assertEqual(table.item(0,columns.index('x')).text(),'1.25, 1.25')
        self.assertIn('annotation center',table.horizontalHeaderItem(columns.index('x')).toolTip())

    def test_single_row_lookup_does_not_sort_frame_or_alias_working_data(self):
        w = self.w
        with patch.object(w.session,'frame_rows',side_effect=AssertionError('frame sorted')):
            row = w.row_for_track_frame(1,5)
            self.assertIsNone(w.row_for_track_frame(200,5))
        row['x'] = 999
        self.assertEqual(w.session.working_df.loc[row.name,'x'],50)

    def test_selected_row_lookup_keeps_smallest_identity_and_duplicate_sort_order(self):
        w = self.w
        w.selected_track_ids = {1,2}
        with patch.object(w.session,'frame_rows',side_effect=AssertionError('frame sorted')):
            self.assertEqual(w.row_for_selected_tracks_frame(5).track_id,1)
            self.assertIsNone(w.row_for_selected_tracks_frame(50))
        extra = w.session.base_df.loc[w.session.base_df.frame.eq(5) & w.session.base_df.track_id.eq(1)].copy()
        extra['x'] = 3
        w.session.base_df = pd.concat([w.session.base_df,extra],ignore_index=True)
        w.session.rebuild()
        self.assertEqual(w.row_for_selected_tracks_frame(5).x,3)
        w.selected_track_ids = {999}
        self.assertIsNone(w.row_for_selected_tracks_frame(5))

    def test_class_and_delete_confirm_unless_checkbox_is_unchecked(self):
        w = self.w
        for state in (Qt.Checked,Qt.PartiallyChecked,Qt.Unchecked):
            w.change_confirm_check.setCheckState(state)
            for op in ('class','delete'):
                with patch.object(w,'confirm_partial_merge',return_value='apply') as confirm:
                    self.assertEqual(w.confirm_edit_scope('preview',op,False),'apply')
                self.assertEqual(confirm.call_count,0 if state == Qt.Unchecked else 1)

    def test_hive_axis_follows_mouse_until_click_then_stays_fixed_without_creating_rows(self):
        w = self.place_origin()
        before = w.session.working_df.copy()
        w.update_mouse_coord(50,30)
        self.assertEqual(w.canvas.axis_preview_point,(50.,30.))
        self.assertIsNone(w._marker_draft)
        w.handle_canvas_click(60,40,False,False)
        w.update_mouse_coord(80,50)
        self.assertEqual(w.canvas.axis_preview_point,(60.,40.))
        self.assertIsNone(w.marker_reference_point("hive"))
        pd.testing.assert_frame_equal(w.session.working_df,before)
        with patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch.object(w,'after_model_changed'),patch.object(w,'prompt_update_boutlist_fields'), \
             patch.object(w,'confirm_marker_value',side_effect=w.apply_marker_value):
            w.set_selected_marker()
        self.assertIsNone(w.canvas.axis_preview_point)
        self.assertEqual(w.marker_reference_point("hive"),(60,40,w.current_frame))

    def test_axis_preview_is_available_without_annotations_and_uses_both_render_paths(self):
        w = self.w
        w.session.base_df = w.session.base_df.iloc[:0].copy()
        w.session.rebuild()
        w.selected_track_ids.clear()
        w.active_track_id = None
        self.place_origin()
        w.update_mouse_coord(50,30)
        canvas = w.canvas
        canvas.overlay_show_axes = False
        packet = canvas.gl_static_overlay_packet
        self.assertTrue(any(item.text == 'origin (0,0)' and (item.x,item.y)==(50.,30.) for item in packet.text))
        image = QImage(800,500,QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        try:
            with patch.object(canvas,'draw_outlined_text',wraps=canvas.draw_outlined_text) as label:
                canvas.draw_coordinate_axes(painter)
            self.assertTrue(label.called)
        finally:
            painter.end()
        self.assertTrue(w.session.working_df.empty)

    def test_escape_and_outside_clear_remove_only_hive_preview(self):
        w = self.place_origin()
        w.update_mouse_coord(50,30)
        w.handle_canvas_click(60,40,False,False)
        global_pos = w.mapToGlobal(w.rect().topLeft())
        event = QMouseEvent(QEvent.MouseButtonPress,QPointF(0,0),QPointF(global_pos),
                            Qt.LeftButton,Qt.LeftButton,Qt.NoModifier)
        w.marker_picking_filter.eventFilter(w,event)
        self.assertIsNone(w.canvas.axis_preview_point)
        self.assertIsNone(w._marker_draft)
        self.assertEqual(w.picking_marker_key, 'origin')
        w.handle_canvas_click(70,45,False,False)
        w.cancel_pending_modes()
        self.assertIsNone(w.canvas.axis_preview_point)
        self.assertIsNone(w.marker_reference_point("hive"))

    def test_canvas_click_in_letterbox_sets_a_hive_candidate(self):
        w = self.place_origin()
        w.canvas.setFixedSize(320, 180)
        w.canvas.set_video_dimensions(120, 120)
        w.canvas.zoom = .75
        w.canvas.pan = QPoint()
        w.canvas._update_rects()
        point = w.canvas.rect().topLeft() + QPoint(2, w.canvas.height() // 2)
        self.assertFalse(w.canvas._draw_rect.contains(point))
        event = QMouseEvent(QEvent.MouseButtonPress, QPointF(point), QPointF(w.canvas.mapToGlobal(point)),
                            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        QApplication.sendEvent(w.canvas, event)
        self.assertLess(w._marker_draft["x"], 0)

    def test_expanded_canvas_preview_is_transformed_exactly_once(self):
        w = self.place_origin()
        w.canvas.set_coordinate_transform(np.array([[1,0,30],[0,1,20],[0,0,1]],dtype=float))
        w.update_mouse_coord(50,30)
        self.assertEqual(w.canvas.axis_preview_point,(80.,50.))
        w.handle_canvas_click(50,30,False,False)
        draft = w._marker_draft
        self.assertEqual((draft['x'], draft['y'], draft['frame']), (50., 30., w.current_frame))
        self.assertEqual(draft['source_px'], [50., 30.])
        self.assertEqual(draft['source_observation_frame'], w.current_frame)
        w.update_mouse_coord(100,80)
        self.assertEqual(w.canvas.axis_preview_point,(80.,50.))


if __name__ == '__main__':
    unittest.main()
