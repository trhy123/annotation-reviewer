import csv
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
from threading import Event
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QMessageBox, QPushButton, QTableWidget
from app.config import boutlist_values_equal, update_boutlist_cells_preserve_text
from core.annotation_store import ResultStore
from core.boutlist_edit import BoutlistEditor
from core.boutlist_fields import canonical_columns, validate_mapping
from core.reviewer_core import V5AnnotationSession, read_boutlist
from core.scale_calibration import calibration_display_text, calibration_mean_scale, calibration_to_json_value, normalize_calibration
from ui.boutlist_dialog import BoutSelectDialog
from ui.operations.file import OperationsFileMixin
from ui.operations.metadata import OperationsMetadataMixin
from test_annotation_store import rows
import test_settings_roundtrip as window_support


def spatial_scale(factor=0.05):
    return {'type': 'affine', 'matrix_px_to_cm': [[factor, 0, 0], [0, factor * 2, 0], [0, 0, 1]],
            'mean': 15.0, 'space': 'image'}


class BoutlistMetadataTests(unittest.TestCase):
    def test_replace_annotation_detaches_the_explicit_bout_even_with_the_same_filename(self):
        files = []
        for name, start in (('first', 2), ('second', 3)):
            src = self.root / name / 'clip.sqlite'
            src.parent.mkdir()
            with ResultStore(src) as store:
                store.save(rows(), metadata_values={'info_points': {'analysis_start_frame': start}})
            files.append(src)
        previous, replacement = files
        path = self.root / 'bouts.csv'
        path.write_text('trial_id,annotation_file,analysis_start_frame,scale_px_per_cm\n'
                        'first,first/clip.sqlite,2,20\n', encoding='utf-8')
        initial = path.read_bytes()
        with (window_support.SettingsRoundtripTests.window(self, self.root / 'browse.ini') as w,
              patch.object(QMessageBox, 'critical') as error):
            w.auto_open_video_check.setChecked(False)
            w.default_boutlist_edit.setText(str(path))
            w.open_boutlist_dialog()
            w.boutlist_dialog.selected_index = 0
            w.open_selected_bout(w.boutlist_dialog)
            error.assert_not_called()
            self.assertEqual(w.session.annotation_path.resolve(), previous.resolve())
            self.assertEqual(w.selected_boutlist_row_index, 0)
            path.write_bytes(initial.replace(b'first/clip.sqlite', b'clip.sqlite'))
            initial = path.read_bytes()
            w.load_annotation(replacement, auto_open_video=False)

            error.assert_not_called()
            self.assertEqual(w.session.annotation_path.resolve(), replacement.resolve())
            self.assertEqual(w.session.working_analysis_start_frame, 3)
            self.assertIsNone(getattr(w, '_metadata_conflict_dialog', None))
            self.assertIsNone(w.selected_boutlist_row_index)
            self.assertIsNone(w.pending_bout_metadata)
            self.assertIsNone(w.locate_current_boutlist_row(w.read_mapped_boutlist(path)))
            self.assertFalse(w.prompt_update_boutlist_fields({'scale_px_per_cm': 22}, reason='Scale'))
        self.assertEqual(path.read_bytes(), initial)

    def test_exact_annotation_path_wins_when_bout_paths_have_the_same_basename(self):
        path = self.root / 'bouts.csv'
        for directory in ('a', 'b'):
            (self.root / directory).mkdir()
            with ResultStore(self.root / directory / 'clip.sqlite') as store:
                store.save(rows())
        path.write_text('trial_id,annotation_file,analysis_start_frame\na,a/clip.sqlite,2\nb,b/clip.sqlite,3\n',
                        encoding='utf-8')
        with (window_support.SettingsRoundtripTests.window(self, self.root / 'direct.ini') as w,
              patch.object(QMessageBox, 'critical') as error):
            w.default_boutlist_edit.setText(str(path))
            w.load_annotation(self.root / 'b' / 'clip.sqlite', auto_open_video=False)
            error.assert_not_called()
            self.assertEqual(w.session.working_analysis_start_frame, 3)
            self.assertEqual(w.locate_current_boutlist_row(w.read_mapped_boutlist(path)), 1)

    def test_boutlist_confirmation_scrolls_and_lists_only_enabled_columns(self):
        from PySide6.QtWidgets import QDialogButtonBox, QPlainTextEdit

        path = self.root / 'bouts.csv'
        path.write_text('trial_id,annotation_file,scale_px_per_cm,scale_calibration,analysis_start_frame\n'
                        'A,clip.sqlite,10,keep-ruler,3\n', encoding='utf-8')
        with window_support.SettingsRoundtripTests.window(self, self.root / 'dialog.ini') as w:
            w._boutlist_field_mapping.update(scale_calibration='', analysis_start_frame='')
            w.default_boutlist_edit.setText(str(path))
            w.session.annotation_path = self.root / 'clip.sqlite'
            completed = []

            def observe_dialog():
                dialog = QApplication.activeModalWidget()
                if dialog is None:
                    return
                body = dialog.findChild(QPlainTextEdit)
                footer = dialog.findChild(QDialogButtonBox)
                if body is not None and footer is not None:
                    completed.append((body.toPlainText(), body.verticalScrollBar().maximum(),
                                      body.isReadOnly(), footer.isVisible()))
                    dialog.accept()
                else:
                    dialog.reject()

            QTimer.singleShot(0, observe_dialog)
            with patch('ui.operations.file.QMessageBox.question', return_value=QMessageBox.Yes):
                self.assertTrue(w.prompt_update_boutlist_fields(
                    dict(scale_px_per_cm=20, scale_calibration={'type': 'affine'}, analysis_start_frame=7),
                    reason='\n'.join(f'Context line {i}' for i in range(150)),
                ))
            self.assertEqual(len(completed), 1)
            details, maximum, read_only, footer_visible = completed[0]
            self.assertGreater(maximum, 0)
            self.assertTrue(read_only and footer_visible)
            self.assertIn('scale_px_per_cm', details)
            self.assertNotIn('scale_calibration', details)
            self.assertNotIn('analysis_start_frame', details)
        with path.open(encoding='utf-8-sig', newline='') as source:
            self.assertEqual(next(csv.DictReader(source)), dict(trial_id='A', annotation_file='clip.sqlite',
                scale_px_per_cm='20', scale_calibration='keep-ruler', analysis_start_frame='3'))

    def test_capture_alignment_preserves_manual_frames_at_different_rates(self):
        from matching.manual_track_matching import resolve_manual_track_frames
        from app.config import canonical_boutlist_value
        raw=pd.DataFrame({'point_order':[1,2,3],'frame_reverse_abs':[1,5,10]})
        with window_support.SettingsRoundtripTests.window(self,self.root/'alignment.ini') as w:
            w.session.fps=50
            for reverse,trk_fps,trk_capture in ((False,50,50),(True,50,50),(False,25,50),(True,25,3.5),(True,25,1)):
                with self.subTest(reverse=reverse,trk_fps=trk_fps):
                    old=dict(capture_frame=100,trk_capture_frame=trk_capture,trk_fps=trk_fps,
                             trk_reverse=int(reverse))
                    w.manual_metadata=dict(old);w.set_manual_metadata_controls(old)
                    before=resolve_manual_track_frames(raw,old,1,detection_fps=50,capture_frame=100)
                    w.session.working_capture_frame=107
                    w.preserve_manual_capture_alignment(100)
                    expected=trk_capture+(-1 if reverse else 1)*7*trk_fps/50
                    self.assertAlmostEqual(w.match_trk_capture_spin.value(),expected)
                    self.assertAlmostEqual(w.manual_metadata['trk_capture_frame'],expected)
                    after=resolve_manual_track_frames(raw,w.manual_metadata,1,detection_fps=50,capture_frame=107)
                    pd.testing.assert_series_equal(before,after)
                    self.assertEqual(w.manual_metadata_from_controls({})['trk_capture_frame'],expected)
                    self.assertEqual(canonical_boutlist_value('trk_capture_frame',str(expected)),expected)
            w.manual_metadata={'capture_frame':100};w.set_manual_metadata_controls(w.manual_metadata)
            w.session.working_capture_frame=110;w.preserve_manual_capture_alignment(100)
            self.assertEqual(w.match_trk_capture_spin.text(),'')
            self.assertNotIn('trk_capture_frame',w.manual_metadata)

    def test_capture_alignment_is_one_undoable_edit(self):
        from core.reviewer_core import EditCommand
        with window_support.SettingsRoundtripTests.window(self,self.root/'capture.ini') as w:
            source=self.root/'capture.csv'
            source.write_text('frame,track_id,class,detected,confidence,x,y,w,h\n1,1,bee,1,90,40,40,10,10\n')
            w.session.load_annotation(source)
            w.session.set_video_info('capture.mp4',fps=50,total_frames=200,width=100,height=100)
            w.session.capture_frame=w.session.working_capture_frame=100
            old=dict(capture_frame=100,trk_capture_frame=50,trk_fps=25,trk_reverse=1)
            w.manual_metadata=dict(old);w.set_manual_metadata_controls(old)
            command=EditCommand('set_capture',{'capture_frame':110})
            with patch.object(w,'require_video_index',return_value=True), \
                 patch.object(w,'prepare_for_annotation_edit',return_value=True), \
                 patch.object(w,'show_frame'),patch.object(w,'refresh_display'), \
                 patch.object(w,'prompt_update_boutlist_fields') as sync:
                self.assertTrue(w.confirm_and_apply(command,confirm=False))
                self.assertEqual(w.session.working_capture_frame,110)
                self.assertEqual(w.match_trk_capture_spin.value(),45)
                self.assertEqual(sync.call_args.args[0]['trk_capture_frame'],45)
                self.assertEqual(len(w.session.commands),1)
                self.assertTrue(w._undo_once())
                self.assertEqual(w.session.working_capture_frame,100)
                self.assertEqual(w.match_trk_capture_spin.value(),50)
                self.assertTrue(w._redo_once())
                self.assertEqual(w.session.working_capture_frame,110)
                self.assertEqual(w.match_trk_capture_spin.value(),45)

    def test_fixed_video_calibration_is_saved_and_independent_of_capture(self):
        from matching.manual_track_matching import DEFAULT_VIDEO_REFERENCE, resolve_video_alignment_frame

        source = self.root / 'clip.csv'
        source.write_text('frame,track_id,class,detected,confidence,x,y,w,h\n1,1,bee,1,90,40,40,10,10\n')
        with window_support.SettingsRoundtripTests.window(self, self.root / 'alignment.ini') as w:
            w.session.load_annotation(source)
            self.assertEqual(w.match_video_reference_edit.reference, DEFAULT_VIDEO_REFERENCE)
            w.session.working_capture_frame = 18
            w.match_trk_capture_spin.setValue(13)
            w.match_video_reference_edit.setText('25')
            w.match_video_reference_edited()
            self.assertEqual(resolve_video_alignment_frame(w.manual_metadata_from_controls()), 25)

            w.session.working_capture_frame = 21
            w.preserve_manual_capture_alignment(18)
            self.assertEqual(w.match_trk_capture_spin.value(), 13)
            self.assertEqual(w.match_video_reference_edit.text(), '25')
            saved = self.root / 'clip.sqlite'
            snapshot, _ = w.session.prepare_save(saved)
            snapshot.save_edited_as(saved)
            loaded = V5AnnotationSession()
            loaded.load_annotation(saved)
            self.assertEqual(loaded.working_info_points['trk_video_reference'], '25')

    def test_queue_saves_points_and_verification_to_explicit_boutlist(self):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QCheckBox
        from core.annotation_store import metadata
        from core.review_queue import read_queue
        from core.reviewer_core import EditCommand
        from ui.review_queue import open_review_queue

        source = self.root/'source.sqlite'
        with ResultStore(source) as store:
            store.save(rows())
        table = self.root/'chosen.csv'
        default = self.root/'default.csv'
        contents = 'bout_id,annotation_file,capture_frame,nest_x_px,victim_id_at_capture,custom_review\nB1,source.sqlite,1,20,9,0\n'
        table.write_text(contents, encoding='utf-8')
        default.write_text(contents, encoding='utf-8')
        queue = self.root/'queue.csv'
        queue.write_text('bout_id,annotation_file,start_frame,boutlist_file\nB1,other.sqlite,1,default.csv\nB1,,2,default.csv\n',
                         encoding='utf-8')

        def confirm(dialog):
            checkbox = dialog.findChild(QCheckBox, 'review_field_custom_review')
            self.assertTrue(checkbox.isEnabled())
            checkbox.setChecked(True)
            return QDialog.DialogCode.Accepted

        with window_support.SettingsRoundtripTests.window(self, self.root/'settings.ini') as window:
            window._recovery_enabled = False
            window._bout_is_open = False
            window.default_boutlist_edit.setText(str(default))
            window.verification_types = [dict(key='custom_review', enabled=True, sync=True,
                                              kind='checkbox', question='Check the tracks')]
            window._boutlist_field_mapping.update(bout_id='bout_id', custom_review='custom_review',
                                                   victim_id_at_capture='victim_id_at_capture')
            with patch.object(window, 'auto_open_annotation_video'), \
                 patch('ui.operations.file.QMessageBox.information') as saved, \
                 patch('ui.operations.file.QMessageBox.warning') as warning, \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                dock = open_review_queue(window, queue, boutlist=table)
                dock.go(0)
                self.assertIn('mismatch', dock.errors[0])
                self.assertFalse(dock.table.item(0, 0).flags() & Qt.ItemFlag.ItemIsEnabled)
                self.assertEqual(dock.index, 1)
                self.assertEqual(window.session.annotation_path, source.resolve())
                self.assertTrue(window._bout_is_open)
                self.assertEqual(window.selected_boutlist_path, table.resolve())
                window.session.add_command(EditCommand('set_capture', {'capture_frame': 2}))
                window.commit_info_points({'victim_id_at_capture': 1}, note='Review markers')
                window.session.add_command(EditCommand('set_hive', {'x': 42, 'y': 15}))
                self.assertEqual(table.read_text(encoding='utf-8'), contents)
                window.verify_before_save_check.setChecked(True)
                with patch.object(QDialog, 'exec', new=confirm):
                    window.save_current_annotations()
                deadline = time.monotonic() + 10
                while (not saved.called or window.annotation_save_thread is not None) and not failed.called and time.monotonic() < deadline:
                    QTest.qWait(20)
                failed.assert_not_called()
                warning.assert_not_called()
                saved.assert_called_once()
                row = window.read_mapped_boutlist(table).iloc[0]
                self.assertEqual([row[key] for key in ('capture_frame', 'nest_x_px', 'victim_id_at_capture', 'custom_review')],
                                 ['2', '42', '1', '1'])
                self.assertEqual(metadata(source)['info_points']['capture_frame'], 2)
                self.assertEqual(default.read_text(encoding='utf-8'), contents)
                saved_table = table.read_bytes()
                table.write_bytes(saved_table.replace(b'source.sqlite', b'other.sqlite'))
                before = source.stat().st_mtime_ns
                window.save_current_annotations()
                self.assertIn(1, dock.errors)
                self.assertEqual(source.stat().st_mtime_ns, before)
                warning.assert_called_once()
                table.write_bytes(saved_table)

                queue.write_text('bout_id,annotation_file,start_frame,boutlist_file\nB1,source.sqlite,1,default.csv\n',
                                 encoding='utf-8')
                standalone = open_review_queue(window, queue)
                standalone.go(0)
                self.assertEqual(window.configured_boutlist_path(), default)
                chosen = table.read_bytes()
                with patch.object(QDialog, 'exec', new=confirm):
                    window.verify_review_btn.click()
                self.assertEqual(window.read_mapped_boutlist(default).iloc[0]['custom_review'], '1')
                default.write_text(contents, encoding='utf-8')
                window.session.add_command(EditCommand('set_capture', {'capture_frame': 3}))
                saved.reset_mock()
                with patch.object(QDialog, 'exec', new=confirm):
                    window.save_current_annotations()
                deadline = time.monotonic() + 10
                while (not saved.called or window.annotation_save_thread is not None) and not failed.called and time.monotonic() < deadline:
                    QTest.qWait(20)
                failed.assert_not_called()
                saved.assert_called_once()
                self.assertEqual(metadata(source)['info_points']['capture_frame'], 3)
                self.assertEqual(table.read_bytes(), chosen)
                row = window.read_mapped_boutlist(default).iloc[0]
                self.assertEqual(row['custom_review'], '1')
                self.assertEqual(row['capture_frame'], '1')
                self.assertNotIn('custom_review', metadata(source)['info_points'])
                standalone.mark('corrected')
                self.assertEqual(read_queue(queue)[0]['status'], 'corrected')

    def test_save_sync_uses_output_path_and_never_points_path_metadata(self):
        from PySide6.QtTest import QTest
        actual = (self.root/'actual.sqlite').resolve()
        stale = self.root/'original.sqlite'
        with ResultStore(actual) as store:
            store.save(rows(), metadata_values=dict(annotation_file=str(stale), origin_video_file='old.mp4', trk_file='old.trk'))
        table = self.root/'boutlist.csv'
        with table.open('w',encoding='utf-8',newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['bout_id','annotation_file','origin_video_file','trk_file'])
            writer.writerow(['B1',str(actual),'current.mp4','current.trk'])
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as w:
            w.session.load_annotation(actual)
            w._recovery_enabled = False
            w._boutlist_field_mapping.update({key:key for key in ('annotation_file','origin_video_file','trk_file')})
            w.default_boutlist_edit.setText(str(table))
            w.verify_before_save_check.setChecked(False)
            w.use_relative_path_check.setCheckState(Qt.CheckState.Unchecked)
            self.assertEqual(w.session.metadata['annotation_file'], str(stale))
            sync = w.prompt_update_boutlist_fields
            with patch.object(w, 'prompt_update_boutlist_fields', wraps=sync) as prompt, \
                 patch('ui.operations.file.QMessageBox.critical') as failed, \
                 patch.object(w, 'confirm_boutlist_update', return_value=True), \
                 patch('ui.operations.file.QMessageBox.information') as saved:
                w.save_current_annotations()
                deadline = time.monotonic() + 8
                while not saved.called and not failed.called and time.monotonic() < deadline:
                    QTest.qWait(20)
            failed.assert_not_called()
            saved.assert_called_once()
            from core.annotation_store import load_annotations
            self.assertNotIn('annotation_file', load_annotations(actual)[1])
            self.assertEqual(prompt.call_args_list[0].args[0], {'annotation_file':str(actual)})
            self.assertFalse({'annotation_file','origin_video_file','trk_file'} & prompt.call_args_list[-1].args[0].keys())
            row = w.read_mapped_boutlist(table).iloc[0]
            self.assertEqual([row[key] for key in ('annotation_file','origin_video_file','trk_file')],
                             [str(actual),'current.mp4','current.trk'])

    def test_explicit_review_boutlist_receives_metadata_writeback_only(self):
        old=self.root/'old.csv';new=self.root/'new.csv'
        content=('bout_id,annotation_file,capture_frame,nest_x_px,scale_calibration,scale_px_per_cm,notes\n'
                 'B-1,source.sqlite,10,20,"{\"\"type\"\":\"\"affine\"\"}",2,keep\n')
        old.write_text(content,encoding='utf-8-sig');new.write_text(content,encoding='utf-8-sig')
        original=old.read_bytes()
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as w:
            w.session.video_path=None
            w.session.boutlist_path=new.resolve()
            w.default_boutlist_edit.setText(str(old))
            w.selected_boutlist_path=new.resolve();w.selected_boutlist_row_index=0
            w._boutlist_field_mapping['scale_calibration'] = 'scale_calibration'
            w.selected_boutlist_row_snapshot=w.read_mapped_boutlist(new).iloc[0].to_dict()
            with patch.object(w, 'confirm_boutlist_update', return_value=True):
                w.prompt_update_boutlist_fields({'capture_frame':22,'nest_x_px':42,
                    'scale_calibration':{'type':'affine','matrix_px_to_cm':[[0.1,0,0],[0,0.1,0],[0,0,1]]},
                    'scale_px_per_cm':10},reason='review integration')
        self.assertEqual(old.read_bytes(),original)
        updated=read_boutlist(new)
        self.assertEqual(str(updated.iloc[0]['capture_frame']),'22')
        self.assertEqual(str(updated.iloc[0]['nest_x_px']),'42')
        self.assertEqual(json.loads(updated.iloc[0]['scale_calibration'])['matrix_px_to_cm'],
                         [[.1, 0, 0], [0, .1, 0], [0, 0, 1]])

    def test_custom_review_sync_requires_saved_confirmation_and_json_cannot_bypass_it(self):
        path=self.root/'bouts.csv'
        path.write_text('trial_id,custom_review,points\n001,0,"{""custom_review"":false}"\n',encoding='utf-8-sig')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as w:
            row=dict(key='custom_review',enabled=True,question='Review custom condition',column='custom_review',sync=False)
            w.verification_types.append(row)
            w._boutlist_field_mapping.update(custom_review='',info_points='points')
            w.default_boutlist_edit.setText(str(path));w.selected_boutlist_path=path.resolve();w.selected_boutlist_row_index=0
            w.selected_boutlist_row_snapshot=w.read_mapped_boutlist(path).iloc[0].to_dict()
            with patch.object(w, 'confirm_boutlist_update', return_value=True) as question,patch('ui.operations.file.update_boutlist_cells_preserve_text') as write:
                w.prompt_update_boutlist_fields({'custom_review':True,'info_points':{'custom_review':True}},reason='test')
                question.assert_not_called();write.assert_not_called()
                row['sync']=True;w._boutlist_field_mapping['custom_review']='custom_review'
                w.selected_boutlist_row_snapshot=w.read_mapped_boutlist(path).iloc[0].to_dict()
                w.prompt_update_boutlist_fields({'custom_review':True},reason='test')
                question.assert_not_called();write.assert_not_called()
                saved=(w.session,getattr(w.session,'_document_generation',0),path.resolve(),0,{'custom_review':True},
                       w._annotation_revision, {'custom_review':'0'})
                w.prompt_update_boutlist_fields(saved[4],reason='test',saved_review=saved)
                question.assert_not_called();write.assert_called_once()

    def test_failed_background_load_retains_current_session_and_restores_edit_controls(self):
        path=self.root/'broken.sqlite';path.write_bytes(b'not a database')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            previous=window.session
            with patch.object(window,'clear_cross_file_undo_history') as clear, \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.load_annotation(path,auto_open_video=False)
                self.assertIs(window.session,previous)
                clear.assert_not_called();failed.assert_called_once()
                self.assertTrue(window.command_mode_tabs.isEnabled())
                self.assertTrue(window.canvas.isEnabled())

    def test_close_remembers_last_bout_across_dialog_reopen_and_open_reloads_it(self):
        annotation=self.root/'result.sqlite'
        with ResultStore(annotation,finalize=True) as store:
            store.save(rows())
        path=self.root/'bouts.csv'
        path.write_text('bout_id,annotation_file\n001,\n002,result.sqlite\n',encoding='utf-8-sig')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            window.default_boutlist_edit.setText(str(path))
            window.selected_boutlist_path=path.resolve()
            window.selected_boutlist_row_index=1
            window.selected_boutlist_row_snapshot=window.read_mapped_boutlist(path).iloc[1].to_dict()
            window.open_boutlist_dialog()
            dialog=window.boutlist_dialog
            window.close_current_bout()
            self.assertEqual(dialog.source_row(dialog.table.currentRow()),1)
            dialog.close();window.open_boutlist_dialog()
            self.assertEqual(dialog.source_row(dialog.table.currentRow()),1)
            with patch.object(window,'load_annotation') as load,patch.object(window,'confirm_save_if_dirty',return_value=True):
                dialog.accept_row(dialog.table.currentRow())
            load.assert_called_once()
            self.assertEqual(load.call_args.args[0].resolve(),annotation.resolve())

    def test_close_cancels_background_annotation_load_without_late_result(self):
        started_load=Event();finished=Event()
        def slow_load(session,path,*,cancelled=None,read_command_archive=True,read_undo=False):
            started_load.set()
            while not cancelled():
                time.sleep(.005)
            finished.set()
            raise InterruptedError('cancelled')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            with patch.object(V5AnnotationSession,'load_annotation',slow_load), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                def cancel_when_started():
                    if started_load.is_set():
                        window.close_current_bout()
                    else:
                        QTimer.singleShot(5,cancel_when_started)
                QTimer.singleShot(5,cancel_when_started)
                started=time.monotonic()
                window.load_annotation(self.root/'slow.sqlite',auto_open_video=False)
                self.assertLess(time.monotonic()-started,1)
                self.assertTrue(finished.wait(.5))
                self.assertIsNone(window.session.annotation_path)
                self.assertFalse(window.loading_label.isVisible())
                failed.assert_not_called()

    def test_disabled_or_unmapped_review_flags_do_not_prompt_boutlist_sync(self):
        path=self.root/'bouts.csv'
        path.write_text('trial_id\n001\n',encoding='utf-8-sig')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            window.default_boutlist_edit.setText(str(path))
            window.selected_boutlist_path=path.resolve();window.selected_boutlist_row_index=0
            window.selected_boutlist_row_snapshot=window.read_mapped_boutlist(path).iloc[0].to_dict()
            key=window.verification_types[0]['key']
            saved=(window.session,getattr(window.session,'_document_generation',0),path.resolve(),0,{key:'1'},
                   window._annotation_revision, {})
            with patch.object(window, 'confirm_boutlist_update') as question, \
                 patch('ui.operations.file.update_boutlist_cells_preserve_text') as write:
                next(row for row in window.verification_types if row['key']==key)['enabled']=False
                window.prompt_update_boutlist_fields(saved[4],reason='test',saved_review=saved)
                next(row for row in window.verification_types if row['key']==key)['enabled']=True
                window._boutlist_field_mapping[key]=''
                window.prompt_update_boutlist_fields(saved[4],reason='test',saved_review=saved)
                window._boutlist_field_mapping[key]=key
                window.prompt_update_boutlist_fields(saved[4],reason='test',saved_review=saved)
                question.assert_not_called();write.assert_not_called()

    def test_close_discards_slow_video_open_and_releases_its_late_capture(self):
        started_open=Event();release_open=Event();released=Event()
        capture=SimpleNamespace(release=released.set)
        def slow_open(path, *, preview=False):
            self.assertFalse(preview)
            started_open.set()
            release_open.wait(2)
            return capture
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            try:
                with patch('ui.operations.file.open_video_capture',side_effect=slow_open):
                    def cancel_when_started():
                        if started_open.is_set():
                            window.close_current_bout()
                        else:
                            QTimer.singleShot(5,cancel_when_started)
                    QTimer.singleShot(5,cancel_when_started)
                    started=time.monotonic()
                    window.load_video(self.root/'slow.mp4',auto_open_csv=False)
                    self.assertLess(time.monotonic()-started,1)
                    self.assertIsNone(window.session.video_path)
                    release_open.set()
                    self.assertTrue(released.wait(.5))
            finally:
                release_open.set()

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_raw_selection_headers_and_mapped_values_are_separate(self):
        path = self.root / 'bouts.csv'
        path.write_text('num,trial_id,camera_motion_enable,Custom,analysis_start_frame\n'
                        '0002,trial2,1,1.2300,0010\n0001,trial1,0,2.3000,0020\n', encoding='utf-8-sig')
        mapping = validate_mapping({'camera_motion': 'camera_motion_enable'})
        source = read_boutlist(path, raw_columns=True)
        mapped = read_boutlist(path, field_mapping=mapping)
        self.assertEqual(mapped.columns.tolist(), ['num', 'trial_id', 'camera_motion', 'Custom', 'analysis_start_frame'])
        self.assertEqual(mapped.iloc[0]['camera_motion'], '1')
        self.assertNotIn('camera_motion_enable', mapped)
        dialog = BoutSelectDialog(source)
        try:
            self.assertEqual([dialog.table.horizontalHeaderItem(c).text() for c in range(dialog.table.columnCount())], source.columns.tolist())
            self.assertEqual(dialog.table.item(0, 0).text(), '0002')
            dialog.table.sortItems(0, Qt.SortOrder.AscendingOrder)
            dialog.accept_row(0)
            self.assertEqual(dialog.selected_index, 1)
            self.assertEqual(mapped.iloc[dialog.selected_index]['trial_id'], 'trial1')
        finally:
            dialog.close()
            dialog.deleteLater()
        update_boutlist_cells_preserve_text(path, 1, {'camera_motion': 1}, field_mapping=mapping)
        with path.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream)
            saved = list(reader)
        self.assertEqual(reader.fieldnames, source.columns.tolist())
        self.assertEqual(saved[1]['camera_motion_enable'], '1')
        self.assertEqual(saved[1]['Custom'], '2.3000')
        self.assertNotIn('camera_motion', saved[1])

    def test_open_boutlist_passes_original_table_to_dialog_and_canonical_row_to_loader(self):
        path = self.root / 'bouts.csv'
        path.write_text('num,trial_id,camera_motion_enable,Custom\n0001,trial1,1,1.2300\n', encoding='utf-8-sig')
        raw_headers = read_boutlist(path, raw_columns=True).columns.tolist()
        fake = SimpleNamespace(default_boutlist_edit=SimpleNamespace(text=lambda: str(path)),
            _boutlist_editors={}, boutlist_dialog=None,
            isMinimized=lambda: False, raise_=lambda: None, activateWindow=lambda: None,
            _boutlist_field_mapping=validate_mapping({'camera_motion': 'camera_motion_enable'}),
            remember_dir=lambda *_args: None, confirm_save_if_dirty=lambda *_args: True,
            reset_loaded_bout_state=lambda **_kwargs: None, session=SimpleNamespace(video_path=None),
            resolve_video_from_boutlist=lambda *_args: None, resolve_annotation_from_boutlist=lambda *_args: None,
            read_mapped_boutlist=lambda p: read_boutlist(p, field_mapping=validate_mapping({'camera_motion':'camera_motion_enable'})),
            locate_current_boutlist_row=lambda table, **_kwargs: None)
        fake.show_boutlist_path = lambda p: OperationsFileMixin.show_boutlist_path(fake, p)
        fake.open_selected_bout = lambda d: OperationsFileMixin.open_selected_bout(fake, d)
        fake.boutlist_cell_saved = lambda *_args: None
        with patch('ui.operations.file.BoutSelectDialog') as factory, patch('ui.operations.file.QMessageBox.critical') as failed, \
                patch('ui.operations.file.QApplication.keyboardModifiers', return_value=Qt.KeyboardModifier.NoModifier):
            factory.return_value.selected_index = 0
            factory.return_value.editor.path = path.resolve()
            factory.return_value.isMinimized.return_value = False
            OperationsFileMixin.open_boutlist_dialog(fake)
            self.assertEqual(factory.call_args.args[0].columns.tolist(), raw_headers)
            factory.return_value.exec.assert_not_called()
            factory.return_value.show.assert_called_once()
            fake.annotation_commit_busy = lambda: False
            OperationsFileMixin.open_selected_bout(fake, factory.return_value)
            failed.assert_not_called()
        self.assertEqual(fake.pending_bout_metadata['camera_motion'], '1')
        self.assertNotIn('camera_motion_enable', fake.pending_bout_metadata)

    def test_swapped_mapping_does_not_drop_source_or_duplicate_columns(self):
        source = pd.DataFrame({'capture_frame': ['10'], 'analysis_start_frame': ['20'], 'Custom': ['001']})
        mapping = validate_mapping({'capture_frame': 'analysis_start_frame', 'analysis_start_frame': 'capture_frame'})
        result = canonical_columns(source, mapping)
        self.assertEqual(result.columns.tolist(), ['analysis_start_frame', 'capture_frame', 'Custom'])
        self.assertEqual(result.iloc[0]['capture_frame'], '20')
        self.assertEqual(source.iloc[0]['capture_frame'], '10')

    def engine(self):
        return SimpleNamespace(incoming_boutlist_scale=OperationsMetadataMixin.incoming_boutlist_scale)

    def resolve(self, annotation, bout, answer=QMessageBox.StandardButton.Yes):
        alternatives = {}
        result = OperationsMetadataMixin.resolve_metadata_conflicts(self.engine(), annotation, bout, alternatives=alternatives)
        return ({**result, **alternatives} if answer == QMessageBox.StandardButton.Yes else result), alternatives

    def test_precision_only_differences_do_not_prompt_or_reduce_saved_precision(self):
        result, question = self.resolve({'scale_px_per_cm': 23.2643016312, 'nest_x_px': 814},
                                        {'scale_px_per_cm': '23.264302', 'nest_x_px': '814.0'})
        self.assertFalse(question)
        self.assertEqual(result['scale_px_per_cm'], 23.2643016312)
        self.assertTrue(boutlist_values_equal('trk_fps', '29.97000001', 29.97))
        self.assertFalse(boutlist_values_equal('trk_fps', 29.97, 30))
        self.assertFalse(boutlist_values_equal('capture_frame', 10000000, 10000001))
        self.assertFalse(boutlist_values_equal('victim_id_at_capture', 10000000, 10000001))
        self.assertFalse(boutlist_values_equal('trial_id', '001', '1'))
        self.assertTrue(boutlist_values_equal('camera_motion', True, '1'))

    def test_json_comparison_ignores_key_order_and_numeric_noise(self):
        self.assertTrue(boutlist_values_equal('camera_anchor_keyframes', {'enabled': True, 'points': [[0, 23.2643016312]]},
                                              '{"points":[[0.0,23.264302]],"enabled":true}'))
        self.assertFalse(boutlist_values_equal('scale_calibration', {'matrix': [[1e-9]]}, {'matrix': [[2e-9]]}))
        self.assertFalse(boutlist_values_equal('info_events', [{'start': 10000000}], [{'start': 10000001}]))
        self.assertFalse(boutlist_values_equal('info_events', [{'start': 10000000}], [{'start': 10000001.0}]))
        self.assertTrue(boutlist_values_equal('info_events', [{'start': 10000000}], [{'start': 10000000.0}]))

    def test_bare_scalar_cannot_replace_complete_scale_or_trigger_its_conflict(self):
        model = spatial_scale()
        result, question = self.resolve({'scale_calibration': model, 'scale_px_per_cm': 15.0}, {'scale_px_per_cm': 99.0})
        self.assertFalse(question)
        self.assertEqual(result['scale_calibration'], model)
        self.assertEqual(result['scale_px_per_cm'], calibration_mean_scale(normalize_calibration(model)))
        # Even accepting an unrelated conflict cannot replace the scale model.
        result, question = self.resolve({'scale_calibration': model, 'capture_frame': 1},
                                        {'scale_px_per_cm': 99.0, 'capture_frame': 2})
        self.assertEqual(set(question), {'capture_frame'})
        self.assertEqual(result['capture_frame'], 2)
        self.assertEqual(result['scale_calibration'], model)

    def test_complete_bout_scale_is_compared_and_can_be_chosen_or_kept(self):
        original = spatial_scale()
        incoming = spatial_scale(0.08)
        result, question = self.resolve({'scale_calibration': original, 'scale_px_per_cm': 15},
                                        {'scale_calibration': incoming, 'scale_px_per_cm': 999})
        self.assertIn('scale_calibration', question)
        self.assertEqual(result['scale_calibration']['matrix_px_to_cm'], incoming['matrix_px_to_cm'])
        self.assertEqual(result['scale_px_per_cm'], 15)
        result, question = self.resolve({'scale_calibration': original, 'scale_px_per_cm': 15},
                                        {'scale_calibration': incoming, 'scale_px_per_cm': 999}, QMessageBox.StandardButton.No)
        self.assertEqual(result['scale_calibration'], original)
        self.assertEqual(result['scale_px_per_cm'], 15)

    def test_scalar_scale_updates_as_one_pair_and_no_keeps_both(self):
        result, question = self.resolve({'scale_calibration': 20.0, 'scale_px_per_cm': 20.0}, {'scale_px_per_cm': 25.0})
        self.assertEqual((result['scale_calibration'], result['scale_px_per_cm']), (25.0, 25.0))
        result, _ = self.resolve({'scale_calibration': 20.0, 'scale_px_per_cm': 20.0}, {'scale_px_per_cm': 25.0}, QMessageBox.StandardButton.No)
        self.assertEqual((result['scale_calibration'], result['scale_px_per_cm']), (20.0, 20.0))

    def sync_engine(self, source, calibration):
        session = V5AnnotationSession()
        session.base_df = rows()
        session.original_columns = list(session.base_df)
        session.base_scale_calibration = normalize_calibration(calibration)
        session.base_scale_px_per_cm = calibration_mean_scale(session.base_scale_calibration)
        session.info_points = {'review_notes': 'keep notes', 'verified_capture_pair': True}
        session.rebuild()
        fake = SimpleNamespace(session=session, configured_boutlist_path=lambda: self.root / 'bouts.csv',
            read_mapped_boutlist=lambda path: pd.DataFrame([source]), locate_or_choose_current_boutlist_row=lambda table: 0,
            incoming_boutlist_scale=OperationsMetadataMixin.incoming_boutlist_scale,
            prepare_for_annotation_edit=lambda: True, begin_processing=lambda: None, end_processing=lambda: None,
            manual_metadata={}, after_model_changed=lambda *_args, **_kwargs: None, update_marker_table=lambda: None,
            preserve_manual_capture_alignment=lambda _old: fake.manual_metadata.update(capture_frame=session.working_capture_frame),
            statusBar=lambda: SimpleNamespace(showMessage=lambda *_args: None),
            apply_loaded_camera_enable_state=Mock(), _boutlist_field_mapping=validate_mapping({}),
            compact_scale_calibration=lambda: calibration_to_json_value(session.scale_calibration),
            compact_session_metadata=lambda: {}, compact_session_events=lambda: [],
            marker_reference_point=lambda _key: None, marker_boutlist_values=lambda columns: {},
            missing_marker_columns=lambda _cols: '', read_marker_boutlist_values=lambda _row: ({}, ''))
        fake.verification_types=[dict(key='verified_capture_pair',enabled=True,sync=True,column='verified_capture_pair')]
        fake.verification_keys=lambda:{row['key'] for row in fake.verification_types}
        fake.current_marker_boutlist_fields = lambda: OperationsFileMixin.current_marker_boutlist_fields(fake)
        return fake

    def test_imported_scalar_becomes_a_saved_uniform_model(self):
        from ui.operations.match import OperationsMatchMixin
        from core.scale_calibration import UNIFORM_SCALE

        fake = self.sync_engine({'scale_px_per_cm': 25}, 20.)
        with patch('ui.operations.metadata.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes), \
             patch('ui.operations.metadata.QMessageBox.critical') as failed:
            OperationsMetadataMixin.sync_markers_from_boutlist(fake)
        failed.assert_not_called()
        self.assertEqual(fake.session.scale_calibration['geometry_engine_version'], UNIFORM_SCALE)
        self.assertEqual(fake.session.scale_calibration['mean'], 25.)

        manual = SimpleNamespace(session=V5AnnotationSession())
        OperationsMatchMixin.apply_manual_spatial_metadata(manual, {'scale_px_per_cm': 32})
        self.assertEqual(manual.session.scale_calibration['geometry_engine_version'], UNIFORM_SCALE)
        self.assertEqual(manual.session.metadata['scale_calibration']['mean'], 32.)
        self.assertTrue(manual.session.metadata['scale_calibration']['fit_result_version'])

    def test_sync_ignores_bare_scale_and_absent_disabled_fields(self):
        fake = self.sync_engine({'scale_px_per_cm': 99, 'capture_frame': 2}, spatial_scale())
        original = calibration_to_json_value(fake.session.scale_calibration)
        with patch('ui.operations.metadata.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes), \
             patch('ui.operations.metadata.QMessageBox.critical') as failed:
            OperationsMetadataMixin.sync_markers_from_boutlist(fake)
        failed.assert_not_called()
        self.assertEqual(calibration_to_json_value(fake.session.scale_calibration), original)
        self.assertEqual([c.op for c in fake.session.commands], ['set_capture'])
        self.assertEqual(fake.session.working_info_points['review_notes'], 'keep notes')
        self.assertTrue(fake.session.working_info_points['verified_capture_pair'])
        fake.apply_loaded_camera_enable_state.assert_not_called()

    def test_sync_scalar_precision_alone_does_not_prompt_or_add_commands(self):
        fake = self.sync_engine({'scale_px_per_cm': 23.264302}, 23.2643016312)
        with patch('ui.operations.metadata.QMessageBox.question') as question:
            OperationsMetadataMixin.sync_markers_from_boutlist(fake)
        question.assert_not_called()
        self.assertEqual(fake.session.commands, [])
        self.assertEqual(fake.session.scale_px_per_cm, 23.2643016312)

    def test_sync_boolean_decimal_spelling_does_not_change_state(self):
        fake = self.sync_engine({'verified_capture_pair': '1.0'}, 20.0)
        with patch('ui.operations.metadata.QMessageBox.question') as question:
            OperationsMetadataMixin.sync_markers_from_boutlist(fake)
        question.assert_not_called()
        self.assertTrue(fake.session.working_info_points['verified_capture_pair'])
        self.assertEqual(fake.session.commands, [])

    def test_empty_sqlite_uses_its_own_metadata_in_conflict_check(self):
        path = self.root / 'empty.sqlite'
        model = spatial_scale()
        with ResultStore(path) as store:
            store.save(rows().iloc[:0], metadata_values={'scale_calibration': model, 'info_points': {'capture_frame': 2}})
        session = V5AnnotationSession()
        session.load_annotation(path)
        fake = SimpleNamespace(session=session, essential_metadata_from_mapping=OperationsMetadataMixin.essential_metadata_from_mapping)
        result = OperationsMetadataMixin.infer_unique_metadata_from_loaded_annotation(fake)
        self.assertEqual(result['scale_calibration'], model)
        self.assertEqual(result['capture_frame'], 2)

    def test_window_load_offers_choice_for_name_across_bout_and_trial_fields(self):
        path = self.root / 'name.sqlite'
        with ResultStore(path) as store:
            store.save(rows(), metadata_values={'info_points': {'bout_id': '00090071992547409931'}})
        bout = self.root / 'bouts.csv'
        bout.write_text(f'Event,annotation_file\n00090071992547409932,{path.name}\n', encoding='utf-8')
        before = bout.read_bytes()
        with window_support.SettingsRoundtripTests.window(self, self.root / 'settings.ini') as w:
            w.default_boutlist_edit.setText(str(bout))
            w._boutlist_field_mapping['trial_id'] = 'Event'
            w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
            with patch('ui.operations.file.QMessageBox.critical') as failed, \
                 patch.object(w, 'schedule_overlay_snapshot_rebuild'), patch.object(w, 'show_frame'):
                for choice, name in enumerate(('00090071992547409931', '00090071992547409932')):
                    with self.subTest(choice=choice):
                        w.load_annotation(path, auto_open_video=False)
                        failed.assert_not_called()
                        dialog = w._metadata_conflict_dialog
                        self.assertFalse(dialog.isModal())
                        dialog.findChild(QComboBox).setCurrentIndex(choice)
                        buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                        table = dialog.findChild(QTableWidget)
                        column = next(i for i in range(table.columnCount()) if table.horizontalHeaderItem(i).text() == 'Event')
                        self.assertEqual(table.item(choice, column).text(), name)
                        buttons['Confirm'].click()
                        self.assertEqual(w.unit_name_edit.text(), name)
                        self.assertEqual(w.unit_name_label.text(), 'Event:')
                        self.assertIn(name, w.windowTitle())
                        self.assertEqual(bout.read_bytes(), before)

    def test_window_load_keeps_complete_sqlite_scale_against_bare_boutlist_scale(self):
        path = self.root / 'trial1.sqlite'
        model = spatial_scale()
        with ResultStore(path) as store:
            store.save(rows(), metadata_values={'scale_calibration': model, 'scale_px_per_cm': 15})
        with window_support.SettingsRoundtripTests.window(self, self.root / 'settings.ini') as window:
            with patch('ui.operations.metadata.QMessageBox.question') as question, \
                 patch('ui.operations.file.QMessageBox.critical') as failed, \
                 patch.object(window, 'schedule_overlay_snapshot_rebuild'), patch.object(window, 'show_frame'):
                window.load_annotation(path, metadata_override={'scale_px_per_cm': '99.000000'}, auto_open_video=False)
            failed.assert_not_called()
            question.assert_not_called()
            self.assertEqual(window.session.scale_calibration['matrix_px_to_cm'], model['matrix_px_to_cm'])
            self.assertEqual(window.session.scale_px_per_cm, 15)
            self.assertEqual(window.point_scale_edit.text(), calibration_display_text(model))
            self.assertTrue(window.point_scale_edit.isReadOnly())

    def test_window_load_compares_complete_boutlist_scale_when_opened_directly(self):
        path = self.root / 'trial1.sqlite'
        original, incoming = spatial_scale(), spatial_scale(0.08)
        with ResultStore(path) as store:
            store.save(rows(), metadata_values={'scale_calibration': original, 'scale_px_per_cm': 15})
        bout = self.root / 'bouts.csv'
        with bout.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['trial_id', 'annotation_file', 'scale_calibration', 'scale_px_per_cm'])
            writer.writerow(['trial1', path.name, json.dumps(incoming), '999'])
        with window_support.SettingsRoundtripTests.window(self, self.root / 'settings.ini') as window:
            window.default_boutlist_edit.setText(str(bout))
            window._boutlist_field_mapping['scale_calibration'] = 'scale_calibration'
            with patch('ui.operations.file.QMessageBox.critical') as failed, \
                 patch.object(window, 'schedule_overlay_snapshot_rebuild'), patch.object(window, 'show_frame'):
                window.load_annotation(path, auto_open_video=False)
            failed.assert_not_called()
            self.assertIsNotNone(window._metadata_conflict_dialog)
            window._metadata_conflict_dialog.reject()
            self.assertEqual(window.session.scale_calibration['matrix_px_to_cm'], original['matrix_px_to_cm'])
            self.assertEqual(window.session.scale_px_per_cm, 15)

    def test_boutlist_metadata_defaults_do_not_dirty_legacy_files(self):
        from core.annotation_store import metadata

        inherited = self.root / 'legacy.sqlite'
        explicit = self.root / 'explicit.sqlite'
        for path, fields in ((inherited, {}), (explicit, {'frame_offset': 0, 'info_events': [],
                                                        'markers': {'check_frame': 4}})):
            with ResultStore(path) as store:
                store.save(rows(), metadata_values=fields)
        with window_support.SettingsRoundtripTests.window(self, self.root / 'settings.ini') as w, \
                patch('ui.operations.file.QMessageBox.critical') as failed:
            events = [{'type': 'Note', 'start': 2, 'end': 4}]
            w.marker_types = [*w.marker_types, {'key': 'check_frame', 'name': 'Check', 'kind': 'frame',
                                                'enabled': True, 'tip': '', 'style': {}}]
            row = {'frame_offset': 3, 'trk_fps': 50, 'analysis_start_frame': 2, 'analysis_end_frame': 6,
                   'capture_frame': 5, 'scale_px_per_cm': 12, 'nest_x_px': 42, 'nest_y_px': 24,
                   'camera_motion': '1', 'info_events': events, 'review_notes': 'From Boutlist',
                   'check_frame': '5'}
            w.load_annotation(inherited, metadata_override=row, auto_open_video=False)
            self.assertEqual(w.match_shift_spin.value(), 3)
            self.assertEqual(w.match_trk_fps_spin.value(), 50)
            self.assertEqual(w.session.working_analysis_start_frame, 2)
            self.assertEqual(w.session.working_analysis_end_frame, 6)
            self.assertEqual(w.session.working_capture_frame, 5)
            self.assertEqual(w.session.scale_px_per_cm, 12)
            self.assertEqual(w.session.scale_calibration['type'], 'uniform')
            self.assertTrue(w.session.scale_calibration['fit_result_version'])
            self.assertEqual((w.session.working_hive_x_px, w.session.working_hive_y_px), (42, 24))
            self.assertTrue(w.camera_motion_enable_check.isChecked())
            self.assertEqual(w.session.working_info_events, events)
            self.assertEqual(w.session.working_info_points['review_notes'], 'From Boutlist')
            self.assertEqual(w.session.working_info_points['markers'], {'check_frame': 5})
            self.assertFalse(w.session.dirty)
            self.assertFalse(w.pending_project_changes()[2])
            self.assertIsNone(getattr(w, '_metadata_conflict_dialog', None))
            self.assertNotIn('frame_offset', metadata(inherited))

            w.load_annotation(explicit, metadata_override=row, auto_open_video=False)
            self.assertFalse(w.session.dirty)
            self.assertEqual(w.match_shift_spin.value(), 0)
            self.assertEqual(w.session.working_info_events, [])
            self.assertEqual(w.session.working_info_points['markers'], {'check_frame': 4})
            self.assertIsNotNone(w._metadata_conflict_dialog)
            w._metadata_conflict_dialog.reject()
            w.apply_confirmed_bout_metadata({'frame_offset': 3})
            self.assertEqual(w.pending_project_changes()[2], {'frame_offset': (0, 3)})
            history, _ = w.collect_history_rows()
            details = next(item['details'] for item in history if item.get('pending') and item['op'] == 'match_metadata')
            self.assertEqual(details.count('frame_offset: 0 → 3'), 1)
            failed.assert_not_called()

    def test_conflict_preview_confirm_and_save_use_one_snapshot(self):
        from PySide6.QtTest import QTest
        from core.annotation_store import metadata

        path = self.root / 'conflict.sqlite'
        bout = self.root / 'bouts.csv'
        export = self.root / 'export.csv'
        old_camera = dict(enabled=False, anchor_count=1, keyframes={'1': [[10, 20]]}, threshold=1)
        new_camera = dict(enabled=True, anchor_count=1, keyframes={'1': [[50, 20]]}, threshold=3)
        old_events = [dict(type='old', start=1, end=2)]
        new_events = [dict(type='new', start=1, end=3)]
        with ResultStore(path) as store:
            store.save(rows(), metadata_values=dict(trk_capture_frame=85, frame_offset=-2, analysis_start_frame=1,
                review_notes='From annotation only', info_events=old_events, camera_anchor_keyframes=old_camera))
        with bout.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['annotation_file', 'trk_capture_frame', 'frame_offset', 'analysis_start_frame',
                             'batch_tag', 'info_events', 'camera_anchor_keyframes'])
            writer.writerow([path.name, 8244, 7, 1, 'From Boutlist only', json.dumps(new_events), json.dumps(new_camera)])
        with window_support.SettingsRoundtripTests.window(self, self.root / 'settings.ini') as w, \
                patch.object(w, 'schedule_recovery_snapshot'), patch.object(w, 'prompt_update_boutlist_fields') as sync, \
                patch('ui.operations.file.QMessageBox.critical') as failed, \
                patch('ui.operations.file.QMessageBox.information') as saved:
            w.default_boutlist_edit.setText(str(bout))
            w._boutlist_field_mapping.update({key: key for key in
                ('annotation_file', 'trk_capture_frame', 'frame_offset', 'info_events', 'camera_anchor_keyframes')})
            w.verify_before_save_check.setChecked(False)
            w.load_annotation(path, auto_open_video=False)
            failed.assert_not_called()
            dialog = w._metadata_conflict_dialog
            self.assertIsNotNone(dialog)
            self.assertFalse(dialog.isModal())
            choices = dialog.findChild(QComboBox)
            table = dialog.findChild(QTableWidget)
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            columns = {table.horizontalHeaderItem(i).text(): i for i in range(table.columnCount())}
            self.assertEqual([table.verticalHeaderItem(i).text() for i in range(table.rowCount())],
                             ['Annotation file', 'Boutlist'])
            capture = columns['trk_capture_frame']
            table_values = ['85', '8244']
            header = table.horizontalHeaderItem(capture)
            for item in (header, table.item(0, capture), table.item(1, capture)):
                self.assertTrue(item.font().bold())
                self.assertGreater(item.foreground().color().red(), item.foreground().color().green())
            for row in range(2):
                item = table.item(row, columns['analysis_start_frame'])
                self.assertEqual(item.text(), '1')
                self.assertFalse(item.font().bold())
            self.assertEqual(table.item(0, columns['review_notes']).text(), 'From annotation only')
            self.assertEqual(table.item(1, columns['review_notes']).text(), '—')
            self.assertEqual(table.item(0, columns['batch_tag']).text(), '—')
            self.assertEqual(table.item(1, columns['batch_tag']).text(), 'From Boutlist only')
            for choice, value in ((1, 8244), (0, 85), (1, 8244)):
                choices.setCurrentIndex(choice)
                self.assertEqual([table.item(row, capture).text() for row in range(2)], table_values)
                buttons['Preview'].click()
                self.assertTrue(dialog.isVisible())
                self.assertEqual(w.match_trk_capture_spin.value(), value)
                self.assertEqual(w.session.working_info_events, new_events if choice else old_events)
                self.assertEqual(w.camera_motion_keyframes, {1: [(50 if choice else 10, 20)]})
            w.commit_info_points({'review_notes': 'Edited outside the conflict dialog'}, note='Change notes', sync=False)
            buttons['Revert preview'].click()
            self.assertFalse(buttons['Revert preview'].isEnabled())
            self.assertEqual(w.match_trk_capture_spin.value(), 85)
            self.assertEqual(w.match_shift_spin.value(), -2)
            self.assertEqual(w.session.working_info_events, old_events)
            self.assertEqual(w.camera_motion_keyframes, {1: [(10, 20)]})
            self.assertEqual(w.session.working_info_points['review_notes'], 'Edited outside the conflict dialog')
            self.assertEqual(set(w.pending_project_changes()[2]), {'review_notes'})
            buttons['Preview'].click()
            choices.setCurrentIndex(0)
            dialog.close()
            self.assertIsNone(w._metadata_conflict_dialog)
            self.assertEqual(w.match_trk_capture_spin.value(), 8244)
            self.assertEqual(w.match_shift_spin.value(), 7)
            self.assertTrue(w.camera_motion_enable_check.isChecked())
            self.assertEqual(w.camera_motion_keyframes, {1: [(50, 20)]})
            self.assertEqual(w.camera_motion_threshold(), 3)
            self.assertEqual(w.session.working_info_events, new_events)

            def wait_saved():
                deadline = time.monotonic() + 10
                while (not saved.called or w.annotation_save_thread is not None) and time.monotonic() < deadline:
                    QTest.qWait(10)
                failed.assert_not_called()
                saved.assert_called_once()
                saved.reset_mock()

            w.save_current_annotations()
            wait_saved()
            values = metadata(path)
            self.assertEqual(values['trk_capture_frame'], 8244)
            self.assertEqual(values['frame_offset'], 7)
            self.assertEqual(values['info_events'], new_events)
            self.assertEqual(values['camera_anchor_keyframes']['keyframes'], new_camera['keyframes'])
            # Existing alignment columns remain eligible without a live Match session.
            self.assertEqual([call.args[0]['trk_capture_frame'] for call in sync.call_args_list
                              if 'trk_capture_frame' in call.args[0]], [8244])
            w.load_annotation(path, auto_open_video=False)
            self.assertIsNone(w._metadata_conflict_dialog)
            self.assertEqual(w.match_trk_capture_spin.value(), 8244)
            self.assertEqual(w.camera_motion_threshold(), 3)
            w.match_trk_capture_spin.clear()
            with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(export), 'Legacy CSV (*.csv)')):
                w.save_annotations_as()
                wait_saved()
            exported = json.loads(export.with_suffix('.metadata.json').read_text(encoding='utf-8-sig'))
            self.assertIsNone(exported['trk_capture_frame'])
            self.assertEqual(exported['info_events'], new_events)
            # The CSV sidecar carries the current HUD preference, even when
            # the SQLite save omitted display styles. Compare all motion data.
            camera = exported['camera_anchor_keyframes'].copy()
            self.assertEqual(camera.pop('hud_scale'), w.camera_motion_hud_scale())
            saved = values['camera_anchor_keyframes'].copy()
            if 'hud_scale' in saved:
                self.assertEqual(saved.pop('hud_scale'), w.camera_motion_hud_scale())
            self.assertEqual(camera, saved)

    def test_open_row_stays_selected_after_external_reorder_and_main_window_sync(self):
        path=self.root/'bouts.csv'
        path.write_text('bout_id,trial_id,origin_video_file,annotation_file,review_notes\n'
                        '001,001,first.mp4,first.sqlite,old\n002,002,second.mp4,second.sqlite,other\n',encoding='utf-8-sig')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            window.selected_boutlist_path=path.resolve()
            window.selected_boutlist_row_index=0
            window.selected_boutlist_row_snapshot=window.read_mapped_boutlist(path).iloc[0].to_dict()
            editor=BoutlistEditor(path)
            window._boutlist_editors[path.resolve()]=editor
            dialog=BoutSelectDialog(pd.DataFrame(editor.rows,columns=editor.columns),window,editor=editor)
            window.boutlist_dialog=dialog
            try:
                dialog.show();dialog.center_open_bout()
                path.write_text('bout_id,trial_id,origin_video_file,annotation_file,review_notes\n'
                                '002,002,second.mp4,second.sqlite,other\n001,001,first.mp4,first.sqlite,external\n',encoding='utf-8-sig')
                dialog.check_external_changes()
                self.assertEqual(window.selected_boutlist_row_index,1)
                self.assertEqual(dialog.source_row(dialog.table.currentRow()),1)
                row=dialog.table.currentRow()
                self.assertTrue(dialog.table.selectionModel().isRowSelected(row))
                self.assertEqual(dialog.table.item(row,4).foreground().color().getRgb()[:3],(165,70,45))
                self.assertIsNone(dialog.table.item(row,0).data(Qt.ItemDataRole.ForegroundRole))
                update_boutlist_cells_preserve_text(path,1,{'annotation_file':'new.sqlite'})
                window.refresh_boutlist_editor(path,trusted=True)
                row=dialog.table.currentRow()
                self.assertEqual(dialog.source_row(row),1)
                self.assertEqual(dialog.table.item(row,3).text(),'new.sqlite')
                self.assertEqual(editor.origins[(1,'annotation_file')],'internal')
                self.assertTrue(dialog.table.selectionModel().isRowSelected(row))
            finally:
                dialog.close();dialog.deleteLater()

    def test_open_bout_brings_main_window_forward_including_current_row(self):
        path=self.root/'bouts.csv'
        path.write_text('bout_id,origin_video_file,annotation_file\n001,,\n002,,\n',encoding='utf-8-sig')
        with window_support.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            window.selected_boutlist_path=path.resolve()
            window.selected_boutlist_row_index=0
            window.selected_boutlist_row_snapshot=window.read_mapped_boutlist(path).iloc[0].to_dict()
            editor=BoutlistEditor(path)
            dialog=BoutSelectDialog(pd.DataFrame(editor.rows,columns=editor.columns),window,editor=editor)
            dialog.openRequested.connect(lambda:window.open_selected_bout(dialog))
            try:
                dialog.show()
                with patch.object(window,'raise_') as raised,patch.object(window,'activateWindow') as activated, \
                        patch.object(window,'confirm_save_if_dirty',return_value=True) as confirm:
                    dialog.accept_row(0)
                    raised.assert_called_once();activated.assert_called_once();confirm.assert_not_called()
                    raised.reset_mock();activated.reset_mock()
                    read=window.read_mapped_boutlist
                    def read_after_activation(path):
                        raised.assert_called_once();activated.assert_called_once()
                        return read(path)
                    with patch.object(window,'read_mapped_boutlist',side_effect=read_after_activation):
                        dialog.accept_row(1)
                    raised.assert_called_once();activated.assert_called_once();confirm.assert_called_once()
                self.assertEqual(window.selected_boutlist_row_index,1)
                self.assertTrue(dialog.isVisible())
            finally:
                dialog.close();dialog.deleteLater()

    def test_precision_only_sync_to_boutlist_does_not_write_user_csv(self):
        path = self.root / 'bouts.csv'
        path.write_text('trial_id,scale_px_per_cm\ntrial1,23.2643016312\n', encoding='utf-8-sig')
        with window_support.SettingsRoundtripTests.window(self, self.root / 'settings.ini') as window:
            window.default_boutlist_edit.setText(str(path))
            window.locate_or_choose_current_boutlist_row = lambda table: 0
            with patch.object(window, 'confirm_boutlist_update') as question, \
                 patch('ui.operations.file.update_boutlist_cells_preserve_text') as write:
                window.prompt_update_boutlist_fields({'scale_px_per_cm': 23.264302}, reason='test')
            question.assert_not_called()
            write.assert_not_called()
