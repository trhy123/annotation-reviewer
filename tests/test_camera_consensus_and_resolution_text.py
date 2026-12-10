"""Numerical and display checks for Camera consensus and resolution messages."""
import hashlib
import json
import unittest

import numpy as np

from core.camera_geometry import (
    CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY, PREVIOUS_KEYFRAME_REVIEW_POLICY,
    camera_geometry_fingerprint, review_camera_models, saved_camera_motion,
)


class CameraConsensusTests(unittest.TestCase):
    def options(self):
        return dict(roi=[[0, 0], [100, 0], [100, 100], [0, 100]], mode='translation',
                    observation_sigma_px=1., max_disagreement_px=2.)

    def evidence(self):
        reference = np.array([[0., 0.], [100., 0.], [100., 100.], [0., 100.]])
        current = reference + [5., 2.]
        current[-1] += [1., 1.]
        return reference, current

    def payload(self, policy):
        ref, cur = self.evidence()
        opts = self.options()
        return dict(enabled=True, anchor_count=4, model='translation', geometry_engine_version=CAMERA_ENGINE_V2,
                    geometry_reference_frame=1, keyframes={'1': ref.tolist(), '3': cur.tolist()},
                    review=dict(policy=policy, roi_px=opts['roi'], observation_sigma_px=1.,
                                max_disagreement_px=2., timeline=dict(fps=25.)))

    def test_consistent_anchors_use_all_observations_least_squares(self):
        reference, current = self.evidence()
        new = review_camera_models(reference, current, **self.options())['candidates']['translation']
        old = review_camera_models(reference, current, consensus_refit=False, **self.options())['candidates']['translation']
        np.testing.assert_allclose(new['matrix'][:2, 2], [5.25, 2.25])
        np.testing.assert_allclose(old['matrix'][:2, 2], [5., 2.])
        self.assertEqual(new['used_anchor_indices'], [0, 1, 2, 3])
        self.assertEqual(new['excluded_anchor_indices'], [])

    def test_saved_v3_replays_historical_fit_v4_uses_consensus_fit(self):
        old = saved_camera_motion(self.payload(PREVIOUS_KEYFRAME_REVIEW_POLICY))
        new = saved_camera_motion(self.payload(CAMERA_REVIEW_POLICY))
        np.testing.assert_allclose(old.matrix(3)[:2, 2], [5., 2.])
        np.testing.assert_allclose(new.matrix(3)[:2, 2], [5.25, 2.25])
        self.assertTrue(old.per_keyframe_models)
        self.assertTrue(new.per_keyframe_models)

    def test_v3_fingerprint_preserves_reference_frame_contract(self):
        payload = self.payload(PREVIOUS_KEYFRAME_REVIEW_POLICY)
        evidence = {key: payload[key] for key in ('keyframes', 'model', 'threshold', 'anchor_count',
                                                  'geometry_engine_version', 'review') if key in payload}
        evidence['geometry_reference_frame'] = 1
        expected = hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=True,
                                            separators=(',', ':'), allow_nan=False).encode('ascii')).hexdigest()
        self.assertEqual(camera_geometry_fingerprint(payload), expected)
        shifted = dict(payload, geometry_reference_frame=3)
        self.assertNotEqual(camera_geometry_fingerprint(payload), camera_geometry_fingerprint(shifted))
        np.testing.assert_allclose(saved_camera_motion(shifted).matrix(3), np.eye(3))

    def test_rejected_high_order_model_does_not_mislabel_accepted_translation(self):
        reference = np.array([[0., 0.], [30., 0.], [30., 30.], [0., 30.]])
        current = reference + np.array([.02, -.01]) * reference[:, 0:1]
        report = review_camera_models(reference, current, roi=[[0, 0], [1000, 0], [1000, 500], [0, 500]],
                                      observation_sigma_px=1., max_disagreement_px=2.)
        self.assertEqual(report['eligible'], ['translation'])
        self.assertEqual(report['status'], 'compatible_with_declared_noise')
        self.assertGreater(report['max_roi_disagreement_px'], 2.)
        self.assertEqual(report['eligible_roi_disagreement_px'], 0.)

    def test_anchor_residual_ids_preserve_empty_slots(self):
        payload = self.payload(CAMERA_REVIEW_POLICY)
        payload['anchor_count'] = 5
        payload['keyframes'] = {key: [points[0], None, *points[1:]] for key, points in payload['keyframes'].items()}
        report = saved_camera_motion(payload).review_for_frame(3)
        self.assertEqual(report['anchor_slots'], [0, 2, 3, 4])
        self.assertEqual(len(report['candidates']['translation']['residuals_px']), 4)

    def test_review_outside_anchor_range_is_not_reported_as_edge_observation(self):
        payload = self.payload(CAMERA_REVIEW_POLICY)
        payload['keyframes'] = {str(int(key) + 10): value for key, value in payload['keyframes'].items()}
        payload['geometry_reference_frame'] = 11
        motion = saved_camera_motion(payload)
        self.assertEqual(motion.review_for_frame(1)['status'], 'missing_connected_reference')
        self.assertTrue(np.isnan(motion.matrix(1)).all())
        self.assertIsNone(motion.model_for_frame(1))

    def test_legacy_model_for_frame_reports_actual_fit(self):
        payload = self.payload(CAMERA_REVIEW_POLICY)
        payload.pop('review')
        payload.pop('geometry_engine_version')
        motion = saved_camera_motion(payload)
        self.assertEqual(motion.model_for_frame(3), 'translation')
        self.assertEqual(motion.model_for_frame(1), 'none')


class CameraResolutionTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ui.operations.camera import camera_model_resolution_text
        cls.label = staticmethod(camera_model_resolution_text)

    def test_invalid_and_mixed_do_not_appear_as_no_motion(self):
        from app.i18n import tr
        self.assertEqual(self.label(dict(camera_status='source_fallback', model='none',
                                         homography=np.full((3, 3), np.nan).tolist())), tr('Unresolved'))
        matrix = np.eye(3); matrix[0, 2] = 5.
        self.assertEqual(self.label(dict(model='mixed', homography=matrix.tolist())), tr('Mixed'))
        self.assertEqual(self.label(dict(model='none', homography=np.eye(3).tolist()), frame=11, reference_frame=11),
                         tr('Reference frame'))
        self.assertEqual(self.label(dict(model='none', homography=np.eye(3).tolist()), frame=15, reference_frame=11),
                         tr('No motion'))


if __name__ == '__main__':
    unittest.main()
