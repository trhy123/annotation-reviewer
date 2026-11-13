import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import media.video_pts_index as video_pts_index


class VideoPtsRetryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'video.mkv'
        self.path.write_bytes(b'video')
        self.index = video_pts_index.VideoPtsIndex(str(self.path), (0., .04), 25., True)

    def request(self, ffprobe='ffprobe'):
        return video_pts_index.request_video_pts_index(
            self.path, ffprobe_path=ffprobe, nominal_fps=25., expected_frames=2)

    def test_foreground_reader_marks_a_batch_index_as_shared(self):
        import threading
        release=threading.Event()
        def scan(*args,**kwargs):
            release.wait(3)
            return self.index
        with patch.object(video_pts_index,"_load_or_build_video_pts_index",side_effect=scan):
            background=video_pts_index.request_video_pts_index(self.path,ffprobe_path="ffprobe",nominal_fps=25,background=True)
            self.assertFalse(background.foreground_requested)
            shared=self.request()
            self.assertIs(shared,background)
            self.assertTrue(background.foreground_requested)
            release.set()
            self.assertIs(shared.result(3),self.index)

    def test_completed_background_queue_can_release_heavy_index_memory(self):
        with patch.object(video_pts_index, "_load_or_build_video_pts_index",return_value=self.index):
            future=video_pts_index.request_video_pts_index(self.path,ffprobe_path="ffprobe",nominal_fps=25,background=True)
            future.result(3)
            video_pts_index.release_background_index(future)
            with video_pts_index._index_jobs_lock:
                self.assertNotIn(future,video_pts_index._index_jobs.values())

    def test_failed_scan_retries_with_new_probe_and_success_stays_shared(self):
        with patch.object(video_pts_index, '_load_or_build_video_pts_index',
                          side_effect=[RuntimeError('temporary probe failure'), self.index]) as scan:
            failed = self.request('missing-ffprobe')
            with self.assertRaisesRegex(RuntimeError, 'temporary probe failure'):
                failed.result(3)
            retried = self.request('working-ffprobe')
            self.assertIsNot(retried, failed)
            self.assertIs(retried.result(3), self.index)
            self.assertIs(self.request('working-ffprobe'), retried)
            self.assertEqual(scan.call_count, 2)
            self.assertEqual(scan.call_args.kwargs['ffprobe_path'], 'working-ffprobe')

    def test_cancelled_queued_scan_is_replaced_and_never_executes(self):
        with patch.object(video_pts_index.threading, 'Thread') as thread, patch.object(
                video_pts_index, '_load_or_build_video_pts_index', return_value=self.index) as scan:
            cancelled = self.request()
            self.assertTrue(cancelled.cancel())
            retried = self.request()
            self.assertIsNot(retried, cancelled)
            self.assertIs(self.request(), retried)
            self.assertEqual(thread.call_count, 2)
            thread.call_args_list[0].kwargs['target']()
            scan.assert_not_called()
            thread.call_args_list[1].kwargs['target']()
            self.assertIs(retried.result(1), self.index)
            scan.assert_called_once()
            self.assertIs(self.request(), retried)


if __name__ == '__main__':
    unittest.main()
