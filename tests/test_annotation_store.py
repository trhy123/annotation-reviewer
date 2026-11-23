from pathlib import Path
import contextlib
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from core.annotation_store import ResultStore, load_annotations, metadata, read_history, read_commands, is_result_database, COMPACT_COLUMNS
from detection.raw_detection_cache import RawCacheWriter, RawCacheReader, read_metadata
from core.reviewer_core import AnnotationSession, EditCommand


def rows():
    return pd.DataFrame([dict(frame=f,track_id=1,**{'class':'bee'},detected=1,confidence=95.0,
                              x=10+f,y=20,w=5,h=6,_review_uid=f'orig:{f}') for f in (1,2,3)])


class AnnotationStoreTests(unittest.TestCase):
    def test_undo_archive_reuses_unchanged_rows_and_is_bound_to_save_revision(self):
        from core.undo_archive import SESSION_FIELDS, STACKS

        original = pd.concat([rows().iloc[:1]] * 4000, ignore_index=True)
        original['frame'] = range(1, len(original)+1)
        original['_review_uid'] = [f'orig:{i}' for i in original.index]
        original['x'] = original['frame'] * 1.125
        edited = original.drop(index=32).reset_index(drop=True)
        edited.loc[64, 'x'] = 90.5
        session = AnnotationSession(self.root/'missing.csv')
        state = {
            **{name: [] for name in STACKS},
            'base_df': original, 'working_df': edited,
            'session_fields': {name: getattr(session, name) for name in SESSION_FIELDS},
            'commands': [EditCommand('delete', {'track_id': 1, 'ranges': [(33, 33)]})],
            'redo_commands': [], 'prior_count': 0, 'history_sequence': 0,
            'manual_history_entries': [], 'manual_state': None, 'camera_state': None,
        }
        with ResultStore(self.path) as store:
            store.save(edited, undo_state=state)
        durable, meta = load_annotations(self.path, read_undo=True)
        restored = meta['_undo_state']
        pd.testing.assert_frame_equal(restored['base_df'], original)
        pd.testing.assert_frame_equal(restored['working_df'], edited)
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            size, revision = db.execute('SELECT length(payload),revision FROM history_undo').fetchone()
            self.assertLess(size, 3000)
            self.assertEqual(revision, meta['save_revision'])
            db.execute("UPDATE metadata SET value=? WHERE key='save_revision'", (str(revision+1),))
        rows_after, meta_after = load_annotations(self.path, read_undo=True)
        pd.testing.assert_frame_equal(rows_after, durable)
        self.assertNotIn('_undo_state', meta_after)
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE history_undo SET revision=?,payload=x'00'", (revision+1,))
        self.assertNotIn('_undo_state', load_annotations(self.path, read_undo=True)[1])

    def test_compact_save_preserves_results_metadata_and_raw_but_removes_history_and_space(self):
        self.raw_cache_path=self.raw_cache()
        with ResultStore(self.path) as store:
            store.save(rows(),raw_cache=self.raw_cache_path,metadata_values={'info_points':{'review_notes':'keep'},
                'info_events':[{'type':'capture','start':2,'end':3}]},history=[{'details':'x'*2_000_000}],
                commands=[{'op':'test','params':{'large':'x'*2_000_000}}])
            store.save(rows().assign(x=55))
        before=self.path.stat().st_size
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(self.path)
        expected=session.working_df.drop(columns=['_source_row_index',*COMPACT_COLUMNS],errors='ignore').copy()
        snapshot,_=session.prepare_save(self.path,compact=True)
        self.assertEqual(snapshot.save_mode,'full')
        self.assertEqual(snapshot.command_records,[])
        snapshot.save_edited_as(self.path,history_entries=[],copy_working=False)
        actual,meta=load_annotations(self.path)
        pd.testing.assert_frame_equal(actual[expected.columns],expected,check_dtype=False)
        self.assertEqual(meta['info_points']['review_notes'],'keep')
        self.assertEqual(meta['info_events'],[{'type':'capture','start':2,'end':3}])
        self.assertEqual(read_history(self.path),[]);self.assertEqual(read_commands(self.path),[])
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            for table in ('manual_edits','save_transactions'):
                self.assertEqual(db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM raw_detections').fetchone()[0],3)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(db.execute('PRAGMA freelist_count').fetchone()[0],0)
        self.assertLess(self.path.stat().st_size,before//10)

    def test_normal_save_can_keep_summary_without_copying_unused_command_payloads(self):
        archive = [{'op':'unused', 'params':{'large':'x'*100_000}}]
        with ResultStore(self.path) as store:
            store.save(rows(), history=[{'op':'review'}], commands=archive)
        session = AnnotationSession(self.root/'missing.csv')
        with patch('core.annotation_store.read_commands', side_effect=AssertionError('unused archive read')):
            session.load_annotation(self.path, read_command_archive=False)
        self.assertEqual(session.persisted_history, [{'op':'review'}])
        self.assertEqual(session.persisted_commands, [])
        summary=[{'op':'review','details':'keep this summary'}]
        snapshot,_=session.prepare_save(self.path,history_entries=summary,retain_commands=False)
        self.assertEqual(snapshot.command_records,[])
        snapshot.save_edited_as(self.path,history_entries=summary,copy_working=False)
        self.assertEqual(read_history(self.path),summary)
        self.assertEqual(read_commands(self.path),[])

    def test_unchanged_saves_do_not_add_audit_rows_or_grow_the_database(self):
        with ResultStore(self.path) as store:store.save(rows(),history=[{'op':'review'}],commands=[])
        before=self.path.stat().st_size
        with ResultStore(self.path) as store:
            revision=store.revision
            for _ in range(20):store.save(rows(),history=[{'op':'review'}],commands=[])
            self.assertEqual(store.revision,revision)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM save_transactions').fetchone()[0],1)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0],0)
        self.assertEqual(self.path.stat().st_size,before)

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.path=self.root/'video_detections.sqlite'

    def raw_cache(self):
        path = self.root / 'video.raw.sqlite'
        writer = RawCacheWriter(path, {'total_frames': 3, 'provenance': {'hash': 'abc'}})
        for frame in (1, 2, 3):
            writer.add_frame(frame, {'xywh': [[frame + .1234, 20.9876, 5, 6]], 'id': [1], 'cls': [0], 'conf': [.923456]})
        writer.finish(); writer.close()
        return path

    def test_materialized_roundtrip_and_compact_metadata(self):
        frame=rows();frame['info_points']=['{"review_notes":"中文","capture_frame":2}','','']
        frame['custom_text']=['001','',None];frame['custom_json']=[{'a':1},None,{'a':2}]
        with ResultStore(self.path) as store:
            store.save(frame,metadata_values=dict(info_events=[dict(type='capture',start=2,end=2)],
                        video='video.mp4',scale_calibration={'type':'scalar','value':10}),
                       history=[dict(op='tracking_session',details='Add 3 points')])
        data,meta=load_annotations(self.path)
        self.assertEqual(data['_review_uid'].tolist(),frame['_review_uid'].tolist())
        self.assertEqual(data['custom_text'].iloc[:2].tolist(),['001',''])
        self.assertTrue(pd.isna(data['custom_text'].iloc[2]))
        self.assertEqual(data['custom_json'].iloc[0],{'a':1})
        self.assertEqual(meta['info_points']['review_notes'],'中文')
        self.assertEqual(read_history(self.path)[0]['op'],'tracking_session')
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            names=[r[1] for r in db.execute('PRAGMA table_info(reviewed_detections)')]
            self.assertNotIn('info_points',names)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0],1)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_save_is_incremental_and_tracks_each_delta(self):
        initial=rows()
        with ResultStore(self.path) as store:
            store.save(initial)
            self.assertEqual(store.save(initial),dict(added=0,modified=0,deleted=0))
            changed=initial.iloc[1:].copy();changed.loc[changed.index[0],'x']=100
            changed=pd.concat([changed,pd.DataFrame([dict(initial.iloc[0],_review_uid='new:4',frame=4)])],ignore_index=True)
            self.assertEqual(store.save(changed),dict(added=1,modified=1,deleted=1))
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0],3)
            ops={r[0] for r in store.db.execute('SELECT operation FROM manual_edits')}
            self.assertEqual(ops,{'insert','update','delete'})
            before=store.db.total_changes
            store.save(changed)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM save_transactions').fetchone()[0],2)
            # Temporary staging inserts are expected; no persistent working rows change.
            self.assertLessEqual(store.db.total_changes-before,len(changed)+2)

    def test_full_save_does_not_audit_source_backfill_as_an_edit(self):
        initial = rows()
        source = str(self.path)
        changed = initial.assign(source_annotation_path=source)
        changed.loc[1, 'x'] = 100
        changed.loc[2, 'source_annotation_path'] = 'imported.sqlite'
        with ResultStore(self.path) as store:
            store.save(initial)
            store.save(changed, metadata_values={'source_annotation': source})
            edits = store.db.execute('SELECT row_uid,operation FROM manual_edits ORDER BY row_uid').fetchall()
        self.assertEqual(edits, [('orig:2', 'update'), ('orig:3', 'update')])
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved['source_annotation_path'].tolist(), [source, source, 'imported.sqlite'])
        self.assertEqual(saved.loc[1, 'x'], 100)

    def test_mixed_json_column_preserves_text_scalars_and_structures(self):
        values = [{'a': 1}, [2, 3], 'ordinary text', 'null', '001', '[4]', '', 7, True, None]
        frame = pd.concat([rows().iloc[:1]] * len(values), ignore_index=True)
        frame['_review_uid'] = [f'mixed:{i}' for i in range(len(values))]
        frame['extra'] = pd.Series(values, dtype=object)
        with ResultStore(self.path) as store: store.save(frame)
        data, _ = load_annotations(self.path)
        self.assertEqual(data['extra'].iloc[:-1].tolist(), values[:-1])
        self.assertTrue(pd.isna(data['extra'].iloc[-1]))
        with ResultStore(self.path) as store:
            self.assertEqual(store.save(data), dict(added=0, modified=0, deleted=0))

    def test_json_column_append_preserves_earlier_plain_text(self):
        frame = rows(); frame['extra'] = ['null', {'a': 1}, '[4]']
        with ResultStore(self.path) as store:
            for i in range(len(frame)):
                store.save(frame.iloc[i:i+1], replace=False, audit=False)
        self.assertEqual(load_annotations(self.path)[0]['extra'].tolist(), frame['extra'].tolist())

    def test_legacy_mixed_json_column_can_reopen_and_upgrade(self):
        frame = rows(); frame['extra'] = [{'a': 1}, 'ordinary text', None]
        with ResultStore(self.path) as store:
            store.save(frame)
            with store.db:
                store.db.execute("DELETE FROM metadata WHERE key='json_value_columns'")
                store.db.execute('UPDATE reviewed_detections SET extra=? WHERE _review_uid=?',
                                 ('ordinary text', 'orig:2'))
        data, _ = load_annotations(self.path)
        self.assertEqual(data['extra'].iloc[:2].tolist(), frame['extra'].iloc[:2].tolist())
        self.assertTrue(pd.isna(data['extra'].iloc[2]))
        with ResultStore(self.path) as store: store.save(data)
        reloaded = load_annotations(self.path)[0]
        self.assertEqual(reloaded['extra'].iloc[:2].tolist(), frame['extra'].iloc[:2].tolist())
        self.assertTrue(pd.isna(reloaded['extra'].iloc[2]))

    def test_metadata_only_edit_has_a_save_transaction(self):
        with ResultStore(self.path) as store:
            store.save(rows(),metadata_values={'info_events':[]})
            store.save(rows(),metadata_values={'info_events':[{'type':'capture','start':2,'end':2}]})
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM save_transactions').fetchone()[0],2)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0],0)

    def test_failure_rolls_back_rows_metadata_history_and_schema(self):
        with ResultStore(self.path) as store:
            store.save(rows(),metadata_values={'state':'complete'},history=[{'op':'first'}])
            store.db.executescript("CREATE TRIGGER fail_update BEFORE UPDATE ON reviewed_detections BEGIN SELECT RAISE(ABORT,'disk failure'); END;")
            changed=rows();changed['x']=99;changed['new_column']='x'
            with self.assertRaisesRegex(sqlite3.IntegrityError,'disk failure'):
                store.save(changed,metadata_values={'state':'failed'},history=[{'op':'other'}])
            self.assertNotIn('new_column',[r[1] for r in store.db.execute('PRAGMA table_info(reviewed_detections)')])
        data,meta=load_annotations(self.path)
        self.assertEqual(data['x'].tolist(),[11,12,13])
        self.assertEqual(meta['state'],'complete')
        self.assertEqual(read_history(self.path),[{'op':'first'}])

    def test_readers_see_committed_snapshot_and_embedded_raw_survives_source_removal(self):
        raw=self.raw_cache()
        with ResultStore(self.path) as store:
            store.save(rows(),raw_cache=raw,raw_metadata=read_metadata(raw))
            with contextlib.closing(sqlite3.connect(self.path)) as read:
                store.db.execute('BEGIN IMMEDIATE');store.db.execute('DELETE FROM reviewed_detections')
                self.assertEqual(read.execute('SELECT COUNT(*) FROM reviewed_detections').fetchone()[0],3)
                store.db.rollback()
            store.save(rows(),raw_cache=raw,raw_metadata=read_metadata(raw))
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM raw_detections').fetchone()[0],3)
        raw.unlink()
        with contextlib.closing(RawCacheReader(self.path)) as replay:
            frames = list(replay.frames())
        self.assertEqual(len(frames),3)
        self.assertEqual(frames[0][1]['conf'],[.923456])
        self.assertEqual(metadata(self.path)['raw_cache'],str(self.path.resolve()))
        self.assertEqual(list(self.root.glob('*.metadata.json')), [])

    def test_empty_rows_metadata_and_uid_validation(self):
        with ResultStore(self.path) as store:
            store.save(rows().iloc[:0],metadata_values=dict(info_points={'capture_frame':3},info_events=[]))
            bad=rows();bad['_review_uid']='duplicate'
            with self.assertRaises(ValueError):store.save(bad)
        data,meta=load_annotations(self.path)
        self.assertTrue(data.empty);self.assertEqual(meta['info_points']['capture_frame'],3)
        self.assertTrue(is_result_database(self.path))

    def test_invalid_raw_source_rolls_back_result_changes(self):
        raw=self.root/'raw.sqlite';raw.write_bytes(b'invalid')
        with ResultStore(self.path) as store:
            store.save(rows())
            changed=rows();changed['x']=90
            with self.assertRaises(sqlite3.DatabaseError): store.save(changed,raw_cache=raw)
        self.assertEqual(load_annotations(self.path)[0]['x'].tolist(),[11,12,13])

    def test_cannot_overwrite_raw_cache(self):
        with contextlib.closing(sqlite3.connect(self.path)) as db:db.execute('CREATE TABLE raw_detections(frame INTEGER)')
        with self.assertRaises(ValueError):ResultStore(self.path)
        with contextlib.closing(sqlite3.connect(self.path)) as db:self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='reviewed_detections'").fetchone())

    def test_reloaded_numeric_values_and_reordered_columns_are_noop(self):
        with ResultStore(self.path) as store:store.save(rows())
        data,_=load_annotations(self.path)
        data=data[list(reversed(data.columns))]
        with ResultStore(self.path) as store:
            self.assertEqual(store.save(data),dict(added=0,modified=0,deleted=0))

    def test_initial_empty_schema_uses_numeric_frame_and_coordinates(self):
        frame=rows();frame['frame']=[1,10,2]
        with ResultStore(self.path) as store:
            store.save(pd.DataFrame(columns=frame.columns), audit=False)
            store.save(frame, replace=False, audit=False)
            types = store.db.execute('SELECT typeof(frame),typeof(x) FROM reviewed_detections').fetchall()
            self.assertEqual(types,[('integer','real')]*3)
            values = [v[0] for v in store.db.execute('SELECT frame FROM reviewed_detections ORDER BY frame')]
            self.assertEqual(values,[1,2,10])

    def test_append_batches_and_final_reconciliation(self):
        with ResultStore(self.path) as store:
            store.save(rows().iloc[:0],audit=False)
            store.save(rows().iloc[:2],replace=False,audit=False)
            store.save(rows().iloc[2:],replace=False,audit=False)
            store.save(rows().iloc[:1],kind='postprocess_finalize',audit=False)
        data,_=load_annotations(self.path)
        self.assertEqual(len(data),1)

    def test_session_load_save_and_edit_algorithms_use_same_uid(self):
        with ResultStore(self.path) as store:store.save(rows())
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(self.path)
        uid=session.working_df['_review_uid'].iloc[0]
        session.add_command(EditCommand('update_box',dict(uid=uid,box=dict(x=55,y=22,w=5,h=6))))
        result=session.save_edited_as(self.path)
        self.assertEqual(result,(self.path,None,None))
        loaded=AnnotationSession(self.root/'missing.csv');loaded.load_annotation(self.path)
        self.assertEqual(loaded.working_df['_review_uid'].iloc[0],uid)
        self.assertEqual(loaded.working_df['x'].iloc[0],55)
        self.assertEqual(len(read_history(self.path)),1)
        self.assertEqual(list(self.root.glob('*_edit_log.txt')),[])

    def test_save_as_preserves_video_and_raw_identity_without_open_video(self):
        raw=self.raw_cache()
        with ResultStore(self.path) as store:
            store.save(rows(),metadata_values={'video':str(self.root/'video.mp4')},
                       raw_cache=raw,raw_metadata=read_metadata(raw))
        source_id=metadata(self.path)['raw_source_id']
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(self.path)
        destination=self.root/'nested'/'review.sqlite';session.save_edited_as(destination)
        saved=metadata(destination)
        self.assertEqual(saved['video'],str(self.root/'video.mp4'))
        self.assertEqual(saved['raw_source_id'],source_id)
        self.assertEqual(saved['raw_cache'],str(destination.resolve()))
        raw.unlink();self.path.unlink()
        relocated=self.root/'moved.sqlite';destination.rename(relocated)
        with contextlib.closing(RawCacheReader(relocated)) as replay: self.assertEqual(len(list(replay.frames())),3)
        self.assertEqual(metadata(relocated)['raw_cache'],str(relocated.resolve()))

    def test_commands_and_row_audit_survive_reopen_edit_and_save_as(self):
        import numpy as np
        with ResultStore(self.path) as store:store.save(rows())
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(self.path)
        uid=session.working_df['_review_uid'].iloc[0]
        session.add_command(EditCommand('update_box',dict(uid=uid,box=dict(x=55,y=22,w=5,h=6))))
        session.save_edited_as(self.path)
        command=read_commands(self.path)[0]
        self.assertEqual(command['params']['box']['x'],55)
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            prior_edits=db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0]
        session.load_annotation(self.path)
        session.add_command(EditCommand('update_box',dict(uid=uid,box=dict(x=66,y=22,w=5,h=6))))
        target=self.root/'copy.sqlite';session.save_edited_as(target)
        self.assertEqual([c['params']['box']['x'] for c in read_commands(target)],[55,66])
        with contextlib.closing(sqlite3.connect(target)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0],prior_edits+1)
        payload={'op':'binding_delta','params':{'snapshot':rows(), 'anchors':{1: [(1,2), None]}, 'array':np.array([1.,np.nan])}}
        with ResultStore(target) as store:store.save(rows(),commands=[payload])
        restored=read_commands(target)[0]['params']
        pd.testing.assert_frame_equal(restored['snapshot'],rows())
        self.assertEqual(restored['anchors'],{1:[(1,2),None]})
        np.testing.assert_equal(restored['array'],payload['params']['array'])

    def test_legacy_csv_video_info_and_sidecar_move_inside_database(self):
        source=self.root/'old.csv';frame=rows().drop(columns='_review_uid')
        frame['info_video']=['{"fps":30,"frames":100,"size":[640,480]}','','']
        frame.to_csv(source,index=False)
        source.with_suffix('.metadata.json').write_text(json.dumps({'video':str(self.root/'video.mp4'),'postprocess_config':{'preset':'custom'}}))
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(source)
        session.save_edited_as(self.path)
        saved=metadata(self.path)
        self.assertEqual(saved['info_video']['total_frames'],100)
        self.assertEqual(saved['info_video']['width'],640)
        self.assertEqual(saved['postprocess_config'],{'preset':'custom'})
        self.assertFalse(self.path.with_suffix('.metadata.json').exists())

    def test_legacy_csv_import_then_sqlite(self):
        source=self.root/'old.csv';rows().drop(columns='_review_uid').to_csv(source,index=False)
        session=AnnotationSession(self.root/'missing.csv');session.load_annotation(source)
        session.save_edited_as(self.path)
        loaded=AnnotationSession(self.root/'missing.csv');loaded.load_annotation(self.path)
        self.assertEqual(len(loaded.working_df),3)

    def test_save_as_inherits_latest_audit_without_reopening(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                source = self.root / ('source.csv' if legacy else 'source.sqlite')
                if legacy: rows().drop(columns='_review_uid').to_csv(source, index=False)
                else:
                    with ResultStore(source) as store: store.save(rows())
                session = AnnotationSession(self.root/'missing.csv'); session.load_annotation(source)
                uid = session.working_df['_review_uid'].iloc[0]
                saved = self.root/f'saved-{legacy}.sqlite'
                for x in (55, 66):
                    session.add_command(EditCommand('update_box', dict(uid=uid, box=dict(x=x, y=22, w=5, h=6))))
                    session.save_edited_as(saved)
                with contextlib.closing(sqlite3.connect(saved)) as original:
                    prior = original.execute('SELECT transaction_id,row_uid,operation,before_json,after_json FROM manual_edits ORDER BY edit_id').fetchall()
                    transactions = original.execute('SELECT * FROM save_transactions ORDER BY rowid').fetchall()
                target = self.root/f'copy-{legacy}.sqlite'; session.save_edited_as(target)
                with contextlib.closing(sqlite3.connect(target)) as copied:
                    self.assertEqual(copied.execute('SELECT transaction_id,row_uid,operation,before_json,after_json FROM manual_edits ORDER BY edit_id').fetchall(), prior)
                    self.assertEqual(copied.execute('SELECT * FROM save_transactions ORDER BY rowid').fetchall()[:len(transactions)], transactions)
                self.assertEqual([c['params']['box']['x'] for c in read_commands(target)], [55, 66])
                session.load_annotation(source)
                self.assertEqual(session.last_saved_path, source if not legacy else None)


if __name__=='__main__':unittest.main()
