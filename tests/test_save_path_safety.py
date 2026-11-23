import contextlib
import json
import sqlite3
import tempfile
import unittest

from core.annotation_store import (ResultStore, annotation_writer, load_annotations,
                                   empty_result_shell, resolve_raw_source, metadata)
from core.reviewer_core import AnnotationSession, EditCommand
from detection.raw_detection_cache import RawCacheReader, read_metadata
from workers.annotation_save import SaveCancelled, SaveGate
import test_annotation_store as fixtures


class SavePathSafetyTests(unittest.TestCase):
    setUp = fixtures.AnnotationStoreTests.setUp
    raw_cache = fixtures.AnnotationStoreTests.raw_cache

    def test_moved_legacy_raw_cache_is_embedded_from_csv_directory(self):
        raw = self.raw_cache()
        csv = self.root/'video.csv'
        fixtures.rows().to_csv(csv,index=False)
        csv.with_suffix('.metadata.json').write_text(json.dumps(dict(
            raw_cache=str(self.root/'old-location'/raw.name), raw_metadata=read_metadata(raw))))
        session = AnnotationSession(self.root/'missing.csv')
        session.load_annotation(csv)
        session.save_edited_as(self.path)
        self.assertEqual(len(load_annotations(self.path)[0]),3)
        raw.unlink()
        with contextlib.closing(RawCacheReader(self.path)) as reader:
            self.assertEqual(len(list(reader.frames())),3)
        self.assertEqual(metadata(self.path)['raw_cache'],str(self.path.resolve()))
        uid = str(session.working_df.iloc[0]['_review_uid'])
        session.add_command(EditCommand('update_box',dict(uid=uid,box=dict(x=65,y=20,w=5,h=6))))
        session.save_edited_as(self.path)
        self.assertEqual(load_annotations(self.path)[0].x.iloc[0],65)

    def test_missing_raw_does_not_create_empty_database_or_mark_session_saved(self):
        csv = self.root/'video.csv'
        fixtures.rows().to_csv(csv,index=False)
        session = AnnotationSession(self.root/'missing.csv')
        session.load_annotation(csv)
        session.metadata['raw_cache'] = str(self.root/'missing.raw.sqlite')
        session.dirty = True
        with self.assertRaisesRegex(FileNotFoundError,'raw detection cache'):
            session.save_edited_as(self.path)
        self.assertFalse(self.path.exists())
        self.assertTrue(session.dirty)
        self.assertIsNone(session.last_saved_path)

    def test_new_project_serialization_failure_leaves_no_output_and_can_retry(self):
        csv = self.root/'video.csv'
        fixtures.rows().to_csv(csv,index=False)
        session = AnnotationSession(self.root/'missing.csv')
        session.load_annotation(csv)
        session.command_records = [dict(params=object())]
        with self.assertRaisesRegex(TypeError,'Unsupported command'):
            session.save_edited_as(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.root.glob('.*.sqlite*')),[])
        session.command_records = []
        session.save_edited_as(self.path)
        self.assertEqual(len(load_annotations(self.path)[0]),3)

    def test_failed_initialization_shell_is_reported_and_can_be_safely_replaced(self):
        with ResultStore(self.path):
            pass
        self.assertTrue(empty_result_shell(self.path))
        with self.assertRaisesRegex(ValueError,'no committed annotation table'):
            load_annotations(self.path)
        csv = self.root/'video.csv'
        fixtures.rows().to_csv(csv,index=False)
        session = AnnotationSession(self.root/'missing.csv')
        session.load_annotation(csv)
        session.save_edited_as(self.path)
        self.assertFalse(empty_result_shell(self.path))
        self.assertEqual(len(load_annotations(self.path)[0]),3)

    def test_cancel_before_writing_leaves_destination_untouched(self):
        for existing in (False, True):
            if existing:
                with ResultStore(self.path, finalize=True) as store:
                    store.save(fixtures.rows())
            original = self.path.read_bytes() if existing else None
            gate = SaveGate()
            self.assertTrue(gate.cancel())
            with self.assertRaises(SaveCancelled):
                with annotation_writer(self.path, progress=lambda stage: gate.start_writing()):
                    self.fail('Writer opened after cancellation')
            self.assertEqual(self.path.read_bytes() if self.path.exists() else None, original)

    def test_new_save_does_not_overwrite_a_file_created_by_another_process(self):
        def create_destination(stage):
            self.assertEqual(stage, 'write')
            self.path.write_bytes(b'other process')

        with self.assertRaisesRegex(ValueError, 'appeared'):
            with annotation_writer(self.path, allow_existing=False, progress=create_destination):
                self.fail('Unexpected destination was opened for writing')
        self.assertEqual(self.path.read_bytes(), b'other process')

    def test_explicit_replacement_copies_source_raw_and_drops_destination_data(self):
        raw=self.raw_cache()
        source=self.root/'source.sqlite'
        with ResultStore(source,finalize=True) as store:
            store.save(fixtures.rows(),raw_cache=raw)
        with ResultStore(self.path,finalize=True) as store:
            store.save(fixtures.rows().assign(frame=99),metadata_values={'obsolete':'old destination'})
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(source)
        with self.assertRaisesRegex(ValueError,'already exists'):
            session.save_edited_as(self.path)
        session.save_edited_as(self.path,replace_existing=True)
        self.assertEqual(load_annotations(self.path)[0].frame.tolist(),[1,2,3])
        self.assertNotIn('obsolete',metadata(self.path))
        with contextlib.closing(RawCacheReader(self.path)) as reader:
            self.assertEqual(len(list(reader.frames())),3)
        session.save_edited_as(self.path,replace_existing=True)
        self.assertEqual(load_annotations(self.path)[0].frame.tolist(),[1,2,3])

    def test_failed_explicit_replacement_rolls_back_destination(self):
        with ResultStore(self.path, finalize=True) as store:
            store.save(fixtures.rows())

        def fail_at_commit(stage):
            if stage == 'commit':
                raise RuntimeError('could not commit')

        with self.assertRaisesRegex(RuntimeError, 'could not commit'):
            with annotation_writer(self.path, replace_existing=True) as store:
                store.save(fixtures.rows().assign(x=99), progress=fail_at_commit)
        self.assertEqual(load_annotations(self.path)[0].x.tolist(), [11, 12, 13])
        self.assertFalse(list(self.root.glob('.ar-save-*')))

    def test_direct_write_reports_commit_and_cannot_be_cancelled(self):
        with ResultStore(self.path, finalize=True) as store:
            store.save(fixtures.rows())
        gate = SaveGate()
        seen = []

        def report(stage):
            seen.append(stage)
            if stage == 'write':
                gate.start_writing()
            elif stage == 'commit':
                self.assertFalse(gate.cancel())
                self.assertEqual(load_annotations(self.path)[0].x.tolist(), [11, 12, 13])

        with annotation_writer(self.path, replace_existing=True, progress=report) as store:
            store.save(fixtures.rows().assign(x=99), progress=report)
        self.assertEqual(seen, ['write', 'commit', 'finish'])
        self.assertEqual(load_annotations(self.path)[0].x.tolist(), [99, 99, 99])

    def test_relocated_raw_with_different_provenance_is_rejected(self):
        raw = self.raw_cache()
        expected = read_metadata(raw)
        expected['provenance'] = {'hash':'different'}
        with self.assertRaisesRegex(ValueError,'does not match'):
            resolve_raw_source(self.root/'missing'/raw.name,self.root/'video.csv',expected=expected)
        with ResultStore(self.path) as store:
            with self.assertRaisesRegex(ValueError,'does not match'):
                store.save(fixtures.rows(),raw_cache=raw,raw_metadata=expected)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM reviewed_detections').fetchone()[0],0)

    def test_malformed_column_metadata_never_produces_invalid_sql(self):
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
            for columns in ([], ['missing'], 'frame', [None]):
                with store.db:
                    store.set_metadata({'columns':columns})
                with self.assertRaisesRegex(ValueError,'column metadata is incomplete'):
                    load_annotations(self.path)

    def test_invalid_schema_initialization_closes_connection_without_modifying_file(self):
        from core.annotation_store import APPLICATION_ID, SCHEMA_VERSION
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE reviewed_detections(_review_uid TEXT)')
            db.execute(f'PRAGMA application_id={APPLICATION_ID}')
            db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
            db.commit()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError,'schema is incomplete'):
            ResultStore(self.path)
        self.assertEqual(self.path.read_bytes(),before)
        self.path.unlink()
        self.assertFalse(self.path.exists())


if __name__ == '__main__':
    unittest.main()
