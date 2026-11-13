from pathlib import Path
import contextlib
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from core.annotation_store import (ResultStore, SaveRevisionConflict, load_annotations,
                                   metadata, read_commands, read_history,
                                   reader, read_save_revision)


def rows(count=3):
    return pd.DataFrame([dict(frame=i+1, track_id=1, x=float(i+11), y=20.,
                              confidence=95., label=f'row {i}', _review_uid=f'row:{i}')
                         for i in range(count)])


class AnnotationDeltaStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'review.sqlite'

    def test_case_conflicting_extra_columns_fail_clearly_and_roll_back(self):
        with ResultStore(self.path) as store:
            store.save(rows())
            changed = rows(1).assign(Frame=50)
            with self.assertRaisesRegex(ValueError, 'unique ignoring case'):
                store.save_delta(changed, expected_revision=1)
            self.assertEqual(store.revision, 1)
            self.assertNotIn('Frame', [r[1] for r in store.db.execute('PRAGMA table_info(reviewed_detections)')])
        self.assertEqual(len(load_annotations(self.path)[0]), 3)

    def test_sparse_update_delete_insert_preserves_rows_columns_order_and_audit(self):
        original = rows()
        original['extra'] = ['a', 'b', 'c']
        with ResultStore(self.path) as store:
            self.assertEqual(store.save(original), dict(added=3, modified=0, deleted=0))
            original_orders = dict(store.db.execute('SELECT _review_uid,_row_order FROM reviewed_detections'))
            changed = pd.DataFrame([{'_review_uid': 'row:1', 'x': 100.},
                                    {'_review_uid': 'added', 'x': 50.}])
            result = store.save_delta(changed, deleted_uids=['row:0'], expected_revision=1)
            self.assertEqual(result, dict(added=1, modified=1, deleted=1, revision=2))
            orders = dict(store.db.execute('SELECT _review_uid,_row_order FROM reviewed_detections'))
            self.assertEqual(orders['row:1'], original_orders['row:1'])
            self.assertEqual(orders['row:2'], original_orders['row:2'])
            self.assertEqual(orders['added'], 3)
            edits = store.db.execute('SELECT operation,before_json,after_json FROM manual_edits ORDER BY edit_id').fetchall()
            before_delete = json.loads(next(before for operation, before, _ in edits if operation == 'delete'))
            self.assertEqual(before_delete, dict(original.iloc[0]))
        loaded, meta = load_annotations(self.path)
        loaded = loaded.set_index('_review_uid')
        self.assertEqual(loaded.loc['row:1', 'x'], 100.)
        self.assertEqual(loaded.loc['row:1', 'label'], 'row 1')
        self.assertEqual(loaded.loc['row:2', 'extra'], 'c')
        self.assertTrue(pd.isna(loaded.loc['added', 'extra']))
        self.assertEqual(meta['columns'], list(original.columns))

    def test_ordinary_single_row_save_only_selects_and_hashes_that_uid(self):
        import hashlib
        with ResultStore(self.path) as store:
            store.save(rows(10000))
            statements = []
            store.db.set_trace_callback(statements.append)
            with patch('core.annotation_store.hashlib.sha256', wraps=hashlib.sha256) as digest:
                result = store.save_delta(pd.DataFrame([{'_review_uid': 'row:4321', 'x': 500.}]))
            store.db.set_trace_callback(None)
            self.assertEqual(result['modified'], 1)
            self.assertEqual(digest.call_count, 2)
            row_reads = [sql for sql in statements if sql.startswith('SELECT ') and 'FROM reviewed_detections' in sql]
            self.assertEqual(len(row_reads), 1)
            self.assertIn("WHERE _review_uid='row:4321'", row_reads[0])
            self.assertFalse(any('incoming' in sql for sql in statements))
            self.assertFalse(any(sql.startswith('DELETE FROM reviewed_detections') for sql in statements))
            plan = store.db.execute('EXPLAIN QUERY PLAN SELECT x FROM reviewed_detections WHERE _review_uid=?', ('row:4321',)).fetchone()
            self.assertIn('SEARCH', plan[3])
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM reviewed_detections').fetchone()[0], 10000)

    def test_metadata_only_and_noop_revisions_are_correct(self):
        with ResultStore(self.path) as store:
            store.save(rows(), metadata_values={'info_events': []})
            before = store.db.total_changes
            self.assertEqual(store.save_delta(pd.DataFrame([{'_review_uid': 'row:1', 'x': 12.}])),
                             dict(added=0, modified=0, deleted=0, revision=1))
            self.assertEqual(store.db.total_changes, before)
            self.assertEqual(store.save_delta(pd.DataFrame(), deleted_uids=['missing']),
                             dict(added=0, modified=0, deleted=0, revision=1))
            result = store.save_delta(pd.DataFrame(), metadata_values={
                'info_points': {'note': '中文'}, 'info_events': [{'type': 'capture', 'start': 2}],
                'save_revision': -100}, history=[{'op': 'events'}],
                commands=[{'op': 'events', 'params': {'frame': 2}}], expected_revision=1)
            self.assertEqual(result, dict(added=0, modified=0, deleted=0, revision=2))
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0], 0)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM save_transactions').fetchone()[0], 2)
            self.assertEqual(store.save(rows(), metadata_values={'save_revision': 1}),
                             dict(added=0, modified=0, deleted=0))
            self.assertEqual(store.revision, 2)
        self.assertEqual(read_save_revision(self.path), 2)
        self.assertEqual(metadata(self.path)['info_points'], {'note': '中文'})
        self.assertEqual(read_history(self.path), [{'op': 'events'}])
        self.assertEqual(read_commands(self.path), [{'op': 'events', 'params': {'frame': 2}}])

    def test_conflict_rejects_delta_and_full_snapshot_before_any_changes(self):
        with ResultStore(self.path) as store:
            store.save(rows())
            store.save_delta(pd.DataFrame([{'_review_uid': 'row:1', 'x': 90.}]), expected_revision=1)
            for method in ('save', 'save_delta'):
                with self.subTest(method=method):
                    before = store.db.total_changes
                    stale = rows(); stale['new_column'] = 'must not appear'
                    with self.assertRaisesRegex(SaveRevisionConflict, 'found 2'):
                        getattr(store, method)(stale, metadata_values={'state': 'stale'}, expected_revision=1)
                    self.assertEqual(store.db.total_changes, before)
                    self.assertNotIn('new_column', [item[1] for item in store.db.execute('PRAGMA table_info(reviewed_detections)')])
            self.assertEqual(store.revision, 2)
        self.assertEqual(load_annotations(self.path)[0].set_index('_review_uid').loc['row:1', 'x'], 90.)

    def test_failed_delta_rolls_back_rows_schema_metadata_commands_audit_and_revision(self):
        with ResultStore(self.path) as store:
            store.save(rows(), metadata_values={'state': 'complete'}, history=[{'op': 'before'}],
                       commands=[{'op': 'before', 'params': {}}])
            store.db.executescript("CREATE TRIGGER reject_history BEFORE UPDATE ON history_commands BEGIN SELECT RAISE(ABORT,'command failure'); END;")
            changed = pd.DataFrame([{'_review_uid': 'row:1', 'x': 90., 'new_column': {'a': 1}}])
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'command failure'):
                store.save_delta(changed, deleted_uids=['row:0'], metadata_values={'state': 'failed'},
                                 history=[{'op': 'after'}], commands=[{'op': 'after', 'params': {}}])
            self.assertEqual(store.revision, 1)
            self.assertNotIn('new_column', [item[1] for item in store.db.execute('PRAGMA table_info(reviewed_detections)')])
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0], 0)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM save_transactions').fetchone()[0], 1)
        self.assertEqual(load_annotations(self.path)[0]['x'].tolist(), [11., 12., 13.])
        self.assertEqual(metadata(self.path)['state'], 'complete')
        self.assertEqual(read_history(self.path), [{'op': 'before'}])
        self.assertEqual(read_commands(self.path), [{'op': 'before', 'params': {}}])

    def test_sparse_json_promotion_unknown_columns_and_legacy_upgrade(self):
        original = rows(); original['extra'] = ['null', '001', '[4]']
        with ResultStore(self.path) as store:
            store.save(original)
            store.save_delta(pd.DataFrame([{'_review_uid': 'row:1', 'extra': {'a': 1}, 'new_extra': [2, 3]}]),
                             metadata_values={'columns': ['wrong'], 'json_columns': []})
        loaded, meta = load_annotations(self.path)
        self.assertEqual(loaded['extra'].tolist(), ['null', {'a': 1}, '[4]'])
        self.assertEqual(loaded['new_extra'].iloc[1], [2, 3])
        self.assertEqual(meta['columns'], list(original.columns)+['new_extra'])
        with ResultStore(self.path) as store:
            self.assertEqual(store.save(loaded), dict(added=0, modified=0, deleted=0))
        # Legacy versions did not encode plain text cells in mixed JSON columns.
        with ResultStore(self.path) as store:
            with store.db:
                store.db.execute("DELETE FROM metadata WHERE key='json_value_columns'")
                store.db.execute('UPDATE reviewed_detections SET extra=? WHERE _review_uid=?', ('ordinary text', 'row:0'))
            store.save_delta(pd.DataFrame([{'_review_uid': 'row:2', 'x': 80.}]))
        loaded, _ = load_annotations(self.path)
        self.assertEqual(loaded['extra'].iloc[:2].tolist(), ['ordinary text', {'a': 1}])

    def test_compact_binding_metadata_roundtrips_without_row_column(self):
        original = rows()
        original['manual_binding_ignored_ranges'] = ['{"manual":[[1,2]]}', '', '']
        with ResultStore(self.path) as store:
            store.save(original)
            store.save_delta(pd.DataFrame(), metadata_values={'manual_binding_ignored_ranges': {'manual': [[2, 3]]}})
            names = [item[1] for item in store.db.execute('PRAGMA table_info(reviewed_detections)')]
            self.assertNotIn('manual_binding_ignored_ranges', names)
        loaded, meta = load_annotations(self.path)
        self.assertEqual(meta['manual_binding_ignored_ranges'], {'manual': [[2, 3]]})
        self.assertEqual(json.loads(loaded['manual_binding_ignored_ranges'].iloc[0]), meta['manual_binding_ignored_ranges'])
        self.assertEqual(loaded['manual_binding_ignored_ranges'].iloc[1:].tolist(), ['', ''])

    def test_reader_remains_on_one_snapshot_across_commit(self):
        with ResultStore(self.path) as store:
            store.save(rows(), metadata_values={'state': 'before'})
            with reader(self.path) as old:
                self.assertTrue(old.in_transaction)
                self.assertEqual(old.execute("SELECT x FROM reviewed_detections WHERE _review_uid='row:1'").fetchone()[0], 12.)
                store.save_delta(pd.DataFrame([{'_review_uid': 'row:1', 'x': 99.}]), metadata_values={'state': 'after'})
                self.assertEqual(json.loads(old.execute("SELECT value FROM metadata WHERE key='state'").fetchone()[0]), 'before')
                self.assertEqual(old.execute("SELECT x FROM reviewed_detections WHERE _review_uid='row:1'").fetchone()[0], 12.)
        self.assertEqual(metadata(self.path)['state'], 'after')

    def test_shared_provenance_and_sparse_audit_keep_logical_rows(self):
        original = rows(4)
        original['source_annotation_path'] = ['source-a.csv', 'source-a.csv', 'source-b.sqlite', '']
        with ResultStore(self.path) as store:
            store.save(original)
            self.assertEqual(store.db.execute(
                'SELECT source_annotation_path FROM reviewed_detections ORDER BY _row_order'
            ).fetchall(), [(None,), (None,), ('source-b.sqlite',), ('',)])
            store.save_delta(pd.DataFrame([{'_review_uid': 'row:0', 'x': 77.}]))
            before, after = store.db.execute(
                "SELECT before_json,after_json FROM manual_edits WHERE operation='update'"
            ).fetchone()
            self.assertEqual(json.loads(before), {'frame': 1, 'track_id': 1, 'x': 11})
            self.assertEqual(json.loads(after), {'frame': 1, 'track_id': 1, 'x': 77})
        loaded, meta = load_annotations(self.path)
        self.assertEqual(loaded['source_annotation_path'].tolist(), original['source_annotation_path'].tolist())
        self.assertEqual(meta['import_sources'], {'source-a.csv': 2, 'source-b.sqlite': 1})
        with ResultStore(self.path) as store:
            self.assertEqual(store.save(loaded), dict(added=0, modified=0, deleted=0))

    def test_source_counts_follow_sparse_insert_update_delete_without_rescanning(self):
        original = rows()
        original['source_annotation_path'] = ['source-a.csv', 'source-a.csv', 'source-b.sqlite']
        with ResultStore(self.path) as store:
            store.save(original, metadata_values={'import_sources': {'source-a.csv': 2, 'source-b.sqlite': 1}})
            statements = []
            store.db.set_trace_callback(statements.append)
            result = store.save_delta(pd.DataFrame([
                {'_review_uid': 'row:0', 'source_annotation_path': 'source-c.sqlite'},
                {'_review_uid': 'added', 'source_annotation_path': 'source-b.sqlite'},
            ]), deleted_uids=['row:2'], metadata_values={'import_sources': {'stale.csv': 999}})
            store.db.set_trace_callback(None)
            self.assertEqual(result, dict(added=1, modified=1, deleted=1, revision=2))
            self.assertFalse(any('GROUP BY' in sql for sql in statements))
            self.assertEqual(metadata(self.path)['import_sources'],
                             {'source-a.csv': 1, 'source-b.sqlite': 1, 'source-c.sqlite': 1})
            store.save_delta(pd.DataFrame(), deleted_uids=['row:0'])
            self.assertEqual(metadata(self.path)['import_sources'], {'source-a.csv': 1, 'source-b.sqlite': 1})
            revision = store.revision
            store.save_delta(pd.DataFrame(), metadata_values={'import_sources': {'wrong': 100}})
            self.assertEqual(store.revision, revision)

    def test_source_counts_initialize_once_when_missing_and_rollback_with_rows(self):
        original = rows(); original['source_annotation_path'] = ['a.csv', 'a.csv', 'b.csv']
        with ResultStore(self.path) as store:
            store.save(original)
            statements = []
            store.db.set_trace_callback(statements.append)
            store.save_delta(pd.DataFrame([{'_review_uid': 'row:0', 'source_annotation_path': 'b.csv'}]))
            self.assertEqual(sum('GROUP BY source_annotation_path' in sql for sql in statements), 1)
            statements.clear()
            store.save_delta(pd.DataFrame())
            store.db.set_trace_callback(None)
            self.assertFalse(any('GROUP BY' in sql for sql in statements))
            self.assertEqual(metadata(self.path)['import_sources'], {'a.csv': 1, 'b.csv': 2})
            revision = store.revision
            store.db.executescript("CREATE TRIGGER reject_source_counts BEFORE UPDATE ON metadata WHEN NEW.key='import_sources' BEGIN SELECT RAISE(ABORT,'source count failure'); END;")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'source count failure'):
                store.save_delta(pd.DataFrame(), deleted_uids=['row:1'])
            self.assertEqual(store.revision, revision)
            self.assertEqual(metadata(self.path)['import_sources'], {'a.csv': 1, 'b.csv': 2})
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM reviewed_detections WHERE _review_uid='row:1'").fetchone()[0], 1)

    def test_invalid_sparse_uids_and_update_delete_overlap_are_rejected(self):
        with ResultStore(self.path) as store:
            store.save(rows())
            cases = [(pd.DataFrame([{'x': 10}]), ()),
                     (pd.DataFrame([{'_review_uid': '', 'x': 10}]), ()),
                     (pd.DataFrame([{'_review_uid': 'row:1', 'x': 10}]), ['row:1'])]
            for frame, deleted in cases:
                with self.subTest(frame=frame):
                    with self.assertRaises(ValueError): store.save_delta(frame, deleted_uids=deleted)
                    self.assertEqual(store.revision, 1)


if __name__ == '__main__':
    unittest.main()
