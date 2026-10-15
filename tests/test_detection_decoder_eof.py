import io
import sys
import unittest
from unittest.mock import patch

import cv2
import detection.detection_engine as engine
from detection.raw_detection_cache import read_metadata
import test_detection_cache_pipeline as fixtures


class DecoderEOFTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CachePipelineTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def capture(self, code=0, tail=b''):
        class Process:
            def __init__(self):
                self.stdout = io.BytesIO(bytes(160*120*3*12) + tail)
                self.stderr = io.BytesIO(b'decoder error' if code else b'')
                self.returncode = code
            def poll(self): return self.returncode
            def wait(self, timeout=None): return self.returncode
            def terminate(self): self.returncode = -15
            def kill(self): self.returncode = -9

        actual_capture = cv2.VideoCapture
        class EstimatedCapture:
            def __init__(self, path): self.cap = actual_capture(path)
            def get(self, key):
                return 100 if key == cv2.CAP_PROP_FRAME_COUNT else self.cap.get(key)
            def __getattr__(self, key): return getattr(self.cap, key)

        with patch.object(engine.cv2, 'VideoCapture', EstimatedCapture), \
             patch.object(engine, '_auto_ffmpeg_codec', return_value=(None, 'mjpeg')), \
             patch.object(engine.subprocess, 'Popen', return_value=Process()):
            return self.fixture.run_capture(raw_only=True, decode_backend='ffmpeg',
                ffmpeg_path=sys.executable, ffprobe_path=sys.executable)

    def test_clean_eof_uses_decoded_count_not_estimate(self):
        self.capture()
        metadata = read_metadata(self.fixture.cache)
        self.assertEqual(metadata['estimated_total_frames'], 100)
        self.assertEqual(metadata['total_frames'], 12)
        self.assertEqual(metadata['last_frame'], 12)
        self.assertTrue(metadata['decoder_verified_eof'])
        self.assertTrue(metadata['complete'])

    def test_decoder_failure_after_frames_is_not_success(self):
        with self.assertRaisesRegex(RuntimeError, 'FFmpeg decode failed'):
            self.capture(code=1)
        self.assertFalse(read_metadata(self.fixture.cache)['complete'])

    def test_partial_frame_is_not_a_clean_eof(self):
        with self.assertRaisesRegex(RuntimeError, 'truncated=True'):
            self.capture(tail=b'broken frame')
        self.assertFalse(read_metadata(self.fixture.cache)['complete'])


if __name__ == '__main__':
    unittest.main()
