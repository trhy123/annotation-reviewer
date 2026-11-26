"""Exercise raw replay, result persistence, review saving and GUI routing together."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from core.annotation_store import load_annotations, metadata, read_history, read_commands
from core.reviewer_core import V5AnnotationSession
from workers.annotation_save import AnnotationSaveWorker
import test_inference_cache_pipeline as fixtures
import test_settings_roundtrip


class ResultWorkflowTests(unittest.TestCase):
    def test_actual_inference_and_batch_entry_write_one_self_contained_project(self):
        from inference.raw_inference_cache import RawCacheReader
        fixture=fixtures.CachePipelineTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        result=fixture.root/'project.sqlite'
        analyzer=fixture.analyzer();self.addCleanup(analyzer.close)
        with contextlib.redirect_stdout(io.StringIO()):
            original,_,_=fixtures.engine.process_video_to_project(analyzer,str(fixture.video),result,show_progress=False,yolo_batch_size=3)
        self.assertEqual(list(fixture.root.glob('*.sqlite')),[result])
        self.assertEqual(list(fixture.root.glob('*_edit_log.txt')),[])
        with contextlib.closing(RawCacheReader(result)) as raw:
            self.assertEqual(len(list(raw.frames())),12)
        with contextlib.redirect_stdout(io.StringIO()):
            replayed,_,_=fixture.analyzer(False).process_video(str(fixture.video),replay_cache=result,show_progress=False,diagnostic_callback=lambda event:None)
        pd.testing.assert_frame_equal(pd.DataFrame(original),pd.DataFrame(replayed),check_exact=True)
        session=V5AnnotationSession();session.load_annotation(result)
        from core.reviewer_core import EditCommand
        uid=session.working_df['_review_uid'].iloc[0]
        track_id=int(session.working_df['track_id'].iloc[0])
        session.add_command(EditCommand('update_box',dict(track_id=track_id,uid=uid,box=dict(x=55,y=55,w=12,h=16))))
        copy=fixture.root/'saved.sqlite';session.save_edited_as(copy)
        result.unlink()
        with contextlib.closing(RawCacheReader(copy)) as raw:self.assertEqual(len(list(raw.frames())),12)
        self.assertEqual(read_commands(copy)[0]['params']['box']['x'],55)
        self.assertEqual(load_annotations(copy)[0].loc[lambda d:d['_review_uid'].eq(uid),'x'].iloc[0],55)

    def test_actual_replay_and_review_worker_roundtrip(self):
        from inference.inference_worker import run_once
        fixture=fixtures.CachePipelineTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        with contextlib.redirect_stdout(io.StringIO()):fixture.run_capture()
        args=argparse.Namespace(video=fixture.video,model=Path('unused.pt'),output_dir=fixture.root/'results',
            mode='replay',raw_cache=fixture.cache,preset='Default',postprocess_config=None,preview_end=0,
            scale=None,motion_max_dim=480,reid='0',control_file='',progress_interval=0.5,emit_progress_rows=True,
            decode_backend='opencv',ffmpeg_path='ffmpeg',ffprobe_path='ffprobe',ffmpeg_hwaccel='none',
            ffmpeg_video_codec='auto',ffmpeg_threads=0,yolo_batch_size=1,batch_wait=0.35,predict_workers=1,pipeline='track_batch')
        with patch('inference.inference_worker.collect_provenance',return_value={}),patch('inference.inference_worker.emit'),contextlib.redirect_stdout(io.StringIO()):
            result=run_once(args,'cpu',False)
        data,meta=load_annotations(result)
        self.assertEqual(meta['state'],'complete');self.assertEqual(meta['video'],str(fixture.video.resolve()))
        observed=data.loc[data.detected.eq(1)]
        self.assertTrue(observed.raw_det_index.ge(0).all())
        self.assertEqual(list(result.parent.glob('*.metadata.json')),[])
        with contextlib.redirect_stdout(io.StringIO()):
            expected,_,_=fixture.analyzer(False).process_video(str(fixture.video),replay_cache=fixture.cache,show_progress=False)
        expected=fixtures.engine._csv_dataframe(expected).reset_index(drop=True)
        pd.testing.assert_frame_equal(data[expected.columns].reset_index(drop=True),expected,check_dtype=False)
        session=V5AnnotationSession();session.boutlist_path=fixture.root/'missing.csv';session.load_annotation(result)
        session.working_df.loc[session.working_df.index[0],'x']=32.5
        worker=AnnotationSaveWorker(session,result,[dict(op='update_box',details='Move target')],
            json.dumps(dict(capture_frame=8,review_notes='checked')),json.dumps([dict(type='capture',start=8,end=8)]),
            '',dict(enabled=False,keyframes_text='{}'))
        failures=[];finished=[];worker.failed.connect(failures.append);worker.finished.connect(finished.append)
        worker.run();self.assertEqual(failures,[]);self.assertEqual(len(finished),1)
        loaded=V5AnnotationSession();loaded.boutlist_path=fixture.root/'missing.csv';loaded.load_annotation(result)
        self.assertEqual(loaded.working_capture_frame,8)
        self.assertEqual(loaded.working_info_points['review_notes'],'checked')
        self.assertEqual(loaded.working_info_events,[dict(type='capture',start=8,end=8)])
        self.assertEqual(read_history(result)[0]['op'],'update_box')
        self.assertAlmostEqual(loaded.working_df['x'].iloc[0],32.5)
        self.assertEqual(list(result.parent.glob('*_edit_log.txt')),[])


class ResultRoutingTests(unittest.TestCase):
    setUpClass=classmethod(test_settings_roundtrip.SettingsRoundtripTests.setUpClass.__func__)
    window=test_settings_roundtrip.SettingsRoundtripTests.window
    def test_file_source_is_not_confused_with_embedded_raw_of_same_project(self):
        from core.annotation_store import ResultStore
        from core.annotation_import import tag_loaded_sources
        from test_annotation_store import rows
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QMessageBox
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            result=Path(folder)/'annotations.sqlite'
            with ResultStore(result) as store:store.save(rows())
            w.session.load_annotation(result);tag_loaded_sources(w.session,result)
            w.inference_ui.raw_cache=result
            w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
            w.update_file_panel()
            self.assertEqual(w.file_annotation_combo.count(),1)
            self.assertFalse(w.file_annotation_combo.currentData(Qt.ItemDataRole.UserRole+1))
            with patch.object(w.inference_ui,'choose_cache') as choose,patch('ui.operations.file.get_open_file_name',return_value=('','')) as dialog:
                w.select_annotation_source();choose.assert_not_called();dialog.assert_called_once()
            with patch.object(w.inference_ui,'clear_cache') as detach,patch.object(w,'confirm_and_apply',return_value=True) as apply,patch('ui.operations.file.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
                w.close_selected_annotation_source();detach.assert_not_called();apply.assert_called_once()
                self.assertEqual(len(apply.call_args.args[0].params['remove_uids']),3)

    def test_file_select_can_cancel_append_and_replace_with_incoming_history(self):
        from core.annotation_store import ResultStore
        from test_annotation_store import rows
        from ui.widgets import QMessageBox

        with tempfile.TemporaryDirectory() as folder, self.window(Path(folder)/'settings.ini') as w:
            first = Path(folder)/'first.sqlite'
            second = Path(folder)/'second.sqlite'
            for path, x, details in ((first, 20, 'First history'), (second, 80, 'Second history')):
                with ResultStore(path) as store:
                    store.save(rows().assign(x=x), history=[dict(op='update_box', details=details)])
            w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)

            def choose(dialog):
                roles = {dialog.buttonRole(button): button for button in dialog.buttons()}
                self.assertIn(QMessageBox.ButtonRole.AcceptRole, roles)
                self.assertIn(QMessageBox.ButtonRole.DestructiveRole, roles)
                roles[choice].click()
                return dialog.result()

            with patch.object(w, 'auto_open_annotation_video', return_value=''), \
                 patch.object(w, 'find_bout_metadata_for_annotation', return_value={}), \
                 patch.object(QMessageBox, 'critical', side_effect=AssertionError('load failed')):
                w.load_annotation(first)
                with patch('ui.operations.file.get_open_file_name', return_value=(str(second), '')), \
                     patch.object(QMessageBox, 'exec', new=choose):
                    choice = QMessageBox.ButtonRole.RejectRole
                    w.file_annotation_select_btn.click()
                    self.assertEqual(w.session.annotation_path, first)
                    self.assertEqual(len(w.session.working_df), 3)
                    choice = QMessageBox.ButtonRole.AcceptRole
                    w.file_annotation_select_btn.click()
                    self.assertEqual(w.session.annotation_path, first)
                    self.assertEqual(len(w.session.working_df), 6)
                    self.assertEqual(w.file_annotation_combo.count(), 2)
                    self.assertEqual(w.prior_history_entries[0]['details'], 'First history')
                    choice = QMessageBox.ButtonRole.DestructiveRole
                    with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No) as confirm:
                        w.file_annotation_select_btn.click()
                        confirm.assert_called_once()
            self.assertEqual(w.session.annotation_path, second)
            self.assertEqual(w.session.working_df['x'].tolist(), [80, 80, 80])
            self.assertEqual(w.file_annotation_combo.count(), 1)
            self.assertEqual([row['details'] for row in w.prior_history_entries], ['Second history'])
            self.assertEqual(w.history_table.rowCount(), 1)

    def test_result_database_is_loaded_and_raw_cache_is_mounted(self):
        from core.annotation_store import ResultStore
        from test_annotation_store import rows
        with tempfile.TemporaryDirectory() as folder,self.window(Path(folder)/'settings.ini') as w:
            result=Path(folder)/'annotations.sqlite'
            with ResultStore(result) as store:store.save(rows())
            with patch.object(w,'load_annotation') as load,patch.object(w.inference_ui,'mount_cache') as mount:
                w.import_annotation_dialog(result);load.assert_called_once_with(result);mount.assert_not_called()
                raw=Path(folder)/'raw.sqlite';raw.touch()
                w.import_annotation_dialog(raw);mount.assert_called_once_with(raw)
