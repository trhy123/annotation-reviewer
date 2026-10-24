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
    def test_merge_parts_stay_separate_in_storage_and_append(self):
        stash=OperationStash()
        entry=stash.add('parts.mp4',dict(auto_name=True,source='merge',merge=dict(target='112',source='123'),
            ranges=[(1,2)],last_frame=2,auto_ids=[112,123]))
        draft=dict(source='merge',merge=dict(target='112',source='125-126'),ranges=[(4,5)],last_frame=5,auto_ids=[112,125,126])
        self.assertEqual(entry['id_text'],'112 | 123')
        stash.append(entry,draft)
        self.assertEqual([part['text'] for part in entry['parts']],['112','123, 125-126'])
        self.assertEqual(entry['merge'],dict(target='112',source='123, 125-126'))

    def test_persistent_video_history_limits_only_automatic_and_keeps_serials(self):
        with tempfile.TemporaryDirectory() as folder:
            stash=OperationStash(folder,automatic_limit=3)
            manual=stash.add('a.mp4',dict(name='Manual',source='merge',ranges=[(1,2)]))
            for index in range(5):
                last=stash.add('a.mp4',dict(record_type='automatic',source='merge',auto_name=True,
                    ranges=[(1,2)],input_values=dict(target='1',source=str(index))))
            self.assertEqual(len(stash.entries('a.mp4')),4)
            self.assertIn(manual,stash.entries('a.mp4'));self.assertTrue(last['created_at'])
            stash.remove('a.mp4',last['key']);stash.close()
            reopened=OperationStash(folder,automatic_limit=3)
            self.assertEqual(len(reopened.entries('a.mp4')),3)
            newer=reopened.add('a.mp4',dict(auto_name=True,source='merge',ranges=[(3,4)]))
            self.assertGreater(newer['serial'],last['serial'])
            self.assertFalse(reopened.entries('b.mp4'))
            reopened.close()
            self.assertEqual(len(list(Path(folder).glob('*.json'))),1)
            self.assertFalse(list(Path(folder).glob('*.tmp')))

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
        raw=stash.add('a.mp4',dict(name='Inputs',ranges=[(2,8)],range_text='2-8',
            input_values={'range':'2-8','a.frame':'2','b.frame':'8','mid_anchors':[dict(frame='5',ids='1,2')]}),book)
        stash.reconcile('a.mp4',lambda ref:ref[1]+5,40)
        self.assertEqual(raw['input_values']['range'],'7-13')
        self.assertEqual(raw['input_values']['a.frame'],'7')
        self.assertEqual(raw['input_values']['mid_anchors'][0]['frame'],'10')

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
    def test_multipart_send_asks_once_for_smaller_destination_and_focused_outputs_restores_slots(self):
        w=self.w;w.merge_target_edit.setText('112');w.merge_source_edit.setText('123,125-126')
        w.open_operation_stash();dialog=w.operation_stash_dialog;dialog.store('merge')
        saved=dialog.selected();self.assertEqual(dialog.table.item(dialog.table.currentRow(),1).text(),'112 | 123,125-126')
        self.assertEqual(dialog.destination.currentText(),'Focused outputs')
        w._stash_input_source='merge';w.merge_target_edit.clear();w.merge_source_edit.clear()
        dialog.restore('Send')
        self.assertEqual(w.merge_target_edit.text(),'112');self.assertEqual(w.merge_source_edit.text(),'123,125-126')
        dialog.destination.setCurrentText('Range')
        with patch('ui.operations.stash.QInputDialog.getItem',return_value=('2. Source: 123,125-126',True)) as choose:
            dialog.restore('Send');choose.assert_called_once()
        self.assertEqual(w.id_edit.text(),'123,125-126')
        before=(w.id_edit.text(),w.range_edit.text())
        with patch('ui.operations.stash.QInputDialog.getItem',return_value=('',False)):
            dialog.restore('Send')
        self.assertEqual((w.id_edit.text(),w.range_edit.text()),before)
        self.assertEqual([part['text'] for part in saved['parts']],['112','123,125-126'])
        for control in (dialog.from_time,dialog.to_time):
            self.assertFalse(control.calendarPopup());self.assertTrue(control.displayFormat().startswith('HH:mm:ss'))
        self.assertFalse(w.session.commands);dialog.close()

    def test_clear_preserves_complete_inputs_and_restore_does_not_execute(self):
        w=self.w;history=w.operation_input_history
        w.merge_target_edit.setText('1');w.merge_source_edit.setText('2, 77')
        w.id_interpolate_between_check.setChecked(True)
        w.id_pair_clear_btn.click();history.flush()
        entries=w.operation_stash.entries(w.session.video_path)
        saved=next(entry for entry in entries if entry.get('input_values',{}).get('source')=='2, 77')
        self.assertEqual(saved['record_type'],'automatic');self.assertIn('Merge ID',saved['name'])
        self.assertEqual(saved['input_values']['range'],'2-8')
        self.assertEqual(w.merge_source_edit.text(),'')
        history.restore(saved)
        self.assertEqual(w.merge_source_edit.text(),'2, 77');self.assertEqual(w.merge_target_edit.text(),'1')
        self.assertTrue(w.id_interpolate_between_check.isChecked());self.assertFalse(w.session.commands)
        saved['input_values'].update(id='1',range='7-8',all_ids=True,all_frames=True)
        history.restore(saved)
        self.assertEqual(w.id_edit.text(),'1');self.assertEqual(w.range_edit.text(),'7-8')
        self.assertTrue(w.all_ids_check.isChecked());self.assertTrue(w.all_frames_check.isChecked())

    def test_automatic_input_coalescing_excludes_parameters_and_playback(self):
        w=self.w;history=w.operation_input_history
        for text in ('2','2,','2, 55'):
            w.merge_source_edit.setText(text);w.merge_source_edit.textEdited.emit(text)
        history.flush()
        entries=w.operation_stash.entries(w.session.video_path)
        self.assertEqual(len(entries),1);self.assertEqual(entries[0]['input_values']['source'],'2, 55')
        w.merge_source_edit.textEdited.emit('2, 55');history.flush();self.assertEqual(len(entries),1)
        w.decoder_threads_spin.setValue(2) if hasattr(w,'decoder_threads_spin') else w.trajectory_panel.soft_radius.setValue(20)
        w.current_frame=9;w.range_edit.setText('9');history.flush()
        self.assertEqual(len(entries),1)
        w.anchor_field_edits['a']['frame'].setText('12-');w.anchor_field_edits['a']['frame'].textEdited.emit('12-')
        history.flush();saved=entries[-1]
        w.clear_interpolate_btn.click();history.flush();history.restore(saved)
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(),'12-');self.assertFalse(w.session.commands)

    def test_stash_filters_time_type_source_and_sorted_selection(self):
        w=self.w;w.open_operation_stash();dialog=w.operation_stash_dialog;stash=w.operation_stash
        old=stash.add(w.session.video_path,dict(name='Manual Merge',source='merge',source_label='Edit / Merge ID',
            ranges=[(2,3)],created_at='2026-10-23T10:00:00.000+00:00'))
        new=stash.add(w.session.video_path,dict(name='Auto Swap',record_type='automatic',source='swap',source_label='Edit / Swap',
            ranges=[(5,6)],created_at='2026-10-24T10:00:00.000+00:00'))
        dialog.refresh(new['key']);self.assertEqual(dialog.table.item(0,0).text(),'Auto Swap')
        self.assertEqual(dialog.selected()['key'],new['key'])
        dialog.type_filter.setCurrentText('Manual');self.assertEqual(dialog.table.rowCount(),1)
        self.assertIsNone(dialog.selected());self.assertEqual(dialog.table.item(0,0).text(),'Manual Merge')
        dialog.type_filter.setCurrentText('All records');dialog.source_filter.setCurrentIndex(dialog.source_filter.findData('swap'))
        self.assertEqual(dialog.table.rowCount(),1)
        dialog.text_filter.setText('missing');self.assertEqual(dialog.table.rowCount(),0)
        dialog.text_filter.clear();dialog.source_filter.setCurrentIndex(0)
        from PySide6.QtCore import QDateTime
        dialog.from_time.setDateTime(QDateTime.fromString('2026-10-24T00:00:00.000+00:00',Qt.ISODateWithMs))
        dialog.from_check.setChecked(True);self.assertEqual(dialog.table.rowCount(),1)
        self.assertEqual(dialog.table.item(0,0).text(),'Auto Swap')
        dialog.close()

    def test_store_tracking_replaces_manual_draft_and_never_changes_automatic_record(self):
        w=self.w;w.open_operation_stash();dialog=w.operation_stash_dialog
        dialog.store('range');key=dialog.selected()['key']
        w.tracking_controller.panel.track_id.setText('77');dialog.store('tracking',replace_selected=True)
        self.assertEqual(dialog.selected()['key'],key)
        self.assertEqual(dialog.selected()['input_values']['track_id'],'77')
        saved=w.operation_stash.add(w.session.video_path,dict(record_type='automatic',source='tracking',auto_name=True,
            ranges=[(5,5)],input_values=dict(track_id='88')))
        dialog.refresh(saved['key']);dialog.store('tracking',replace_selected=True)
        self.assertNotEqual(dialog.selected()['key'],saved['key']);self.assertEqual(saved['input_values']['track_id'],'88')
        dialog.close()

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
        warning.assert_not_called()
        self.assertEqual(w.range_edit.text(),'2-4')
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
