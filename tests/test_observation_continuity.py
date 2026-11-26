"""Preserve measurements without weakening identity association."""
import unittest
from unittest.mock import patch

from inference.inference_config import load_config
from inference.inference_engine import BeeBehaviorAnalyzer
from test_inference_lifecycle import detection, run_frames


class ObservationContinuityTests(unittest.TestCase):
    def config(self, preset='General'):
        cfg = load_config(preset)
        cfg['modules']['gap_recovery'] = False
        return cfg

    def test_repeated_rejection_keeps_observations_not_invented_gaps(self):
        frames = [[detection(x=200 if i % 2 == 0 else 280)] for i in range(8)] + [[]]
        for preset in ('General', 'revised'):
            with self.subTest(preset=preset):
                _, rows, _ = run_frames(frames, self.config(preset))
                self.assertEqual([r['frame'] for r in rows], list(range(1,9)))
                self.assertEqual([r['x'] for r in rows], [200,280]*4)
                self.assertTrue(all(r['detected'] == 1 for r in rows))
                by_id = {}
                for row in rows:
                    by_id.setdefault(row['track_id'], set()).add(row['x'])
                self.assertTrue(all(len(xs) == 1 for xs in by_id.values()))

    def test_compatibility_switch_keeps_old_rollback(self):
        cfg = self.config()
        cfg['modules']['retain_unconfirmed_observations'] = False
        _, rows, _ = run_frames([[detection()], []], cfg)
        self.assertEqual(rows, [])

    def test_real_absence_is_not_filled(self):
        _, rows, _ = run_frames([[detection()] for _ in range(4)] + [[]]*10 +
                               [[detection()] for _ in range(4)], self.config())
        self.assertEqual([r['frame'] for r in rows], [1,2,3,4,15,16,17,18])
        self.assertTrue(all(r['detected'] == 1 for r in rows))

    def test_fixed_nms_does_not_depend_on_blur_or_compute_blur(self):
        a = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=self.config())
        with patch.object(a, 'estimate_blur', side_effect=AssertionError('unused')):
            self.assertEqual(a.adaptive_nms_iou(None), .6)
        a.modules['fixed_postprocess_nms'] = False
        with patch.object(a, 'estimate_blur', return_value=0):
            self.assertAlmostEqual(a.adaptive_nms_iou(None), .48)

    def test_blurry_neighbour_not_removed_by_extra_nms_strength(self):
        a = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=self.config())
        boxes = [detection()['box'], detection(x=212)['box']]
        fixed = a.custom_nms(boxes, [1,2], [0,0], [.9,.8], a.adaptive_nms_iou(None))
        self.assertEqual(len(fixed), 2)
        a.modules['fixed_postprocess_nms'] = False
        with patch.object(a, 'estimate_blur', return_value=0):
            old = a.custom_nms(boxes, [1,2], [0,0], [.9,.8], a.adaptive_nms_iou(None))
        self.assertEqual(len(old), 1)

    def test_older_complete_snapshots_do_not_inherit_new_switches(self):
        cfg = self.config()
        for key in ('retain_unconfirmed_observations', 'fixed_postprocess_nms', 'low_conf_geometry_fallback'):
            del cfg['modules'][key]
        restored = load_config(overrides=cfg)
        for key in ('retain_unconfirmed_observations', 'fixed_postprocess_nms', 'low_conf_geometry_fallback'):
            self.assertFalse(restored['modules'][key])

    def test_nms_removal_has_source_and_reason(self):
        a = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=self.config())
        events = []
        a._diagnostic_callback = events.append
        a._processing_frame = 7
        a.custom_nms([detection()['box']]*2, [1,2], [0,0], [.9,.8], .6, [12,15])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['frame'], 7)
        self.assertEqual(events[0]['det_index'], 15)
        self.assertEqual(events[0]['rejection_reason'], 'custom_nms')
