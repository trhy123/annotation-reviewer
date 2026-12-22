"""Compatibility checks for the replay engine's indexed history path."""
import subprocess
import json
import types
import unittest
from pathlib import Path

import pandas as pd

import inference.inference_engine as engine
from inference.inference_config import load_config
from test_inference_lifecycle import detection, run_frames
import test_inference_lifecycle as lifecycle_fixtures


class HistoryCompatibilityTests(unittest.TestCase):
    def test_final_rows_match_pre_lab_engine(self):
        root = Path(engine.__file__).parent
        source = subprocess.check_output(
            ['git', 'show', '559dc2b:detection_engine.py'], cwd=root).decode('utf-8-sig')
        source = source.replace('from detection_config import', 'from inference.inference_config import')
        source = source.replace('from raw_detection_cache import', 'from inference.raw_inference_cache import')
        old = types.ModuleType('before_lab')
        old.__file__ = str(root / 'inference_engine.py')
        exec(compile(source, '559dc2b:detection_engine.py', 'exec'), old.__dict__)
        # Compare historical algorithms with their frozen settings, not the
        # intentionally evolving experiment preset.
        snapshot = subprocess.check_output(
            ['git', 'show', '45915a1:presets_detection/bee_hornet_revised.json'], cwd=root)
        config = load_config(overrides=json.loads(snapshot.decode('utf-8-sig')))
        for gap, y in ((2, 120), (2, 160), (80, 120), (80, 240)):
            frames = [[detection()] for _ in range(4)] + [[] for _ in range(gap)]
            frames += [[detection(y=y, raw=20)] for _ in range(4)]
            _, expected, _ = run_frames(frames, config, cls=old.BeeBehaviorAnalyzer)
            _, actual, _ = run_frames(frames, config)
            pd.testing.assert_frame_equal(pd.DataFrame(expected), pd.DataFrame(actual))

    def test_missing_cleanup_does_not_repeat_old_ranges(self):
        fixture = lifecycle_fixtures.LifecycleTests()
        fixture.setUp()
        sid = fixture.seed()
        spans = []
        fixture.a._remove_track_interp_in_range = lambda _, __, tid, start, end: spans.append((start, end))
        for frame in (11, 12, 13):
            fixture.a._cap_missing_interpolation(None, {}, [], frame)
        self.assertEqual(spans, [(5, 10), (11, 11), (12, 12)])
        fixture.a._update_track(sid, detection(), fixture.frame, 14)
        fixture.a._cap_missing_interpolation(None, {}, [], 21)
        self.assertEqual(spans[-1], (15, 20))


if __name__ == '__main__':
    unittest.main()
