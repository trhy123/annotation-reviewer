import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from core.operation_stash import OperationStash
from media.video_timeline import UnresolvedPicture
import test_settings_roundtrip
import test_filter_ui


class OperationStashTests(unittest.TestCase):
    def test_copies_drafts_and_isolates_videos(self):
        stash = OperationStash()
        draft = dict(name='A',ranges=[(1,10)],range_text='1-10',anchors={'a':{'frame':'1','id':'7'}})
        entry = stash.add('a.mp4',draft)
        draft['anchors']['a']['id'] = '99'
        self.assertEqual(entry['anchors']['a']['id'],'7')
        self.assertFalse(stash.entries('b.mp4'))
        self.assertEqual(len(stash.entries('a.mp4')),1)
        stash.remove('a.mp4',entry['key'])
        self.assertFalse(stash.entries('a.mp4'))

    def test_picture_mapping_and_all_frames_drafts(self):
        stash = OperationStash()
        book = SimpleNamespace(reference=lambda frame:('ref',frame))
        draft = dict(name='A',ranges=[(2,8)],range_text='2-8',anchors={'a':{'frame':'2'},'b':{'frame':'8'}})
        entry = stash.add('a.mp4',draft,book)
        stash.reconcile('a.mp4',lambda ref:ref[1]+5,30)
        self.assertEqual(entry['ranges'],[(7,13)])
        self.assertEqual(entry['anchors']['a']['frame'],'7')
        all_entry = stash.add('a.mp4',dict(name='All',ranges=[(1,100)],all_frames=True),book)
        stash.reconcile('a.mp4',lambda ref:ref[1],80)
        self.assertEqual(all_entry['ranges'],[(1,80)])

    def test_unresolved_picture_invalidates_without_partial_rewrite(self):
        stash = OperationStash()
        book = SimpleNamespace(reference=lambda frame:frame)
        entry = stash.add('a.mp4',dict(name='A',ranges=[(1,10)],anchors={'a':{'frame':'draft'}}),book)
        def mapper(ref):
            raise UnresolvedPicture('no picture')
        stash.reconcile('a.mp4',mapper,20)
        self.assertEqual(entry['ranges'],[(1,10)])
        self.assertIn('invalid',entry)
        stash.reconcile('a.mp4',lambda ref:ref,20)
        self.assertEqual(entry['anchors']['a']['frame'],'draft')


class StashTrailGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        scope = test_settings_roundtrip.SettingsRoundtripTests.window(self,Path(folder.name)/'settings.ini')
        self.w = scope.__enter__()
        self.addCleanup(scope.__exit__,None,None,None)
        w = self.w
        w._recovery_enabled = False
        w.session.set_video_info('stash.mp4',fps=25,total_frames=100,width=200,height=100)
        w.session.base_df = pd.DataFrame([dict(frame=f,track_id=tid,x=f*15,y=tid*30,w=5,h=5,**{'class':'bee'})
            for tid in (1,2) for f in range(1,11)])
        w.session.rebuild()
        w.refresh_bounds()
        w.current_frame = 5
        w.active_track_id = 1
        w.selected_track_ids = {1}
        w.id_edit.setText('1')
        w.range_edit.setText('2-8')
        w.canvas.resize(900,500)
        w.canvas.set_image(QImage(200,100,QImage.Format.Format_RGB32))
        w.pick_trail_check.setChecked(True)
        w.pick_all_check.setChecked(True)

    def test_interpolate_labels_and_swap_stacked_ids(self):
        w = self.w
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        w.anchor_field_edits['a']['frame'].setText('2')
        w.anchor_field_edits['b']['frame'].setText('8')
        symbols = w.slider.symbol_layout()
        self.assertEqual([(s.frame,s.text) for s in symbols],[(2,'A'),(8,'B')])
        w.edit_tabs.setCurrentWidget(w.swap_tab_widget)
        for which,frame in (('begin',2),('end',8)):
            for key,value in dict(frame=str(frame),a='001',b='002').items():
                w.swap_field_edits[which][key].setText(value)
        symbols = w.slider.symbol_layout()
        self.assertEqual([(s.frame,s.text) for s in symbols],[(2,'001'),(2,'002'),(8,'001'),(8,'002')])
        self.assertLess(symbols[0].origins[0].y(),symbols[1].origins[0].y())
        self.assertAlmostEqual(symbols[0].bounds.center().x(),symbols[1].bounds.center().x(),delta=2)
        w.edit_tabs.setCurrentIndex(0)
        self.assertFalse(w.slider.symbol_layout())

    def test_hidden_trail_has_hover_but_cannot_seek(self):
        w,interaction = self.w,self.w.tracking_input
        w.trail_before_check.setChecked(False)
        w.trail_after_check.setChecked(False)
        point = interaction.point(60,30)
        hovered = interaction.nearest_trail_point(point,modifiers=Qt.KeyboardModifier.NoModifier)
        self.assertEqual(hovered[:2],(1,4))
        interaction.set_hover(hovered)
        self.assertIn('bee 1 (4)',interaction.hover_label)
        with patch.object(w,'seek_frame') as seek:
            self.assertFalse(interaction.pick_trail(point,modifiers=Qt.KeyboardModifier.NoModifier))
        seek.assert_not_called()

    def test_hidden_range_point_and_isolated_visible_point_cannot_seek(self):
        w,interaction = self.w,self.w.tracking_input
        w.trail_before_check.setChecked(True)
        w.before_trail_simple_check.setChecked(True)
        w.trail_after_check.setChecked(False)
        w.before_trail_range_edit.setText('2-4, 8')
        hidden = interaction.point(90,30)
        self.assertEqual(interaction.nearest_trail_point(hidden,modifiers=Qt.KeyboardModifier.NoModifier)[:2],(1,6))
        with patch.object(w,'seek_frame') as seek:
            self.assertFalse(interaction.pick_trail(hidden,modifiers=Qt.KeyboardModifier.NoModifier))
            self.assertFalse(interaction.pick_trail(interaction.point(120,30),modifiers=Qt.KeyboardModifier.NoModifier))
            self.assertTrue(interaction.pick_trail(interaction.point(45,30),modifiers=Qt.KeyboardModifier.NoModifier))
        seek.assert_called_once_with(3)

    def test_stash_entry_preview_restore_and_explicit_send(self):
        w = self.w
        w.operation_stash_btn.click()
        dialog = w.operation_stash_dialog
        self.assertFalse(dialog.isModal())
        dialog.store('range')
        self.assertEqual(len(w.operation_stash.entries(w.session.video_path)),1)
        self.assertEqual(len(w.session.commands),0)
        self.assertEqual(w._stash_preview_ranges,[(2,8)])
        w.id_edit.setText('2')
        w.range_edit.setText('20-30')
        dialog.restore('Use range')
        self.assertEqual(w.id_edit.text(),'1')
        self.assertEqual(w.range_edit.text(),'2-8')
        dialog.destination.setCurrentText('Interpolate')
        dialog.restore('Send')
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(),'2')
        self.assertEqual(float(w.anchor_field_edits['a']['x'].text()),30)
        self.assertEqual(len(w.session.commands),0)
        dialog.destination.setCurrentText('Trajectory')
        dialog.restore('Send')
        self.assertEqual(w.active_track_id,1)
        self.assertEqual(w.trajectory_panel.curve_start.value(),2)
        dialog.hide()
        self.assertFalse(w._stash_preview_ranges)
        dialog.close()

    def test_stash_video_switch_does_not_restore_previous_video_draft(self):
        w = self.w
        w.open_operation_stash()
        dialog = w.operation_stash_dialog
        dialog.store('range')
        w.session.video_path = Path('other.mp4')
        w.refresh_operation_stash_video()
        self.assertEqual(dialog.table.rowCount(),0)
        self.assertFalse(w._stash_preview_ranges)
        dialog.close()

    def test_manual_draft_geometry_and_missing_target_are_preserved_explicitly(self):
        w = self.w
        test_filter_ui.FilterGuiTests.manual(self)
        w.id_edit.setText('M1')
        w.range_edit.setText('2-4')
        w.open_operation_stash()
        dialog = w.operation_stash_dialog
        dialog.store('range')
        entry = dialog.selected()
        self.assertEqual(entry['manual_names'],['M1'])
        self.assertEqual(entry['auto_ids'],[])
        dialog.destination.setCurrentText('Interpolate')
        dialog.restore('Send')
        self.assertEqual(float(w.anchor_field_edits['a']['x'].text()),10)
        self.assertEqual(w.anchor_a['point_order'],1)
        dialog.destination.setCurrentText('Trajectory')
        dialog.restore('Send')
        self.assertEqual(w.active_manual_track_name,'M1')
        self.assertTrue(w.selected_manual_keys)
        w.manual_bundle = None
        w.range_edit.setText('50')
        with patch('ui.operations.stash.QMessageBox.warning') as warning:
            dialog.restore('Use range')
        warning.assert_called_once()
        self.assertEqual(w.range_edit.text(),'50')
        dialog.close()

    def test_over_time_scope_frozen_across_accumulation_and_single_frame_unlimited(self):
        w = self.w
        w.choose_range_over_time_check.setChecked(True)
        w.choose_range_add_check.setChecked(True)
        w.all_ids_check.setChecked(False)
        w.all_frames_check.setChecked(False)
        w.range_edit.setText('2-3, 7-8')
        w.start_box_range_select()
        self.assertEqual(w._box_select_scope['ids'],{1})
        self.assertEqual(w._box_select_scope['frames'],[(2,3),(7,8)])
        w.selected_track_ids = {2}
        w.id_edit.setText('2')
        w.range_edit.setText('50-60')
        self.assertEqual(w._box_select_scope['ids'],{1})
        self.assertEqual(w._box_select_scope['frames'],[(2,3),(7,8)])
        w.exit_box_range_select()
        w.range_edit.setText('5')
        w.start_box_range_select()
        self.assertIsNone(w._box_select_scope['frames'])
        w.exit_box_range_select()
        w.all_frames_check.setChecked(True)
        w.start_box_range_select()
        self.assertIsNone(w._box_select_scope['frames'])
        w.exit_box_range_select()
        self.assertTrue(w.all_frames_check.isChecked())


if __name__ == '__main__':
    unittest.main()
