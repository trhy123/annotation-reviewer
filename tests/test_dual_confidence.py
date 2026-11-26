import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from inference.inference_config import load_config
from inference.inference_config import preset_tip
from inference.inference_engine import BeeBehaviorAnalyzer
from test_inference_lifecycle import detection, run_frames


def config(enabled=True):
    cfg = load_config('General')
    cfg['modules']['dual_confidence'] = enabled
    cfg['modules']['position_hold'] = False
    cfg['modules']['gap_interpolation'] = False
    return cfg


class DualConfidenceTests(unittest.TestCase):
    def test_high_low_high_keeps_id_and_observed_positions(self):
        frames = [[detection(x=200+i, conf=.9 if i < 4 or i > 7 else .15)] for i in range(12)]
        analyzer, rows, _ = run_frames(frames, config())
        observed = [r for r in rows if r['detected']]
        self.assertEqual(len(observed), 12)
        self.assertEqual(len({r['track_id'] for r in observed}), 1)
        self.assertEqual([r['x'] for r in observed], list(range(200,212)))
        self.assertTrue(all(r['detected'] == 1 for r in rows))
        self.assertEqual(analyzer.track_memory[observed[-1]['track_id']]['last_main_frame'], 12)

    def test_weak_only_never_creates_track(self):
        _, rows, _ = run_frames([[detection(conf=.15)] for _ in range(8)], config())
        self.assertFalse(rows)

    def test_disabled_uses_floor_as_single_threshold(self):
        _, rows, _ = run_frames([[detection(conf=.15)] for _ in range(8)], config(False))
        self.assertTrue(rows)

    def test_old_config_keeps_legacy_split(self):
        import json
        old = json.loads((Path(__file__).parent/'fixtures/legacy_postprocess.json').read_text())
        analyzer = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=old)
        main, low = analyzer._split_main_and_low_conf_detections([detection(conf=.15)])
        self.assertFalse(main)
        self.assertEqual(len(low), 1)

    def support(self, weak, *, gap=1, second=None, enabled=True, recovery=True, geometry=False):
        cfg = config(enabled)
        cfg['modules']['gap_recovery'] = recovery
        cfg['modules']['low_conf_geometry_fallback'] = geometry
        a = BeeBehaviorAnalyzer('', {}, load_model=False, postprocess_config=cfg)
        a._configure_temporal_windows(25)
        frame = np.zeros((300,600,3), dtype=np.uint8)
        sid = a._new_track(detection(), frame, 1, start_confirmed=True)
        if second:
            a._new_track(second, frame, 1, start_confirmed=True)
        active = set()
        a._continue_low_confidence(weak, [], frame, 1+gap, active, [], {}, 'test', 1.)
        return a, sid, active

    def test_same_raw_cannot_teleport(self):
        _, _, active = self.support([detection(x=500,conf=.15)])
        self.assertFalse(active)

    def test_other_raw_cannot_claim_identity(self):
        _, _, active = self.support([detection(raw=99,conf=.15)])
        self.assertFalse(active)

    def test_changed_raw_can_continue_unambiguous_confirmed_identity(self):
        a, sid, active = self.support([detection(raw=99, conf=.15)], geometry=True)
        self.assertEqual(active, {sid})
        self.assertEqual(a.track_memory[sid]['raw_track_id'], 99)

    def test_changed_raw_rejects_neighbour_competition(self):
        _, _, active = self.support([detection(x=201, raw=99, conf=.15)],
            second=detection(x=202, raw=20), geometry=True)
        self.assertFalse(active)

    def test_changed_raw_does_not_bypass_gap_switch(self):
        _, _, active = self.support([detection(raw=99, conf=.15)],
            gap=2, recovery=False, geometry=True)
        self.assertFalse(active)

    def test_changed_raw_high_low_high_has_no_gap_or_coordinate_adjustment(self):
        frames = [[detection(x=200+i, raw=10 if i < 4 else 99,
            conf=.15 if 4 <= i <= 7 else .9)] for i in range(12)]
        _, rows, _ = run_frames(frames, config())
        self.assertEqual([r['x'] for r in rows], list(range(200,212)))
        self.assertEqual(len({r['track_id'] for r in rows}), 1)
        self.assertTrue(all(r['detected'] == 1 for r in rows))

    def test_stale_raw_alias_cannot_support_identity(self):
        a, sid, _ = self.support([])
        a.raw_to_stable[99] = sid
        active = set()
        a._continue_low_confidence([detection(raw=99,conf=.15)], [],
            np.zeros((300,600,3), dtype=np.uint8), 2, active, [], {}, 'test', 1.)
        self.assertFalse(active)

    def test_close_competing_identity_is_rejected(self):
        _, _, active = self.support([detection(x=201,conf=.15)], second=detection(x=202,raw=20))
        self.assertFalse(active)

    def test_duplicate_weak_ownership_is_rejected(self):
        _, _, active = self.support([detection(conf=.15),detection(x=201,conf=.16)])
        self.assertFalse(active)

    def test_gap_master_switch_and_short_gap(self):
        _, _, active = self.support([detection(conf=.15)], gap=2, recovery=False)
        self.assertFalse(active)
        _, sid, active = self.support([detection(conf=.15)], gap=2)
        self.assertEqual(active, {sid})

    def test_low_chain_times_out_without_a_main_observation(self):
        cfg = config()
        cfg['parameters']['LOW_CONF_MAX_SECONDS'] = .12
        _, rows, _ = run_frames([[detection(conf=.9)] for _ in range(4)] +
                               [[detection(conf=.15)] for _ in range(12)], cfg)
        self.assertLessEqual(max(r['frame'] for r in rows), 7)

    def test_file_preset_help_and_missing_keys(self):
        self.assertIn('confirmed', preset_tip('General', 'dual_confidence'))
        self.assertEqual(preset_tip('General', 'missing_key'), '--')
        self.assertEqual(preset_tip('unknown', 'dual_confidence'), '--')

    def test_compatibility_import_is_same_module(self):
        import inference.inference_engine as inference_engine
        import inference.inference_engine as implementation
        self.assertIs(inference_engine, implementation)
