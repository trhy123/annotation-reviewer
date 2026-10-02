import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from concurrent.futures import Future

import cv2
import numpy as np
from media.video_frame_reader import OrdinalVideoCapture
from media.video_pts_index import VideoPtsIndex,load_or_build_video_pts_index,_hidden_subprocess_kwargs


class OrdinalDecoderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise unittest.SkipTest('FFmpeg/ffprobe required for codec integration checks')
        cls.folder=tempfile.TemporaryDirectory()
        cls.path=Path(cls.folder.name)/'gap.mkv'
        subprocess.run(['ffmpeg','-y','-v','error','-f','lavfi','-i','testsrc2=size=64x48:rate=25:duration=2.4',
            '-vf',"setpts='PTS+if(gte(N,30),0.76/TB,0)'",'-fps_mode','passthrough','-c:v','ffv1',str(cls.path)],
            check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**_hidden_subprocess_kwargs())
        raw=cv2.VideoCapture(str(cls.path));cls.pictures=[]
        while True:
            ok,image=raw.read()
            if not ok:break
            cls.pictures.append(image)
        raw.release()
        cls.index=load_or_build_video_pts_index(cls.path,ffprobe_path=shutil.which('ffprobe'),nominal_fps=25,expected_frames=79)

    @classmethod
    def tearDownClass(cls):cls.folder.cleanup()

    def test_gap_does_not_add_any_frame_or_renumber_later_pictures(self):
        self.assertEqual(len(self.pictures),60)
        self.assertEqual(self.index.frame_count,60)
        self.assertGreater(self.index.pts[30]-self.index.pts[29],.7)
        reader=OrdinalVideoCapture(self.path)
        try:
            for frame in (31,32,30,1,50,49,60,29,31):
                np.testing.assert_array_equal(reader.read_frame(frame),self.pictures[frame-1])
            self.assertIsNone(reader.read_frame(61))
            self.assertEqual(reader.get(cv2.CAP_PROP_FRAME_COUNT),60)
            self.assertFalse(reader.fallback_reason)
        finally:reader.release()

    def test_preferred_ffmpeg_sequential_output_has_same_ordinals(self):
        reader=OrdinalVideoCapture(self.path,prefer_ffmpeg=True)
        try:
            for expected in self.pictures:
                ok,image=reader.read();self.assertTrue(ok)
                np.testing.assert_array_equal(image,expected)
            self.assertEqual(reader.get(cv2.CAP_PROP_POS_FRAMES),60)
            self.assertFalse(reader.read()[0])
        finally:reader.release()

    def test_ambiguous_pts_falls_back_to_counting_without_cv_random_seek(self):
        index=VideoPtsIndex(str(self.path),self.index.pts,25,True,(None,)*60,())
        with patch('media.video_frame_reader.load_or_build_video_pts_index',return_value=index):
            reader=OrdinalVideoCapture(self.path)
            try:
                for frame in (45,3,46):
                    np.testing.assert_array_equal(reader.read_frame(frame),self.pictures[frame-1])
                self.assertFalse(reader.seekable)
                self.assertIsNone(reader.process)
            finally:reader.release()

    def test_frame_records_without_pts_preserve_ordinal_membership(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'unknown.mp4';path.write_bytes(b'not decoded')
            output=json.dumps({'frames':[{'key_frame':1,'best_effort_timestamp_time':'10'}, {},
                                         {'best_effort_timestamp_time':'10.8'}]})
            with patch('media.video_pts_index._run_probe',return_value=SimpleNamespace(returncode=0,stdout=output,stderr='')):
                index=load_or_build_video_pts_index(path,ffprobe_path='ffprobe',nominal_fps=25,expected_frames=500)
            self.assertEqual(index.frame_count,3)
            self.assertEqual(index.raw_pts,(10.,None,10.8))
            self.assertFalse(index.seekable)

    def test_preview_seek_and_step_do_not_wait_for_a_cold_index(self):
        future = Future()
        with patch('media.video_frame_reader.request_video_pts_index', return_value=future):
            reader = OrdinalVideoCapture(self.path, preview=True)
        try:
            with patch.object(reader, '_index', side_effect=AssertionError('Preview waited for full indexing')):
                for label in (1, 50, 51, 20, 50):
                    image = reader.read_frame(label)
                    self.assertFalse(future.done())
                    ordinal = reader.timeline.mapper(self.index)(reader.timeline.reference(label))
                    np.testing.assert_array_equal(image, self.pictures[ordinal-1])
            future.set_result(self.index)
            reader.timeline.activate()
            np.testing.assert_array_equal(reader.read_frame(50), self.pictures[49])
        finally:
            reader.release()


if __name__=='__main__':unittest.main()
