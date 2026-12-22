import contextlib
import io
import json
import shutil
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

import inference.inference_engine as engine
from inference.inference_config import load_config
from inference.postprocess_lab import FeatureCache, ReplayInputs, ReplayService, file_hash
from inference.raw_inference_cache import RawCacheWriter, read_metadata
import test_inference_cache_pipeline as fixtures


class LabServiceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CachePipelineTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        with contextlib.redirect_stdout(io.StringIO()):
            self.fixture.run_capture()
        self.service = ReplayService()
        self.addCleanup(self.service.close)
        self.request = dict(request_id=1, raw_cache=str(self.fixture.cache), mode='full',
                            config=load_config('Default'), output_root=str(self.root / 'lab'))

    def read_result(self, result):
        with contextlib.closing(sqlite3.connect(result['result_path'])) as db:
            rows = [json.loads(r[0]) for r in db.execute('SELECT data FROM preview_rows')]
        return pd.DataFrame(rows)[engine.CSV_COLUMN_ORDER]

    def test_full_preview_export_and_original_replay_match(self):
        original_hash = file_hash(self.fixture.cache)
        with contextlib.redirect_stdout(io.StringIO()):
            rows, _, _ = self.fixture.analyzer(False).process_video(
                str(self.fixture.video), replay_cache=self.fixture.cache, show_progress=False)
        result = self.service.run(self.request)
        self.assertEqual(result['result_path'],result['result'])
        self.assertEqual(list(Path(result['result']).parent.iterdir()),[Path(result['result'])])
        expected = engine._csv_dataframe(rows).reset_index(drop=True)
        actual = self.read_result(result).reset_index(drop=True)
        pd.testing.assert_frame_equal(expected, actual, check_dtype=False, check_exact=True)
        from core.annotation_store import load_annotations
        csv = load_annotations(result['result'])[0][engine.CSV_COLUMN_ORDER]
        pd.testing.assert_frame_equal(csv, actual, check_dtype=False)
        self.assertEqual(original_hash, file_hash(self.fixture.cache))
        with contextlib.closing(sqlite3.connect(result['result_path'])) as db:
            metadata = json.loads(db.execute("SELECT value FROM meta WHERE key='result'").fetchone()[0])
        self.assertEqual(metadata, result)

    def test_replay_uses_saved_point_roles_and_filter_without_overwriting_raw(self):
        from ui.inference_controller import cache_metadata
        from core.annotation_store import metadata
        profiles = {'["0","1"]': dict(roles=['thorax','head'], labels=['胸','头'])}
        roi = dict(schema='annotation-reviewer.roi', version=1, enabled=True,
                   video=dict(width=160, height=120),
                   shapes=[dict(type='circle', op='include', center=[70,65], radius=14)])
        first = self.service.run(dict(self.request, pose_profiles=profiles, inference_roi=roi))
        path = first['result_path']
        raw = read_metadata(path)
        self.assertFalse(raw.get('pose_profiles'))
        self.assertFalse(raw.get('inference_roi'))
        self.assertEqual(cache_metadata(path)['pose_profiles'], profiles)
        second = self.service.run(dict(self.request, raw_cache=path))
        self.assertEqual(metadata(second['result'])['pose_profiles'], profiles)
        self.assertEqual(second['inference_roi'], roi)
        self.assertEqual(read_metadata(second['result']), raw)
        pd.testing.assert_frame_equal(self.read_result(first), self.read_result(second), check_exact=True)
        reset = self.service.run(dict(self.request, raw_cache=path, pose_profiles={},
                                      inference_roi=dict(roi, enabled=False)))
        self.assertEqual(reset['pose_profiles'], {})
        self.assertGreater(reset['row_count'], first['row_count'])
        self.assertEqual(read_metadata(path), raw)

    def test_warm_repeat_reuses_inputs_not_identity_state(self):
        first = self.service.run(self.request)
        inputs = self.service.inputs
        with patch.object(inputs.features, 'images', side_effect=AssertionError('Warm replay decoded pixels')):
            second = self.service.run(dict(self.request, request_id=2))
        self.assertIs(self.service.inputs, inputs)
        self.assertGreater(second['feature_hits'], 0)
        self.assertEqual(second['feature_misses'], 0)
        pd.testing.assert_frame_equal(self.read_result(first), self.read_result(second), check_exact=True)

    def test_local_result_contains_only_selected_range(self):
        result = self.service.run(dict(self.request, mode='local', start=3, end=7))
        self.assertIsNone(result['csv'])
        self.assertEqual((result['compute_start'], result['compute_end']), (1, 12))
        self.assertTrue(self.read_result(result)['frame'].between(3, 7).all())

    def test_suppressed_raw_observations_remain_diagnosable(self):
        with patch.object(engine.BeeBehaviorAnalyzer, '_is_likely_duplicate_new_detection', return_value=True):
            result = self.service.run(self.request)
        with contextlib.closing(sqlite3.connect(result['result_path'])) as db:
            events = [json.loads(row[0]) for row in db.execute('SELECT data FROM postprocess_events')]
        suppressed = [event for event in events if event['route']=='suppressed_observation']
        self.assertTrue(suppressed)
        self.assertTrue(all(event['det_index'] >= 0 for event in suppressed))
        self.assertTrue(all('duplicate_overlap' in event['rejection_reason'] for event in suppressed))
        self.assertEqual(result['row_count'], 0)

    def test_cancel_does_not_publish_result(self):
        with self.assertRaises(KeyboardInterrupt):
            self.service.run(self.request, cancelled=lambda: True)
        self.assertFalse(list((self.root / 'lab').glob('run-*')))

    def test_relocated_video_requires_content_identity(self):
        copy = self.root / 'copy.avi'
        shutil.copyfile(self.fixture.video, copy)
        inputs = ReplayInputs(self.fixture.cache, self.root / 'features', video=copy)
        inputs.dispose()
        # Same length, but changed content must be rejected before decoding.
        with copy.open('r+b') as stream:
            stream.seek(-1, 2)
            value = stream.read(1)
            stream.seek(-1, 2)
            stream.write(bytes([value[0] ^ 1]))
        with self.assertRaisesRegex(ValueError, 'byte-identical'):
            ReplayInputs(self.fixture.cache, self.root / 'features', video=copy)

    def test_interrupted_prefix_remains_readable(self):
        cache = self.root / 'interrupted.sqlite'
        with contextlib.closing(RawCacheWriter(cache)) as writer:
            writer.update_metadata({k: v for k, v in read_metadata(self.fixture.cache).items()
                                    if k not in ('last_frame', 'frame_count', 'state', 'complete', 'detection_count')})
            for frame in range(1, 5):
                writer.add_frame(frame, dict(xywh=[], id=[], cls=[], conf=[]))
            writer.finish('interrupted')
        result = self.service.run(dict(self.request, raw_cache=str(cache)))
        self.assertEqual(result['last_frame'], 4)
        self.assertEqual(result['cache_state'], 'interrupted')
        self.assertEqual(result['row_count'], 0)

    def test_frame_cache_limit_and_random_access_alignment(self):
        inputs = ReplayInputs(self.fixture.cache, self.root / 'features', frame_cache_mib=1)
        try:
            cap = cv2.VideoCapture(str(self.fixture.video))
            expected = []
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                expected.append(frame)
            cap.release()
            for number in (1, 12, 3, 4, 10, 1):
                np.testing.assert_array_equal(inputs.image(number), expected[number-1])
            self.assertLessEqual(inputs.frame_bytes, 1024*1024)
        finally:
            inputs.dispose()

    def test_daemon_reports_progress_and_only_latest_result(self):
        worker = Path(__file__).resolve().parents[1] / 'inference' / 'inference_worker.py'
        process = subprocess.Popen([sys.executable, '-B', str(worker), '--lab-serve'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8')
        messages = queue.Queue()
        def consume():
            for line in process.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    pass
        thread = threading.Thread(target=consume, daemon=True)
        thread.start()
        try:
            for number in (1, 2):
                process.stdin.write(json.dumps(dict(self.request, op='run', request_id=number))+'\n')
            process.stdin.flush()
            events = []
            deadline = time.monotonic()+45
            while time.monotonic() < deadline:
                try:
                    event = messages.get(timeout=max(.01,deadline-time.monotonic()))
                except queue.Empty:
                    self.fail(f'Worker timeout: exit={process.poll()}, events={events}')
                events.append(event)
                if event.get('event') == 'error':
                    self.fail(f'Worker error: {event}')
                if event.get('event')=='result' and event.get('request_id')==2:
                    break
            self.assertTrue(any(e['event']=='progress' and e['request_id']==2 for e in events), events)
            self.assertEqual([e['request_id'] for e in events if e['event']=='result'], [2])
            process.stdin.write('{"op":"close"}\n')
            process.stdin.flush()
            self.assertEqual(process.wait(timeout=10), 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            process.stdin.close()
            thread.join(timeout=2)
            process.stdout.close()


class FeatureTests(unittest.TestCase):
    def test_features_equal_uncached_engine_and_invalidate_namespace(self):
        rng = np.random.default_rng(42)
        frames = {i: rng.integers(0, 256, (144, 640, 3), dtype=np.uint8) for i in range(1, 5)}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'features.sqlite'
            cache = FeatureCache(path, 'first-video', frames.__getitem__)
            try:
                analyzer = engine.BeeBehaviorAnalyzer('', {}, load_model=False)
                for number, image in frames.items():
                    self.assertEqual(cache.blur(number, image), analyzer.estimate_blur(image))
                    self.assertEqual(cache.motion(number, image), analyzer._estimate_camera_motion(image))
                self.assertEqual(cache.misses, 8)
                expected, bounds = analyzer.extract_roi(frames[1], 300.1, 80.2, 30.5, 28.3, 6)
                for _ in range(2):
                    actual, cached_bounds = cache.roi(1, 300.1, 80.2, 30.5, 28.3, 6)
                    np.testing.assert_array_equal(actual, expected)
                    self.assertEqual(cached_bounds, bounds)
                self.assertEqual(cache.misses, 9)
                cache.roi(1, 300.1, 80.2, 30.5, 28.3, 7)
                self.assertEqual(cache.misses, 10)
            finally:
                cache.close()
            other = FeatureCache(path, 'different-video', frames.__getitem__)
            try:
                other.blur(1, frames[1])
                self.assertEqual(other.hits, 0)
            finally:
                other.close()


if __name__ == '__main__':
    unittest.main()
