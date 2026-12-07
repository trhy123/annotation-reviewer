import copy
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history
from inference.inference_artifacts import create_run_directory, final_result_files, matching_results
from core.annotation_import import tag_loaded_sources, source_entries, remove_source_command, csv_append_command
from core.reviewer_core import V5AnnotationSession
from workers.csv_save import CsvSaveWorker


class ResultWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.csv = self.root / 'source.csv'
        self.csv.write_text('frame,track_id,class,x,y,w,h,confidence,detected\n1,1,bee,10,10,8,8,90,1\n2,1,bee,11,10,8,8,90,1\n3,1,bee,12,10,8,8,90,1\n', encoding='utf-8')
        self.session = V5AnnotationSession()
        self.session.load_annotation(self.csv)

    def tearDown(self):
        self.temp.cleanup()

    def test_range_export_inclusive_keeps_memory_and_frame_numbers(self):
        before = self.session.working_df.copy(deep=True)
        worker = CsvSaveWorker(copy.copy(self.session), self.root / 'trimmed.sqlite', [], '{"start_frame":2}', '[]', '', {}, frame_range=(2, 3))
        errors = []
        worker.failed.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        exported = load_annotations(self.root / 'trimmed.sqlite')[0]
        self.assertEqual(exported.frame.tolist(), [2, 3])
        self.assertNotIn('import_source_csv', exported.columns)
        pd.testing.assert_frame_equal(self.session.working_df, before)

    def test_empty_range_does_not_create_output(self):
        output = self.root / 'empty.sqlite'
        worker = CsvSaveWorker(copy.copy(self.session), output, [], '{}', '[]', '', {}, frame_range=(10, 20))
        errors = []
        worker.failed.connect(errors.append)
        worker.run()
        self.assertTrue(errors)
        self.assertFalse(output.exists())

    def test_segment_worker_rejects_latest_full_save_path(self):
        output = self.root/'full.sqlite'
        self.session.save_edited_as(output)
        before = load_annotations(output)[0]
        from workers.annotation_save import AnnotationSaveWorker

        for worker_type in (CsvSaveWorker, AnnotationSaveWorker):
            with self.subTest(worker=worker_type.__name__):
                worker = worker_type(copy.copy(self.session), output.with_suffix(''), [], '{}', '[]', '', {},
                                     frame_range=(2, 2), replace_existing=True)
                errors = []
                worker.failed.connect(errors.append)
                worker.run()
                self.assertTrue(errors)
                pd.testing.assert_frame_equal(load_annotations(output)[0], before)

    def test_segment_dialog_protects_loaded_and_last_saved_paths(self):
        from ui.operations.file import OperationsFileMixin
        output = self.root/'full.sqlite'
        self.session.save_edited_as(output)
        fake = SimpleNamespace(session=self.session, last_annotation_save_path=output, annotation_save_thread=None,
            defer_until_picture_index=lambda name: False, finish_tracking=lambda: True,
            show_review_verification_dialog=lambda **_options: True, save_target_only=True,
            verify_before_save_check=SimpleNamespace(isChecked=lambda: True),
            settings=SimpleNamespace(value=lambda key, default=None: 'true' if key=='save_csv/target_only' else default),
            clean_annotation_save_stem=lambda: 'source', prepare_save_raw_source=lambda path: {})
        class SaveReached(Exception): pass
        def reached(*args): raise SaveReached()
        fake.remember_dir = reached
        loaded = self.root/'loaded.sqlite'
        for target in (loaded, output, self.root/'segment.sqlite'):
            with self.subTest(target=target), patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(target), '')), patch('ui.operations.file.QMessageBox.warning') as warning:
                fake.session.annotation_path = loaded if target == loaded else self.csv
                if target.name == 'segment.sqlite':
                    with self.assertRaises(SaveReached): OperationsFileMixin.save_annotations_as(fake)
                    warning.assert_not_called()
                else:
                    OperationsFileMixin.save_annotations_as(fake)
                    warning.assert_called_once()
        self.session.annotation_path = self.csv

        with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=('', '')) as choose, \
             patch('ui.operations.file.QMessageBox.warning') as warning:
            OperationsFileMixin.save_current_annotations(fake)
        choose.assert_called_once()
        warning.assert_not_called()

    def test_source_close_preserves_other_sources_and_is_undoable(self):
        tag_loaded_sources(self.session, self.csv)
        second = self.root / 'second.csv'
        second.write_bytes(self.csv.read_bytes())
        command, _ = csv_append_command(second, self.session.working_df)
        self.session.add_command(command)
        self.assertEqual(len(source_entries(self.session.working_df)), 2)
        self.session.add_command(remove_source_command(self.session.working_df, str(self.csv.resolve())))
        self.assertEqual(set(self.session.working_df.track_id), {2})
        self.session.undo()
        self.assertEqual(set(self.session.working_df.track_id), {1, 2})
        self.assertTrue(self.csv.exists())

    def test_import_sources_survive_save_reopen_and_source_delete(self):
        tag_loaded_sources(self.session, self.csv)
        second = self.root / 'second.csv'
        second.write_bytes(self.csv.read_bytes())
        command, _ = csv_append_command(second, self.session.working_df)
        self.session.add_command(command)
        output = self.root / 'combined.sqlite'
        self.session.save_edited_as(output)
        reopened = V5AnnotationSession()
        reopened.load_annotation(output)
        tag_loaded_sources(reopened, output)
        self.assertEqual(dict(source_entries(reopened.working_df)), {str(output.resolve()): 6})
        self.assertEqual(set(reopened.working_df.source_annotation_path), {str(self.csv.resolve()), str(second.resolve())})
        command, _ = csv_append_command(second, reopened.working_df)
        reopened.add_command(command)
        reopened.add_command(remove_source_command(reopened.working_df, str(output.resolve())))
        snapshot, token = reopened.prepare_save(output)
        self.assertEqual(snapshot.save_mode, 'delta')
        snapshot.save_edited_as(output, copy_working=False)
        reopened.mark_saved(token, snapshot.saved_store_revision, output)
        self.assertEqual(project_metadata(output)['import_sources'], {str(second.resolve()): 3})
        self.assertEqual(len(load_annotations(output)[0]), 3)

    def test_run_name_unique_and_nested_results_exclude_partial(self):
        video = self.root / 'test.mp4'
        first = create_run_directory(self.root / 'csv', video)
        second = create_run_directory(self.root / 'csv', video)
        self.assertNotEqual(first, second)
        self.assertTrue(first.name.startswith('test_inference_'))
        final = first / (first.name + '.csv')
        final.write_bytes(self.csv.read_bytes())
        (first / (first.name + '.partial.csv')).write_bytes(self.csv.read_bytes())
        (first / (first.name + '.final.tmp.csv')).write_bytes(self.csv.read_bytes())
        final.with_suffix('.metadata.json').write_text(json.dumps({'video': str(video), 'state': 'complete'}))
        self.assertEqual(final_result_files(first), [final])
        self.assertEqual(matching_results(video, [self.root / 'csv', self.root / 'csv']), [final])
        final.with_suffix('.metadata.json').write_text(json.dumps({'video': str(video), 'state': 'running'}))
        self.assertEqual(final_result_files(first), [])
