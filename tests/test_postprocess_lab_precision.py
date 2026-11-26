import unittest
import json
from pathlib import Path
import numpy as np
import inference.inference_engine as engine
from inference.inference_config import load_config
from test_inference_lifecycle import detection, run_frames


def precision_config(changes=None):
    cfg = json.loads((Path(__file__).parent / 'fixtures/precision_first.json').read_text(encoding='utf-8'))
    for group, values in (changes or {}).items():
        cfg[group].update(values)
    return load_config(overrides=cfg)


class PrecisionTests(unittest.TestCase):
    def setUp(self):
        self.a = engine.BeeBehaviorAnalyzer('', {}, load_model=False,
                                           postprocess_config=precision_config())
        self.a._configure_temporal_windows(25)
        self.frame = np.zeros((300, 600, 3), dtype=np.uint8)

    def seed(self, x=200, raw=10):
        sid = self.a._new_track(detection(x=x, raw=raw), self.frame, 1)
        for f in (2, 3, 4):
            self.a._update_track(sid, detection(x=x, raw=raw), self.frame, f)
        return sid

    def test_observed_geometry_is_not_smoothed(self):
        sid = self.seed()
        self.a._update_track(sid, detection(x=210, conf=.3), self.frame, 5)
        np.testing.assert_array_equal(self.a.track_memory[sid]['bbox'], [210, 120, 40, 40])

    def test_raw_aliases_are_released(self):
        sid = self.seed()
        self.a._update_track(sid, detection(raw=20), self.frame, 5)
        self.assertNotIn(10, self.a.raw_to_stable)
        self.assertEqual(self.a.raw_to_stable[20], sid)

    def test_gap_master_rejects_direct_same_raw(self):
        self.seed()
        self.assertEqual(self.a._match_to_existing_tracks([detection()], 6), {})
        self.assertEqual(len(self.a._match_to_existing_tracks([detection()], 5)), 1)

    def test_gap_master_gates_all_special_recovery_helpers(self):
        self.seed()
        self.a.modules.update(general_relink=True, drop_relink=True, dormant_static_relink=True, hornet_occlusion=True)
        self.assertIsNone(self.a._try_general_relink(self.frame, 9, detection()))
        self.assertIsNone(self.a._try_drop_relink(self.frame, 9, detection()))
        self.assertIsNone(self.a._try_relaxed_nearest_relink(9, detection()))
        self.assertIsNone(self.a._try_hornet_occlusion_resume(9, detection(), set()))
        self.assertIsNone(self.a._try_dormant_static_relink(9, detection(), set()))
        self.assertEqual(self.a._global_pending_relink(self.frame, 9, [], [], 600, 300, 0), {})
        self.assertEqual(self.a._apply_conservation_relink(self.frame, 9, [], [], 600, 300, 0), {})

    def test_ambiguous_neighbours_reject_even_original_raw_id(self):
        first = self.seed()
        self.seed(x=220, raw=20)
        self.assertFalse(self.a._association_allowed(first, detection(x=210), 5))

    def test_conservative_competition_does_not_relax_after_neighbour_claim(self):
        first = self.seed()
        other = self.seed(x=220,raw=20)
        self.assertFalse(self.a._association_allowed(first,detection(x=210),5))
        self.assertFalse(self.a._association_allowed(first,detection(x=210),5,{other}))

    def test_one_stable_id_cannot_receive_two_detections(self):
        sid = self.seed()
        self.assertFalse(self.a._association_allowed(sid, detection(), 5, {sid}))
        self.a._update_track(sid, detection(), self.frame, 5)
        self.assertFalse(self.a._association_allowed(sid, detection(raw=20), 5))

    def test_alternating_upstream_ids_do_not_exchange_stationary_neighbours(self):
        frames = []
        for frame in range(1, 25):
            swapped = frame > 4 and frame % 2
            frames.append([detection(x=200, raw=20 if swapped else 10),
                           detection(x=280, raw=10 if swapped else 20)])
        _, rows, _ = run_frames(frames, precision_config())
        self.assertTrue(rows)
        positions = {}
        for row in rows:
            positions.setdefault(row['track_id'], set()).add(row['x'])
        # Refusing an uncertain match may fragment IDs; it must not move an
        # existing identity between the two stationary animals.
        self.assertTrue(all(len(xs) == 1 for xs in positions.values()))

    def test_reserved_global_claim_cannot_be_stolen(self):
        sid = self.seed()
        reserved = detection(raw=20)
        self.a._association_reservations = {sid: reserved}
        self.assertFalse(self.a._association_allowed(sid, detection(), 5))
        self.assertTrue(self.a._association_allowed(sid, reserved, 5))

    def test_missing_other_class_cannot_suppress_new_observation(self):
        sid = self.a._new_track(detection(cls=1), self.frame, 1)
        for f in (2, 3, 4):
            self.a._update_track(sid, detection(cls=1), self.frame, f)
        bee = detection(raw=20, cls=0, conf=.4)
        self.assertFalse(self.a._is_cross_class_conflict_new_detection(bee, set(), 6))
        # An actually present competing host still receives class protection.
        self.a._update_track(sid, detection(cls=1), self.frame, 6)
        self.assertTrue(self.a._is_cross_class_conflict_new_detection(bee, {sid}, 6))

    def test_hold_and_interpolation_are_independent_from_matching(self):
        frames = [[detection()] for _ in range(4)] + [[], []] + [[detection(raw=20)] for _ in range(4)]
        cfg = precision_config({'modules': {'gap_recovery': True}})
        _, rows, _ = run_frames(frames, cfg)
        self.assertEqual(len({row['track_id'] for row in rows}), 1)
        self.assertTrue(all(row['detected'] == 1 for row in rows))

    def test_gap_off_breaks_without_deleting_returning_observations(self):
        frames = [[detection()] for _ in range(4)] + [[]] + [[detection()] for _ in range(4)]
        _, rows, _ = run_frames(frames, precision_config())
        self.assertEqual(len({row['track_id'] for row in rows}), 2)
        self.assertEqual({row['frame'] for row in rows}, {1,2,3,4,6,7,8,9})

    def test_smooth_fast_motion_uses_prediction_not_speed_alone(self):
        sid = self.seed()
        self.a._update_track(sid, detection(x=250), self.frame, 5)
        self.assertTrue(self.a._association_allowed(sid, detection(x=300), 6))


if __name__ == '__main__':
    unittest.main()
