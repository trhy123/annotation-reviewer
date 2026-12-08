"""Final Camera results are persisted by editing and only applied by analysis."""
import base64
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

import numpy as np
import pandas as pd

from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY, saved_camera_motion
from core.camera_solution import analysis_camera_motion, editor_camera_frame_domain, freeze_camera_solution


def sample_camera():
    return dict(enabled=True, anchor_count=1, model='translation', keyframes={'1': [[20, 30]], '3': [[22, 34]]})


def resign(solution):
    solution['id'] = hashlib.sha256(json.dumps({k: v for k, v in solution.items() if k != 'id'},
        sort_keys=True, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode('ascii')).hexdigest()


class FinalCameraSolutionTests(unittest.TestCase):
    def test_round_trip_does_not_fit_and_preserves_raw_evidence(self):
        camera = sample_camera()
        untouched = copy.deepcopy(camera)
        expected = saved_camera_motion(camera).matrices([1, 2, 3])
        frozen = freeze_camera_solution(camera, 3)
        self.assertEqual(camera, untouched)
        self.assertEqual(frozen['keyframes'], camera['keyframes'])
        with (patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('analysis fitted Camera')),
              patch('core.camera_geometry.fit_camera_motion', side_effect=AssertionError('analysis fitted anchors'))):
            motion = analysis_camera_motion(json.loads(json.dumps(frozen)))
            np.testing.assert_array_equal(motion.matrices([1, 2, 3]), expected)
            positions = motion.to_reference([1, 2, 3], [[25, 40], [26, 42], [27, 44]])
        np.testing.assert_allclose(positions, [[25, 40]] * 3)
        self.assertEqual(motion.solution_status, 'saved_camera_solution')
        self.assertEqual(motion.solution_sha256, frozen['resolved_motion']['id'])
        self.assertIsInstance(motion.key, str)

    def test_missing_active_solution_is_unregistered_without_fitting(self):
        with patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('must not fit')):
            motion = analysis_camera_motion(sample_camera())
        self.assertEqual(motion.solution_status, 'missing_saved_camera_solution')
        self.assertTrue(np.isnan(motion.matrices([1, 2, 3])).all())
        self.assertIsNone(motion.solution_sha256)

    def test_disabled_camera_is_legal_identity_without_solution(self):
        camera = dict(sample_camera(), enabled=False)
        self.assertNotIn('resolved_motion', freeze_camera_solution(camera, 3))
        with patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('must not fit')):
            motion = analysis_camera_motion(camera)
            np.testing.assert_array_equal(motion.matrix(2), np.eye(3))
        self.assertFalse(motion.samples)
        self.assertEqual(motion.frame_quality(2)['status'], 'camera_disabled')

    def test_changed_anchor_or_model_invalidates_saved_result(self):
        original = freeze_camera_solution(sample_camera(), 3)
        for kind in ('anchor', 'model'):
            with self.subTest(kind=kind):
                changed = copy.deepcopy(original)
                if kind == 'anchor': changed['keyframes']['3'][0][0] += 1
                else: changed['model'] = 'auto'
                motion = analysis_camera_motion(changed)
                self.assertEqual(motion.solution_status, 'stale_saved_camera_solution')
                self.assertTrue(np.isnan(motion.matrix(2)).all())

    def test_quality_change_invalidates_complete_solution_checksum(self):
        frozen = freeze_camera_solution(sample_camera(), 3)
        frozen['resolved_motion']['quality_runs'][0]['quality']['status'] = 'reestimated'
        self.assertEqual(analysis_camera_motion(frozen).solution_status, 'invalid_saved_camera_solution')

    def test_invalid_quality_run_is_rejected_even_with_recomputed_hash(self):
        frozen = freeze_camera_solution(sample_camera(), 3)
        frozen['resolved_motion']['quality_runs'][0]['first'] = 2
        resign(frozen['resolved_motion'])
        self.assertEqual(analysis_camera_motion(frozen).solution_status, 'invalid_saved_camera_solution')

    def test_corrupt_or_wrong_sized_matrix_bytes_are_rejected(self):
        for raw in (b'bad', np.zeros((3, 3, 3), dtype='<f8').tobytes()):
            with self.subTest(size=len(raw)):
                frozen = freeze_camera_solution(sample_camera(), 3)
                result = frozen['resolved_motion']
                result['matrices_b64'] = base64.b64encode(zlib.compress(raw)).decode('ascii')
                result['matrices_sha256'] = hashlib.sha256(raw).hexdigest()
                resign(result)
                self.assertEqual(analysis_camera_motion(frozen).solution_status, 'invalid_saved_camera_solution')

    def test_outside_saved_frame_domain_is_not_clamped(self):
        motion = analysis_camera_motion(freeze_camera_solution(sample_camera(), 3))
        self.assertTrue(np.isnan(motion.matrices([0, 4])).all())
        self.assertEqual(motion.frame_quality(4)['status'], 'outside_saved_camera_solution')

    def test_fractional_frames_are_not_rounded_into_valid_observations(self):
        motion = analysis_camera_motion(freeze_camera_solution(sample_camera(), 3))
        frames = [1.0, 1.5, np.nan, 0, 4, 3.0]
        points = [[25, 40]] * len(frames)
        for convert in (motion.to_reference, motion.from_reference):
            with self.subTest(direction=convert.__name__):
                result = convert(frames, points)
                self.assertTrue(np.isnan(result[1:5]).all())
                self.assertTrue(np.isfinite(result[[0, 5]]).all())
        self.assertEqual(motion.frame_quality(1.0), motion.frame_quality(1))
        self.assertIsNone(motion.model_for_frame(1.5))
        self.assertEqual(motion.reference_points([(1.5, 20, 30), (1, 20, 30)]), [(1, 20.0, 30.0)])

    def test_editor_cannot_sign_unrelated_fitted_motion(self):
        with self.assertRaises(TypeError):
            freeze_camera_solution(sample_camera(), 3, motion=saved_camera_motion(sample_camera()))

    def test_malformed_camera_evidence_does_not_crash_failure_state(self):
        cases = [dict(enabled=True, keyframes={'bad': None}, resolved_motion={}),
                 dict(enabled=True, keyframes=None, geometry_reference_frame='bad', resolved_motion={}),
                 dict(enabled=True, keyframes={'1': None}, resolved_motion={}), ['not', 'metadata']]
        for camera in cases:
            with self.subTest(camera=camera), patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('must not fit')):
                motion = analysis_camera_motion(camera)
                self.assertEqual(motion.solution_status, 'invalid_saved_camera_solution')
                self.assertTrue(np.isnan(motion.matrix(1)).all())

    def test_old_v3_review_is_frozen_without_policy_upgrade(self):
        camera = sample_camera()
        camera.update(geometry_engine_version=CAMERA_ENGINE_V2,
                      review=dict(policy='roi-reviewed-auto-v3', roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                                  observation_sigma_px=1, max_disagreement_px=2, timeline=dict(fps=25)))
        expected = saved_camera_motion(camera).matrices([1, 2, 3])
        frozen = freeze_camera_solution(camera, 3)
        self.assertEqual(frozen['review']['policy'], 'roi-reviewed-auto-v3')
        np.testing.assert_array_equal(analysis_camera_motion(frozen).matrices([1, 2, 3]), expected)

    def test_invalid_reviewed_frames_are_persisted_as_invalid(self):
        camera = dict(sample_camera(), geometry_engine_version=CAMERA_ENGINE_V2,
                      review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                                  observation_sigma_px=1, max_disagreement_px=2, timeline=dict(fps=25)))
        camera['keyframes'] = {'11': [[20, 30]], '13': [[22, 34]]}
        frozen = freeze_camera_solution(camera, 13)
        motion = analysis_camera_motion(frozen)
        self.assertTrue(np.isnan(motion.matrix(1)).all())
        self.assertEqual(motion.frame_quality(1)['status'], 'source_fallback')
        self.assertTrue(np.isfinite(motion.matrix(12)).all())

    def test_unchanged_snapshot_is_reused_without_solving(self):
        frozen = freeze_camera_solution(sample_camera(), 3)
        with patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('unnecessary fit')):
            self.assertEqual(freeze_camera_solution(frozen, 3), frozen)

    def test_verified_picture_count_beats_bad_header_count(self):
        camera = sample_camera()
        metadata = dict(info_video=dict(total_frames=3438))
        count, basis = editor_camera_frame_domain(camera, 1717, metadata, source_count_verified=True)
        self.assertEqual((count, basis), (1717, 'verified_decoded_count'))
        camera['keyframes']['2000'] = [[22, 34]]
        with self.assertRaisesRegex(ValueError, 'outside'):
            freeze_camera_solution(camera, count, frame_count_source=basis)

    def test_conflicting_timeline_counts_are_not_resolved_by_maximum(self):
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            editor_camera_frame_domain(sample_camera(), 3,
                dict(geometry_timeline=dict(pts_us=[0, 1, 2]), info_video=dict(geometry_timeline=dict(pts_us=[0, 1]))))

    def test_active_without_observations_cannot_be_frozen_as_identity(self):
        with self.assertRaisesRegex(ValueError, 'without anchor evidence'):
            freeze_camera_solution(dict(enabled=True, keyframes={}), 3)

    def test_result_key_broadcasts_as_one_scalar_for_two_and_three_rows(self):
        motion = analysis_camera_motion(freeze_camera_solution(sample_camera(), 3))
        for count in (2, 3):
            with self.subTest(count=count):
                frame = pd.DataFrame({'frame': range(1, count + 1)}).assign(camera_version=motion.key)
                self.assertEqual(frame['camera_version'].tolist(), [motion.key] * count)


class EditorCameraSaveTests(unittest.TestCase):
    def setUp(self):
        from core.reviewer_core import V5AnnotationSession
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        source = self.root / 'source.csv'
        source.write_text('frame,track_id,class,x,y,w,h,detected,confidence\n1,1,bee,25,40,4,4,1,90\n2,1,bee,26,42,4,4,1,90\n3,1,bee,27,44,4,4,1,90\n')
        self.session = V5AnnotationSession()
        self.session.load_annotation(source)
        self.session.metadata['camera_anchor_keyframes'] = sample_camera()
        self.session.total_frames = 3

    def test_direct_editor_sqlite_save_contains_final_camera_solution(self):
        from core.annotation_store import load_annotations
        output = self.root / 'direct.sqlite'
        self.session.save_edited_as(output)
        _, metadata = load_annotations(output)
        camera = metadata['camera_anchor_keyframes']
        self.assertEqual(analysis_camera_motion(camera).solution_status, 'saved_camera_solution')
        self.assertEqual(camera['keyframes'], sample_camera()['keyframes'])

    def test_worker_sqlite_save_contains_final_solution_and_keeps_source_evidence(self):
        from core.annotation_store import load_annotations
        from workers.annotation_save import AnnotationSaveWorker
        output = self.root / 'worker.sqlite'
        payload = dict(enabled=True, keyframes=sample_camera()['keyframes'], model='translation', anchor_count=1,
                       keyframes_text=json.dumps(sample_camera()))
        worker = AnnotationSaveWorker(self.session, output, [], '{}', '[]', '', payload)
        errors = []
        worker.failed.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        _, metadata = load_annotations(output)
        self.assertEqual(analysis_camera_motion(metadata['camera_anchor_keyframes']).solution_status, 'saved_camera_solution')

    def test_analysis_csv_export_does_not_fit_missing_camera_result(self):
        with (patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('analysis must not solve')),
              patch('core.camera_geometry.fit_camera_motion', side_effect=AssertionError('analysis must not solve'))):
            self.session.export_legacy_csv(self.root / 'analysis.csv', registered=True)
        sidecar = json.loads((self.root / 'analysis.metadata.json').read_text())
        self.assertEqual(sidecar['metric_coordinate_contract']['camera_solution_status'], 'missing_saved_camera_solution')


if __name__ == '__main__':
    unittest.main()
