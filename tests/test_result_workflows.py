import copy
import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd
from detection.detection_artifacts import create_run_directory, final_result_csvs, matching_results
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
        self.session.load_csv(self.csv)

    def tearDown(self):
        self.temp.cleanup()

    def test_range_export_inclusive_keeps_memory_and_frame_numbers(self):
        before = self.session.working_df.copy(deep=True)
        worker = CsvSaveWorker(copy.copy(self.session), self.root / 'trimmed.csv', [], '{"start_frame":2}', '[]', '', {}, frame_range=(2, 3))
        errors = []
        worker.failed.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        exported = pd.read_csv(self.root / 'trimmed.csv')
        self.assertEqual(exported.frame.tolist(), [2, 3])
        self.assertNotIn('import_source_csv', exported.columns)
        pd.testing.assert_frame_equal(self.session.working_df, before)

    def test_empty_range_does_not_create_output(self):
        output = self.root / 'empty.csv'
        worker = CsvSaveWorker(copy.copy(self.session), output, [], '{}', '[]', '', {}, frame_range=(10, 20))
        errors = []
        worker.failed.connect(errors.append)
        worker.run()
        self.assertTrue(errors)
        self.assertFalse(output.exists())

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

    def test_run_name_unique_and_nested_results_exclude_partial(self):
        video = self.root / 'test.mp4'
        first = create_run_directory(self.root / 'csv', video)
        second = create_run_directory(self.root / 'csv', video)
        self.assertNotEqual(first, second)
        self.assertTrue(first.name.startswith('test_detections_'))
        final = first / (first.name + '.csv')
        final.write_bytes(self.csv.read_bytes())
        (first / (first.name + '.partial.csv')).write_bytes(self.csv.read_bytes())
        (first / (first.name + '.final.tmp.csv')).write_bytes(self.csv.read_bytes())
        final.with_suffix('.metadata.json').write_text(json.dumps({'video': str(video), 'state': 'complete'}))
        self.assertEqual(final_result_csvs(first), [final])
        self.assertEqual(matching_results(video, [self.root / 'csv', self.root / 'csv']), [final])
        final.with_suffix('.metadata.json').write_text(json.dumps({'video': str(video), 'state': 'running'}))
        self.assertEqual(final_result_csvs(first), [])
