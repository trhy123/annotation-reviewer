"""Appending a project must not silently link its rows to another raw input."""
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from core.annotation_import import csv_append_command, tag_loaded_sources, source_entries
from core.annotation_store import ResultStore, metadata
from core.reviewer_core import AnnotationSession
from detection.raw_detection_cache import RawCacheWriter, read_metadata
from matching.manual_binding_model import ManualBindingModel


class SqliteProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def project(self, name, x, raw=None):
        if raw is None:
            raw = self.root / f'{name}.raw.sqlite'
            writer = RawCacheWriter(raw, {'total_frames': 1})
            writer.add_frame(1, {'xywh': [[x, 20, 5, 6]], 'id': [1], 'cls': [0], 'conf': [.9]})
            writer.finish()
            writer.close()
        frame = pd.DataFrame([dict(frame=1, track_id=1, raw_track_id=1, raw_det_index=0,
                                   **{'class': 'bee'}, detected=1, confidence=90,
                                   x=x, y=20, w=5, h=6, _review_uid=f'{name}:1')])
        path = self.root / f'{name}.sqlite'
        with ResultStore(path) as store:
            store.save(frame, raw_cache=raw, raw_metadata=read_metadata(raw))
        return path, raw

    def test_append_different_raw_source_is_rejected_without_mutating_current_rows(self):
        first, _ = self.project('first', 10)
        other, _ = self.project('other', 20)
        session = AnnotationSession(); session.load_annotation(first)
        before = session.working_df.copy(deep=True)
        with self.assertRaisesRegex(ValueError, 'different raw detection source'):
            csv_append_command(other, session.working_df,
                               raw_source_id=session.metadata['raw_source_id'])
        pd.testing.assert_frame_equal(session.working_df, before)

    def test_append_raw_project_to_legacy_session_is_rejected(self):
        other, _ = self.project('other', 20)
        legacy = self.root / 'legacy.csv'
        legacy.write_text('frame,track_id,class,x,y,w,h,confidence,detected\n'
                          '1,1,bee,10,20,5,6,90,1\n', encoding='utf-8')
        session = AnnotationSession(); session.load_annotation(legacy)
        with self.assertRaisesRegex(ValueError, 'Open each database separately'):
            csv_append_command(other, session.working_df)

    def test_same_raw_source_is_allowed_with_attrs_or_explicit_identity(self):
        first, raw = self.project('first', 10)
        other, _ = self.project('other', 20, raw=raw)
        session = AnnotationSession(); session.load_annotation(first)
        for use_explicit in (False, True):
            with self.subTest(use_explicit=use_explicit):
                existing = session.working_df.copy()
                kwargs = {}
                if use_explicit:
                    existing.attrs.clear()
                    kwargs['raw_source_id'] = session.metadata['raw_source_id']
                command, remap = csv_append_command(other, existing, **kwargs)
                self.assertEqual(remap, {1: 2})
                self.assertEqual(command.params['add_rows'][0]['raw_det_index'], 0)
                self.assertEqual(metadata(first)['raw_source_id'], metadata(other)['raw_source_id'])

    def test_legacy_csv_append_still_works_with_raw_destination(self):
        first, _ = self.project('first', 10)
        legacy = self.root / 'legacy.csv'
        legacy.write_text('frame,track_id,class,x,y,w,h,confidence,detected\n'
                          '1,1,bee,20,20,5,6,90,1\n', encoding='utf-8')
        session = AnnotationSession(); session.load_annotation(first)
        command, remap = csv_append_command(legacy, session.working_df,
                                           raw_source_id=session.metadata['raw_source_id'])
        self.assertEqual(remap, {1: 2})
        self.assertEqual(len(command.params['add_rows']), 1)

    def test_legacy_csv_ordinals_do_not_link_to_destination_raw_input(self):
        first, _ = self.project('first', 10)
        legacy = self.root / 'legacy.csv'
        legacy.write_text('frame,track_id,class,x,y,w,h,confidence,detected,raw_track_id,raw_det_index,raw_frame\n'
                          '1,1,bee,20,20,5,6,90,1,99,7,5\n', encoding='utf-8')
        session = AnnotationSession(); session.load_annotation(first)
        command, _ = csv_append_command(legacy, session.working_df,
                                       raw_source_id=session.metadata['raw_source_id'])
        row = command.params['add_rows'][0]
        self.assertEqual(row['raw_det_index'], -1)
        self.assertEqual(row['raw_frame'], -1)
        self.assertEqual(row['legacy_raw_det_index'], 7)
        self.assertEqual(row['legacy_raw_frame'], 5)
        self.assertEqual(row['raw_track_id'], 99)
        unlinked = session.working_df.copy(); unlinked.attrs.clear()
        unchanged, _ = csv_append_command(legacy, unlinked)
        self.assertEqual(unchanged.params['add_rows'][0]['raw_det_index'], 7)
        self.assertEqual(unchanged.params['add_rows'][0]['raw_frame'], 5)

    def test_saved_origins_restore_per_row_source_after_reopen(self):
        frame = pd.DataFrame([
            dict(frame=1, track_id=1, **{'class': 'bee'}, x=10, y=20, w=5, h=6,
                 source_annotation_path='original-a.csv', _review_uid='source:1'),
            dict(frame=2, track_id=2, **{'class': 'bee'}, x=20, y=20, w=5, h=6,
                 source_annotation_path='original-b.csv', _review_uid='source:2'),
            dict(frame=3, track_id=3, **{'class': 'bee'}, x=30, y=20, w=5, h=6,
                 source_annotation_path='', _review_uid='source:3')])
        frame['detected'] = 1
        frame['confidence'] = 90
        path = self.root / 'combined.sqlite'
        with ResultStore(path) as store: store.save(frame)
        session = AnnotationSession(); session.load_annotation(path)
        tag_loaded_sources(session, path)
        self.assertEqual(source_entries(session.working_df), [(str(path.resolve()), 3)])
        self.assertEqual(session.working_df.source_annotation_path.tolist(), ['original-a.csv', 'original-b.csv', ''])
        self.assertEqual(session.base_df['import_source_csv'].tolist(),
                         session.working_df['import_source_csv'].tolist())

    def test_binding_alignment_keeps_original_raw_frame_through_save_and_reopen(self):
        for raw_frame in (None, 5):
            with self.subTest(raw_frame=raw_frame):
                row = dict(frame=1, track_id=1, raw_track_id=99, raw_det_index=7,
                           **{'class': 'bee'}, x=10, y=20, w=8, h=10,
                           detected=1, confidence=90, _review_uid='source:1')
                if raw_frame is not None:
                    row['raw_frame'] = raw_frame
                work = pd.DataFrame([row])
                candidates = pd.DataFrame([dict(manual_track_name='bee-target',
                    manual_frame_aligned=2, manual_x_aligned_px=11, manual_y_aligned_px=21,
                    **{'class': 'bee'}, det_row_id=0, detection_track_id=1,
                    detection_frame=1, match_status='matched')])
                model = ManualBindingModel(); model.set_candidates(candidates, work)
                bound = model.bind(work, 'bee-target', [2]).working_df
                final = bound.iloc[0]
                self.assertEqual(final['frame'], 2)
                self.assertEqual(final['raw_frame'], 1 if raw_frame is None else raw_frame)
                self.assertEqual(final['raw_det_index'], 7)
                path = self.root / f'bound-{raw_frame}.sqlite'
                session = AnnotationSession()
                session.base_df = bound.copy()
                session.original_columns = list(bound.columns)
                session.rebuild()
                session.save_edited_as(path)
                session = AnnotationSession(); session.load_annotation(path)
                reopened = session.working_df.iloc[0]
                self.assertEqual(reopened['raw_frame'], final['raw_frame'])
                self.assertEqual(reopened['raw_det_index'], 7)

    def test_manual_only_binding_does_not_claim_a_raw_frame(self):
        work = pd.DataFrame([dict(frame=1, track_id=1, raw_track_id=99,
            raw_det_index=7, raw_frame=1, **{'class': 'bee'}, x=10, y=20,
            w=8, h=10, detected=1, confidence=90, _review_uid='source:1')])
        model = ManualBindingModel()
        bound = model.bind(work, 'bee-target', [2],
            manual_points={2: {'x': 11, 'y': 21, 'class': 'bee'}},
            force_manual_only_frames=[2]).working_df
        final = bound.loc[bound['frame'].eq(2)].iloc[0]
        self.assertTrue(pd.isna(final.get('raw_frame')))
        self.assertTrue(pd.isna(final.get('raw_det_index')))


if __name__ == '__main__':
    unittest.main()
