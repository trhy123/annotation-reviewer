"""Focused postprocessing lifecycle tests; no model weights or video files."""
import contextlib
import ast
import io
import json
from pathlib import Path
import subprocess
import types
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import inference.inference_engine as engine
from inference.inference_config import load_config


def detection(x=200, y=120, cls=0, raw=10, conf=0.9):
    return dict(box=np.array([x, y, 40, 40], dtype=float), cls=cls,
                raw_track_id=raw, conf=conf, reid=None)


class Capture:
    def __init__(self, count):
        self.count = count
        self.index = 0
        self.released = False
        self.frame = np.random.default_rng(7).integers(0, 255, (300, 600, 3), dtype=np.uint8)

    def isOpened(self):
        return not self.released

    def get(self, key):
        return {engine.cv2.CAP_PROP_FPS: 25, engine.cv2.CAP_PROP_FRAME_WIDTH: 600,
                engine.cv2.CAP_PROP_FRAME_HEIGHT: 300, engine.cv2.CAP_PROP_FRAME_COUNT: self.count}.get(key, 0)

    def read(self):
        if self.index >= self.count:
            return False, None
        self.index += 1
        return True, self.frame.copy()

    def release(self):
        self.released = True


class Model:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.predictor = None

    def track(self, source, **kwargs):
        results = []
        for _ in range(len(source) if isinstance(source, list) else 1):
            dets = next(self.frames)
            payload = dict(xywh=np.array([d["box"] for d in dets]).reshape((-1, 4)),
                           id=np.array([d["raw_track_id"] for d in dets]),
                           cls=np.array([d["cls"] for d in dets]),
                           conf=np.array([d["conf"] for d in dets]))
            results.append(engine._ResultProxy(payload))
        return results


def run_frames(frames, config=None, cls=engine.BeeBehaviorAnalyzer, empty_rois=False):
    if config is None and cls is engine.BeeBehaviorAnalyzer:
        config = json.loads((Path(__file__).parent / 'fixtures/legacy_postprocess.json').read_text(encoding='utf-8'))
    kwargs = {} if config is None else {"postprocess_config": config}
    analyzer = cls("unused.pt", {}, load_model=False, **kwargs)
    analyzer.model = Model(frames)
    cap = Capture(len(frames))
    if empty_rois:
        analyzer.roi_is_empty = lambda old, now: True
    fixture_model = Model(frames)
    analyzer._fixture_stream = [(fid, cap.frame.copy(), fixture_model.track(cap.frame)[0])
                                for fid in range(1, len(frames) + 1)]
    with patch.object(engine.cv2, "VideoCapture", return_value=cap), contextlib.redirect_stdout(io.StringIO()):
        # A full batch removes the historical reader/consumer frame-id race
        # from algorithm comparisons without altering the checkpoint code.
        rows, details, _ = analyzer.process_video("synthetic.avi", show_progress=False,
                                                yolo_batch_size=len(frames), yolo_batch_wait_s=0)
    assert cap.released
    return analyzer, rows, details


class ConfigTests(unittest.TestCase):
    def test_aliases_and_json_roundtrip(self):
        for name in ("revised", "bee-hornet-revised", "Bee/Hornet Revised", "bee_hornet_revised"):
            cfg = load_config(name, {"preset": name})
            self.assertEqual(cfg["preset"], "bee_hornet_revised")
            self.assertEqual(json.loads(json.dumps(cfg)), cfg)

    def test_instance_and_nested_overrides_are_isolated(self):
        cfg = load_config(overrides={"parameters": {"REID_HSV_BINS": [4, 4]}})
        a = engine.BeeBehaviorAnalyzer("", {}, load_model=False, postprocess_config=cfg)
        b = engine.BeeBehaviorAnalyzer("", {}, load_model=False)
        cfg["parameters"]["REID_HSV_BINS"][0] = 99
        a.parameters["MAX_LOST_SECONDS"] = 9
        a.modules["drop_relink"] = False
        self.assertEqual(a.parameters["REID_HSV_BINS"], [4, 4])
        self.assertEqual(b.parameters["MAX_LOST_SECONDS"], 0.24)
        self.assertEqual(b.modules["drop_relink"], load_config()["modules"]["drop_relink"])
        self.assertEqual(load_config()["parameters"]["REID_HSV_BINS"], [8, 8])

    def test_invalid_overrides(self):
        for changes in ({"modules": {"typo": True}}, {"modules": {"drop_relink": "false"}},
                        {"parameters": {"STATIC_HISTORY_MIN_HITS": 1}},
                        {"parameters": {"MAX_INTERP_SECONDS": -1}},
                        {"parameters": {"MAX_LOST_SECONDS": float("nan")}}, {"version": 2}):
            with self.assertRaises(ValueError):
                load_config(overrides=changes)

    def test_fractional_seconds_and_integer_frame_counts(self):
        values = {'RETRIEVAL_WINDOW_SECONDS': 2.5, 'DORMANT_STATIC_SECONDS': 12.5,
                  'HORNET_IDENTITY_MEMORY_SECONDS': 8.5, 'EDGE_MARGIN_PX': 10.5}
        cfg = load_config('revised', {'parameters': values})
        for key, value in values.items():
            self.assertEqual(cfg['parameters'][key], value)
        with self.assertRaises(ValueError):
            load_config(overrides={'parameters': {'STATIC_HISTORY_MIN_HITS': 2.5}})


class LifecycleTests(unittest.TestCase):
    def test_reader_retries_eof_after_prolonged_backpressure(self):
        class DelayedEOF(engine.Queue):
            attempts = 0

            def put(self, item, **kwargs):
                if not isinstance(item, tuple):
                    self.attempts += 1
                    if self.attempts <= 20:
                        raise engine.Full
                return super().put(item, **kwargs)

            def get(self, **kwargs):
                try:
                    return super().get(**kwargs)
                except engine.Empty:
                    if self.attempts == 20:
                        raise AssertionError("Reader dropped the end-of-stream marker")
                    raise

        with patch.object(engine, "Queue", DelayedEOF):
            _, _, details = run_frames([[detection()], [detection()]])
        self.assertEqual(sorted(details), [1, 2])

    def setUp(self):
        self.a = engine.BeeBehaviorAnalyzer("", {}, load_model=False, postprocess_config=load_config("revised"))
        self.a._configure_temporal_windows(25)
        self.a.frame_width, self.a.frame_height = 600, 300
        self.frame = np.zeros((300, 600, 3), dtype=np.uint8)

    def seed(self, cls=0, moving=False):
        sid = self.a._new_track(detection(cls=cls), self.frame, 1)
        for fid in (2, 3, 4):
            self.a._update_track(sid, detection(x=200 + (fid * 12 if moving else 0), cls=cls), self.frame, fid)
        return sid

    def retire(self, sid, fid=11):
        mem = self.a.track_memory[sid]
        self.a._remember_dormant_track(sid, mem, fid)
        del self.a.track_memory[sid]

    def test_static_bee_and_generic_hornet_recovery_with_new_raw_id(self):
        for cls in (0, 1):
            self.a.modules['species_rules'] = cls == 0
            self.a.reset_video_state()
            self.a._configure_temporal_windows(25)
            sid = self.seed(cls)
            self.retire(sid)
            self.assertNotIn(10, self.a.raw_to_stable)
            self.assertEqual(self.a._try_dormant_static_relink(25, detection(cls=cls, raw=20), set()), sid)
            self.a._update_track(sid, detection(cls=cls, raw=20), self.frame, 25)
            self.assertEqual(self.a.track_memory[sid]["state"], "active")
            self.assertNotIn(sid, self.a.dormant_tracks)

    def test_expiring_static_track_can_resume_before_retirement(self):
        sid = self.seed()
        self.assertEqual(self.a._try_dormant_static_relink(11, detection(raw=20), set()), sid)

    def test_moving_track_is_not_dormant(self):
        sid = self.seed(moving=True)
        self.retire(sid)
        self.assertFalse(self.a.dormant_tracks)

    def test_dormant_rejects_wrong_class_size_position_and_weak_detection(self):
        self.a.modules['dual_confidence'] = True
        sid = self.seed()
        self.retire(sid)
        wrong_size = detection()
        wrong_size["box"][2:] = 90
        for det in (detection(cls=1), detection(x=260), detection(conf=.1), wrong_size):
            self.assertIsNone(self.a._try_dormant_static_relink(25, det, set()))

    def test_expiry_camera_motion_and_reset(self):
        sid = self.seed()
        self.retire(sid)
        self.a._prune_dormant_tracks(305)
        self.assertFalse(self.a.dormant_tracks)
        sid = self.seed()
        self.retire(sid)
        self.a.current_camera_motion["active"] = True
        self.assertIsNone(self.a._try_dormant_static_relink(25, detection(), set()))
        self.assertFalse(self.a.dormant_tracks)
        self.a.reset_video_state()
        self.assertFalse(self.a.dormant_tracks)

    def test_active_competitor_and_ambiguous_dormant_tracks(self):
        sid = self.seed()
        self.retire(sid)
        other = self.seed()
        self.assertIsNone(self.a._try_dormant_static_relink(25, detection(), {other}))
        self.retire(other)
        self.assertIsNone(self.a._try_dormant_static_relink(25, detection(raw=90), set()))

    def test_drop_module_disables_all_drop_paths(self):
        self.a.modules["drop_relink"] = False
        self.assertFalse(self.a._drop_speed_ok(0, 0, 0, 50, 2, ref_h=40))
        self.assertIsNone(self.a._try_drop_relink(self.frame, 5, detection()))
        self.assertEqual(self.a._global_pending_relink(self.frame, 5, [], [], 600, 300, 0), {})
        self.assertFalse(self.a._has_downward_reappear_hint({}, []))

    def test_two_current_detections_cannot_greedily_claim_dormant_id(self):
        sid = self.seed()
        self.retire(sid)
        first, second = detection(x=192, raw=30), detection(x=208, raw=40)
        for det in (first, second):
            self.assertIsNone(self.a._try_dormant_static_relink(25, det, set(), [first, second]))
        self.assertIn(sid, self.a.dormant_tracks)

    def test_species_off_disables_bee_rules_and_allows_generic_static(self):
        self.a.modules['species_rules'] = False
        sid = self.seed(cls=1)
        self.retire(sid)
        self.assertEqual(self.a._try_dormant_static_relink(25, detection(cls=1, raw=20), set()), sid)
        self.assertFalse(self.a._should_hold_bee_occlusion({}, 25, [detection(cls=1)]))
        self.assertIsNone(self.a._try_general_relink(self.frame, 25, detection()))
        self.assertFalse(self.a._drop_speed_ok(0, 0, 0, 20, 1, ref_h=40))
        self.a.reset_video_state()
        sid = self.seed()
        self.a._update_track(sid, detection(x=210, conf=.3), self.frame, 5)
        self.assertEqual(self.a.track_memory[sid]['bbox'][0], 210)

    def test_species_on_does_not_archive_static_hornet(self):
        sid = self.seed(cls=1)
        self.retire(sid)
        self.assertFalse(self.a.dormant_tracks)

    def test_hold_limit_is_independent_of_retrofit_limit(self):
        sid = self.seed()
        self.a.parameters['MAX_INTERP_SECONDS'] = 2.0
        rows = [self.a._build_track_item('v', 1, 11, sid, -1, 0, np.nan, 1600,
                                        'bee', 'interp', 'occluded', 200, 120, 40, 40)]
        self.a._cap_missing_interpolation([], {}, rows, 11)
        self.assertEqual(rows, [])

    def test_long_hornet_occlusion_preserves_only_stationary_identity(self):
        config = load_config('revised', {'modules': {'dormant_static_relink': False}})
        for moving in (False, True):
            prefix = [[detection(x=170 + 10*f if moving else 200), detection(x=240, cls=1, raw=50)] for f in range(4)]
            frames = prefix + [[detection(x=240, cls=1, raw=50)] for _ in range(76)]
            frames += [[detection(raw=20), detection(x=240, cls=1, raw=50)] for _ in range(4)]
            a, rows, _ = run_frames(frames, config)
            bees = [r for r in rows if r['class'] == 'bee']
            self.assertEqual(len({r['track_id'] for r in bees if r['detected']}), 2 if moving else 1)
            self.assertFalse([r for r in bees if not r['detected'] and r['frame'] > 10])
            self.assertEqual(a._hornet_occlusion_recovery_limit(), 50)

    def test_identity_memory_expiry_and_narrow_position_gate(self):
        self.a.modules['dormant_static_relink'] = False
        sid = self.seed()
        self.a.track_memory[sid]['hornet_occl_anchor_frame'] = 4
        self.retire(sid, 60)
        self.assertIsNone(self.a._try_dormant_static_relink(100, detection(x=260), set()))
        self.assertIsNone(self.a._try_dormant_static_relink(305, detection(), set()))
        self.assertFalse(self.a.dormant_tracks)

    def test_suppression_and_species_switches(self):
        sid = self.seed()
        self.a._update_track(sid, detection(), self.frame, 5)
        det = detection(raw=20)
        self.assertTrue(self.a._is_likely_duplicate_new_detection(det, {sid}, 5))
        self.a.modules["duplicate_suppression"] = False
        self.assertFalse(self.a._is_likely_duplicate_new_detection(det, {sid}, 5))
        boxes = np.array([det["box"], det["box"]])
        self.assertEqual(len(self.a.custom_nms(boxes, [10, 20], [0, 0], [.9, .8], .6)), 2)
        self.a.modules["species_rules"] = False
        self.assertEqual(self.a._effective_det_cls(detection(cls=1, conf=.5), 0), 1)
        self.a.modules["hornet_occlusion"] = False
        self.assertFalse(self.a._should_hold_bee_occlusion({}, 5, []))

    def test_interpolation_cap_boundary_and_drop_cap(self):
        self.a.modules["gap_interpolation"] = True
        for source, cap in (("interp", 6), ("drop_interp", 50)):
            for gap in (cap, cap + 1):
                rows = []
                details = {f: {"data": [], "motion_arrows": []} for f in range(1, gap + 3)}
                self.a._retrofit_interpolation_sequence(rows, details, "v", 1, 1, "bee",
                                                       1, detection()["box"], gap + 2, detection(y=160)["box"], source)
                self.assertEqual(len(rows), gap if gap <= cap else 0)

    def test_long_static_gap_keeps_id_without_synthetic_rows(self):
        for cls in (0,):
            frames = [[detection(cls=cls)] for _ in range(4)] + [[] for _ in range(16)] + [[detection(cls=cls, raw=20)] for _ in range(4)]
            _, Default, _ = run_frames(frames)
            _, revised, _ = run_frames(frames, load_config("revised"))
            self.assertEqual(len({r["track_id"] for r in Default if r["detected"]}), 2)
            self.assertEqual(len({r["track_id"] for r in revised if r["detected"]}), 1)
            self.assertFalse([r for r in revised if 4 < r["frame"] < 21])

    def test_long_moving_gap_gets_new_id(self):
        frames = [[detection(x=120 + 15*f)] for f in range(4)] + [[] for _ in range(16)] + [[detection(x=165, raw=20)] for _ in range(4)]
        _, rows, _ = run_frames(frames, load_config("revised"))
        self.assertEqual(len({r["track_id"] for r in rows if r["detected"]}), 2)

    def test_static_gap_beyond_ordinary_window_and_memory_expiry(self):
        for gap, expected_ids in ((80, 1), (305, 2)):
            frames = [[detection()] for _ in range(4)] + [[] for _ in range(gap)] + [[detection(raw=20)] for _ in range(4)]
            _, rows, _ = run_frames(frames, load_config("revised"))
            self.assertEqual(len({r["track_id"] for r in rows if r["detected"]}), expected_ids)
            self.assertFalse([r for r in rows if 4 < r["frame"] < gap + 5])

    def test_hornet_memory_is_separate_from_static_memory_and_hold(self):
        self.a.modules["dormant_static_relink"] = False
        sid = self.seed()
        mem = self.a.track_memory[sid]
        mem["hornet_occl_anchor_frame"] = 4
        self.retire(sid, 60)
        self.assertIn(sid, self.a.dormant_tracks)
        self.assertEqual(self.a._try_dormant_static_relink(200, detection(raw=20), set()), sid)
        self.a.modules["capped_interpolation"] = False
        rows = [dict(track_id=sid, frame=100, detected=0)]
        self.a._cap_missing_interpolation([], {}, rows, 100)
        self.assertEqual(rows, [])
        self.assertFalse(self.a._should_hold_bee_occlusion(mem, 400, [detection(cls=1)]))

    def test_two_current_candidates_cannot_claim_one_dormant_id(self):
        sid = self.seed()
        self.retire(sid)
        first, second = detection(raw=20), detection(x=205, raw=21)
        self.assertIsNone(self.a._try_dormant_static_relink(80, first, set(), [first, second]))

    def test_hornet_covered_long_gap_has_no_phantom_bee_positions(self):
        frames = [[detection()] for _ in range(4)]
        frames += [[detection(cls=1, raw=90)] for _ in range(80)]
        frames += [[detection(raw=20)] for _ in range(4)]
        _, rows, _ = run_frames(frames, load_config("revised"))
        self.assertFalse([r for r in rows if r["class"] == "bee" and not r["detected"] and 4 < r["frame"] < 85])

    def test_short_gap_and_drop_relink(self):
        for y in (120, 160):
            frames = [[detection()] for _ in range(4)] + [[], []] + [[detection(y=y, raw=20)] for _ in range(4)]
            _, rows, _ = run_frames(frames, load_config("revised", {"modules": {"gap_interpolation": True}}), empty_rois=y != 120)
            self.assertEqual(len({r["track_id"] for r in rows if r["detected"]}), 1)
            self.assertEqual({r["frame"] for r in rows if not r["detected"]}, {5, 6})
            if y == 160:
                self.assertEqual({r["source"] for r in rows if not r["detected"]}, {"drop_interp"})


class DefaultBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(engine.__file__).parent
        result = subprocess.run(["git", "show", "50ebf75:detection_engine.py"], cwd=root,
                                capture_output=True, text=True, encoding="utf-8")
        if result.returncode:
            raise unittest.SkipTest("Checkpoint 50ebf75 is unavailable")
        old = types.ModuleType("detection_engine_checkpoint")
        old.__file__ = str(root / "inference_engine.py")
        # Supply identical frame IDs/payloads, bypassing only the old input thread.
        # All checkpoint matching, lifecycle and postprocessing code is untouched.
        tree = ast.parse(result.stdout)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == 'tracked_frame_batches':
                node.body = ast.parse('yield from self._fixture_stream').body
        exec(compile(ast.fix_missing_locations(tree), old.__file__, "exec"), old.__dict__)
        cls.old = old.BeeBehaviorAnalyzer

    def test_Default_rows_equal_checkpoint_for_lifecycle_sequences(self):
        fixtures = [
            [[detection()] for _ in range(5)],
            [[detection()]],
            [[detection()] for _ in range(4)] + [[], []] + [[detection(raw=20)] for _ in range(4)],
            [[detection()] for _ in range(4)] + [[], []] + [[detection(y=180, raw=20)] for _ in range(4)],
            [[detection()] for _ in range(4)] + [[] for _ in range(16)] + [[detection(raw=20)] for _ in range(4)],
            [[detection(), detection(x=201, raw=20, conf=.8)] for _ in range(4)],
            [[detection(cls=1)] for _ in range(4)] + [[], []] + [[detection(cls=1, raw=20)] for _ in range(4)],
        ]
        for index, frames in enumerate(fixtures):
            with self.subTest(sequence=index):
                _, old_rows, _ = run_frames(frames, cls=self.old)
                _, rows, _ = run_frames(frames)
                pd.testing.assert_frame_equal(pd.DataFrame(old_rows), pd.DataFrame(rows))

    def test_Default_long_drop_interpolation_keeps_old_fallback(self):
        for cls in (self.old, engine.BeeBehaviorAnalyzer):
            kwargs = {"postprocess_config": json.loads((Path(__file__).parent / 'fixtures/legacy_postprocess.json').read_text(encoding='utf-8'))} if cls is engine.BeeBehaviorAnalyzer else {}
            a = cls("", {}, load_model=False, **kwargs)
            a._configure_temporal_windows(25)
            rows = []
            details = {f: {"data": [], "motion_arrows": []} for f in range(1, 61)}
            a._retrofit_interpolation_sequence(rows, details, "v", 1, 1, "bee", 1,
                                               detection()["box"], 60, detection()["box"], "drop_interp")
            self.assertEqual(len(rows), 58)
            self.assertEqual({r["source"] for r in rows}, {"interp"})


if __name__ == "__main__":
    unittest.main()
