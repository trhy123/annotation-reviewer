import contextlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.annotation_store import (ResultStore, annotation_writer, load_annotations,
                                   empty_result_shell, resolve_raw_source, metadata)
from core.reviewer_core import AnnotationSession, EditCommand
from detection.raw_detection_cache import RawCacheReader, read_metadata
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
        session.load_csv(csv)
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
        session.load_csv(csv)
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
        session.load_csv(csv)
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
        session.load_csv(csv)
        session.save_edited_as(self.path)
        self.assertFalse(empty_result_shell(self.path))
        self.assertEqual(len(load_annotations(self.path)[0]),3)

    def test_failed_publish_does_not_leave_reservation_or_lose_existing_project(self):
        publisher = 'os.rename' if os.name == 'nt' else 'os.link'
        with patch('core.annotation_store.'+publisher,side_effect=PermissionError('sharing violation')):
            with self.assertRaises(PermissionError):
                with annotation_writer(self.path) as store:
                    store.save(fixtures.rows())
        self.assertFalse(self.path.exists())
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
        with self.assertRaises(TypeError):
            with annotation_writer(self.path) as store:
                store.save(fixtures.rows().assign(x=99),commands=[object()])
        self.assertEqual(load_annotations(self.path)[0].x.tolist(),[11,12,13])

    def test_publication_does_not_overwrite_a_file_created_by_another_process(self):
        with self.assertRaises(FileExistsError):
            with annotation_writer(self.path) as store:
                store.save(fixtures.rows())
                self.path.write_bytes(b'other process')
        self.assertEqual(self.path.read_bytes(),b'other process')

    def test_explicit_replacement_copies_source_raw_and_drops_destination_data(self):
        raw=self.raw_cache()
        source=self.root/'source.sqlite'
        with ResultStore(source,finalize=True) as store:
            store.save(fixtures.rows(),raw_cache=raw)
        with ResultStore(self.path,finalize=True) as store:
            store.save(fixtures.rows().assign(frame=99),metadata_values={'obsolete':'old destination'})
        session=AnnotationSession(self.root/'missing.csv');session.load_csv(source)
        with self.assertRaisesRegex(ValueError,'already exists'):
            session.save_edited_as(self.path)
        session.save_edited_as(self.path,replace_existing=True)
        self.assertEqual(load_annotations(self.path)[0].frame.tolist(),[1,2,3])
        self.assertNotIn('obsolete',metadata(self.path))
        with contextlib.closing(RawCacheReader(self.path)) as reader:
            self.assertEqual(len(list(reader.frames())),3)
        session.save_edited_as(self.path,replace_existing=True)
        self.assertEqual(load_annotations(self.path)[0].frame.tolist(),[1,2,3])

    def test_failed_explicit_replacement_keeps_destination_and_no_temporary_files(self):
        self.path.write_bytes(b'existing destination')
        with self.assertRaises(TypeError):
            with annotation_writer(self.path,replace_existing=True) as store:
                store.save(fixtures.rows(),commands=[object()])
        self.assertEqual(self.path.read_bytes(),b'existing destination')
        self.assertFalse(list(self.root.glob('.ar-save-*')))

    def test_replacement_does_not_ignore_new_destination_wal_writes(self):
        self.path.write_bytes(b'existing destination')
        with self.assertRaisesRegex(ValueError,'destination changed'):
            with annotation_writer(self.path,replace_existing=True) as store:
                store.save(fixtures.rows())
                Path(str(self.path)+'-wal').write_bytes(b'concurrent write')
        self.assertEqual(self.path.read_bytes(),b'existing destination')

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
