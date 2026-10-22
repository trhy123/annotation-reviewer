import json
import shutil
import struct
import subprocess
import tempfile
import time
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
    def test_runtime_decoder_details_follow_ffmpeg_output_and_hardware_fallback(self):
        cap=OrdinalVideoCapture.__new__(OrdinalVideoCapture)
        info={}
        cap._note_decoder_log('[h264 @ 1234] Using auto hwaccel type d3d11va with new default device.',info)
        cap._note_decoder_log('  Stream #0:0 -> #0:0 (h264 (native) -> rawvideo (native))',info)
        self.assertEqual(info,dict(hwaccel='d3d11va',codec='h264'))
        cap._note_decoder_log('  Stream #0:0: h264 (native) -> rawvideo (native)',info)
        self.assertEqual(info,dict(hwaccel='d3d11va',codec='h264'))
        cap._note_decoder_log('Auto hwaccel disabled: no device found.',info)
        self.assertEqual(info['hwaccel'],'none')
        cap._note_decoder_log('  Stream #0:0: h264 (h264_cuvid) -> rawvideo (native)',info)
        self.assertEqual(info,dict(hwaccel='cuda',codec='h264_cuvid'))

    def test_hardware_frame_format_uses_d3d11_for_d3d11va(self):
        from media.decoding import ffmpeg_hwaccel_args
        self.assertEqual(ffmpeg_hwaccel_args('d3d11va'),
                         ['-hwaccel','d3d11va','-hwaccel_output_format','d3d11'])
        self.assertEqual(ffmpeg_hwaccel_args('cuda'),
                         ['-hwaccel','cuda','-hwaccel_output_format','cuda'])
        self.assertEqual(ffmpeg_hwaccel_args('auto'),['-hwaccel','auto'])
        self.assertEqual(ffmpeg_hwaccel_args('none'),[])
        self.assertEqual(ffmpeg_hwaccel_args('videotoolbox'),['-hwaccel','videotoolbox'])

    def test_exact_sequential_requests_preserve_the_idle_capture(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder
        received=[];ready=Event()
        class Capture:
            cancelled=None;frame=0
            def isOpened(self):return True
            def set(self,prop,value):self.frame=int(value)
            def get(self,prop):return self.frame
            def read(self):
                self.frame+=1
                return True,np.full((8,8,3),self.frame,np.uint8)
            def release(self):pass
        with patch('workers.decoding.open_video_capture',return_value=Capture()) as opened:
            decoder=ExactPausedFrameDecoder(lambda *result:(received.append(result),ready.set()))
            try:
                with patch.object(decoder,'_interrupt_decode',wraps=decoder._interrupt_decode) as interrupted:
                    for frame in (1,2,3):
                        ready.clear();decoder.request(frame,'video.mkv',frame)
                        self.assertTrue(ready.wait(1))
                    interrupted.assert_not_called()
                self.assertEqual(opened.call_count,1)
                self.assertEqual([item[1] for item in received],[1,2,3])
            finally:decoder.close()

    def test_nearby_coalesced_target_reuses_active_decode_and_publishes_latest(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder
        started=Event();release=Event();ready=Event();received=[]
        class Capture:
            cancelled=None;frame=0
            def isOpened(self):return True
            def set(self,prop,value):self.frame=int(value)
            def get(self,prop):return self.frame
            def read(self):
                self.frame+=1
                if self.frame==1:
                    started.set();release.wait(1)
                    if self.cancelled():raise InterruptedError()
                return True,np.full((8,8,3),self.frame,np.uint8)
            def release(self):pass
        with patch('workers.decoding.open_video_capture',return_value=Capture()) as opened:
            decoder=ExactPausedFrameDecoder(lambda *item:(received.append(item[:2]),ready.set()))
            try:
                decoder.request(1,'video.mkv',1);self.assertTrue(started.wait(1))
                decoder.request(2,'video.mkv',2);release.set()
                self.assertTrue(ready.wait(1))
                self.assertEqual(received,[(2,2)])
                self.assertEqual(opened.call_count,1)
            finally:release.set();decoder.close()

    def test_short_forward_skips_reuse_one_verified_pipe(self):
        reader=OrdinalVideoCapture(self.path,prefer_ffmpeg=True)
        try:
            with patch.object(reader,'_start_pipe',wraps=reader._start_pipe) as starts, \
                    patch.object(reader,'_pipe_read',wraps=reader._pipe_read) as reads:
                for frame in (25,31,36):
                    np.testing.assert_array_equal(reader.read_frame(frame),self.pictures[frame-1])
                self.assertEqual(starts.call_count,1)
                self.assertEqual(reads.call_count,12)
        finally:reader.release()

    def test_close_seek_retries_safe_margin_when_it_lands_after_target(self):
        reader=OrdinalVideoCapture(self.path,prefer_ffmpeg=True)
        actual_read=reader._pipe_read
        attempts=[]
        def read():
            if not attempts:
                attempts.append('late')
                return 32,self.pictures[31]
            return actual_read()
        try:
            with patch.object(reader,'_pipe_read',side_effect=read), \
                    patch.object(reader,'_start_pipe',wraps=reader._start_pipe) as starts:
                np.testing.assert_array_equal(reader.read_frame(31),self.pictures[30])
                self.assertEqual([call.kwargs['seek_margin'] for call in starts.call_args_list],[.05,1.])
                self.assertFalse(reader.fallback_reason)
                np.testing.assert_array_equal(reader.read_frame(1),self.pictures[0])
                self.assertEqual(starts.call_args.kwargs['seek_margin'],1.)
        finally:reader.release()

    def test_reverse_blocks_match_every_ordinal_across_a_timestamp_gap(self):
        import queue
        import threading
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin()
        worker.decode_reverse_chunk_frames=16
        worker.decode_queue=queue.Queue()
        reader=OrdinalVideoCapture(self.path,prefer_ffmpeg=True,cache_limit_bytes=0)
        try:
            with patch.object(reader,'_start_pipe',wraps=reader._start_pipe) as starts:
                worker.stream_decoded_frames(reader,60,60,threading.Event(),worker.decode_queue,-1)
                self.assertEqual(starts.call_count,4)
            pictures=[]
            while not worker.decode_queue.empty():pictures.extend(worker.decode_queue.get_nowait())
            for frame,(ordinal,image) in zip(range(60,0,-1),pictures):
                self.assertEqual(ordinal,frame)
                np.testing.assert_array_equal(image,self.pictures[frame-1])
            self.assertEqual(len(pictures),60)
            self.assertTrue(worker.decode_queue.empty())
        finally:reader.release()

    def test_reverse_prefetch_decodes_next_block_before_current_block_is_consumed(self):
        import queue
        import threading
        from collections import OrderedDict
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin();worker.decode_reverse_chunk_frames=4
        worker.decode_queue=queue.Queue(maxsize=1)
        worker.decode_queue.reverse_slots=threading.BoundedSemaphore(2)
        worker.decode_queue.reverse_block_active=False
        worker.decoded_frame_buffer=OrderedDict();worker.current_frame=13
        worker.decode_buffer_limit=4
        stop=threading.Event();second=threading.Event();third=threading.Event()
        starts=[]
        class Capture:
            def set(self,prop,value):
                self.frame=int(value);starts.append(self.frame+1)
                if self.frame==0:third.set()
            def read(self):
                self.frame+=1
                if self.frame==8:second.set()
                return True,self.frame
        thread=threading.Thread(target=worker.stream_decoded_frames,
            args=(Capture(),12,12,stop,worker.decode_queue,-1))
        thread.start()
        try:
            self.assertTrue(second.wait(1))
            self.assertEqual(starts,[9,5])
            worker.drain_decode_queue()
            self.assertEqual(list(worker.decoded_frame_buffer),[12,11,10,9])
            self.assertFalse(third.wait(.05))
            for frame in range(12,8,-1):
                self.assertEqual(worker.take_decoded_frame(frame,direction=-1),(frame,frame))
                worker.current_frame=frame
            worker.drain_decode_queue()
            self.assertTrue(third.wait(1))
        finally:
            stop.set();thread.join(1);worker.clear_decode_queue()
        self.assertFalse(thread.is_alive())
        slots=worker.decode_queue.reverse_slots
        self.assertTrue(slots.acquire(blocking=False));self.assertTrue(slots.acquire(blocking=False))
        self.assertFalse(slots.acquire(blocking=False))

    def test_cancel_reverse_prefetch_releases_the_unpublished_block(self):
        import queue
        import threading
        from collections import OrderedDict
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin();worker.decode_reverse_chunk_frames=4
        worker.decode_queue=queue.Queue(maxsize=1)
        worker.decode_queue.reverse_slots=threading.BoundedSemaphore(2)
        worker.decode_queue.reverse_block_active=False
        worker.decoded_frame_buffer=OrderedDict()
        stop=threading.Event();second=threading.Event()
        class Capture:
            def set(self,prop,value):self.frame=int(value)
            def read(self):
                self.frame+=1
                if self.frame==4:second.set()
                return True,self.frame
        thread=threading.Thread(target=worker.stream_decoded_frames,
            args=(Capture(),8,8,stop,worker.decode_queue,-1))
        thread.start()
        try:self.assertTrue(second.wait(1))
        finally:stop.set();thread.join(1);worker.clear_decode_queue()
        self.assertFalse(thread.is_alive())
        slots=worker.decode_queue.reverse_slots
        self.assertTrue(slots.acquire(blocking=False));self.assertTrue(slots.acquire(blocking=False))
        self.assertFalse(slots.acquire(blocking=False))

    def test_decode_drain_keeps_unpresented_frames_and_applies_backpressure(self):
        import queue
        from collections import OrderedDict
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin()
        worker.decode_queue=queue.Queue()
        worker.decoded_frame_buffer=OrderedDict()
        worker.decode_buffer_limit=4
        worker.current_frame=0
        for frame in range(1,17):worker.decode_queue.put((frame,frame))
        worker.drain_decode_queue();worker.drain_decode_queue()
        self.assertEqual(list(worker.decoded_frame_buffer),[1,2,3,4])
        self.assertEqual(worker.decode_queue.qsize(),12)
        for frame in range(1,17):
            self.assertEqual(worker.take_decoded_frame(frame),(frame,frame))
            worker.current_frame=frame

    def test_reverse_buffer_consumption_preserves_descending_order(self):
        import queue
        from collections import OrderedDict
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin()
        worker.decode_queue=queue.Queue()
        worker.decoded_frame_buffer=OrderedDict()
        worker.decode_buffer_limit=4
        worker.current_frame=17
        for frame in range(16,0,-1):worker.decode_queue.put((frame,frame))
        for frame in range(16,0,-1):
            self.assertEqual(worker.take_decoded_frame(frame,direction=-1),(frame,frame))
            worker.current_frame=frame

    def test_full_resolution_pipeline_is_bounded_by_bytes(self):
        import queue
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin()
        worker.session=SimpleNamespace(video_path='video.mkv',width=3840,height=2160,max_frame=1000000)
        worker.decode_queue=queue.Queue(maxsize=240)
        worker.decode_queue_limit=240
        worker.decode_buffer_limit=480
        with patch.object(worker,'stop_decode_worker'),patch('workers.playback_decode.threading.Thread'):
            worker.start_decode_worker(900000,direction=-1)
        size=3840*2160*3
        self.assertLessEqual((worker.decode_queue.maxsize+worker.decode_active_buffer_limit)*size,256*1024*1024)
        self.assertLessEqual(worker.decode_reverse_chunk_frames*size,192*1024*1024)
        self.assertLessEqual(3*worker.decode_reverse_chunk_frames*size,576*1024*1024)
        self.assertEqual(worker.decode_direction,-1)

    def test_exact_decoder_cancels_obsolete_read_and_only_publishes_latest(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder
        started=Event();canceled=Event();received=[]
        class Capture:
            cancelled=None;frame=1
            def isOpened(self):return True
            def set(self,prop,value):self.frame=int(value)+1
            def get(self,prop):return self.frame
            def read(self):
                if self.frame==1:
                    started.set();deadline=time.monotonic()+2
                    while not self.cancelled() and time.monotonic()<deadline:time.sleep(.001)
                    if self.cancelled():
                        canceled.set();raise InterruptedError()
                return True,np.zeros((8,8,3),np.uint8)
            def release(self):pass
        with patch('workers.decoding.open_video_capture',side_effect=lambda path:Capture()):
            decoder=ExactPausedFrameDecoder(lambda generation,frame,*args:received.append((generation,frame)))
            try:
                decoder.request(1,'video.mkv',1);self.assertTrue(started.wait(.5))
                decoder.request(2,'video.mkv',50)
                self.assertTrue(canceled.wait(.5))
                deadline=time.monotonic()+1
                while not received and time.monotonic()<deadline:time.sleep(.001)
                self.assertEqual(received,[(2,50)])
            finally:decoder.close()

    def test_uncached_approximate_thumbnail_handles_timestamp_gap_without_identity_changes(self):
        from PySide6.QtCore import QCoreApplication
        from workers.seek_thumbnail import SeekThumbnailWorker
        app=QCoreApplication.instance() or QCoreApplication([])
        worker=SeekThumbnailWorker();results=[]
        worker.completed.connect(results.append)
        try:
            worker.submit(dict(document=(str(self.path),1),path=str(self.path),epoch=0,frame=31,width=64,height=48,
                               seconds=self.index.frame_to_pts(31),token=1,ffmpeg=shutil.which('ffmpeg'),ffprobe=shutil.which('ffprobe')))
            deadline=time.monotonic()+5
            while not results and time.monotonic()<deadline:
                app.processEvents();time.sleep(.005)
            self.assertTrue(results)
            self.assertNotIn('error',results[0])
            image=results[0]['image']
            self.assertEqual((image.width(),image.height()),(64,48))
            self.assertFalse(image.isNull())
        finally:
            worker.close()
            if worker.thread is not None:
                worker.thread.join(1)

    def test_canceled_ordinal_request_stops_before_reading(self):
        reader=OrdinalVideoCapture(self.path,cancelled=lambda:True)
        try:
            with self.assertRaises(InterruptedError):
                reader.read_frame(31)
            self.assertFalse(reader.cache)
        finally:
            reader.release()

    @classmethod
    def setUpClass(cls):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise unittest.SkipTest('FFmpeg/ffprobe required for codec integration checks')
        cls.folder=tempfile.TemporaryDirectory()
        cls.path=Path(cls.folder.name)/'gap.mkv'
        subprocess.run(['ffmpeg','-y','-v','error','-filter_complex',
            "testsrc2=size=64x48:rate=25:duration=2.4,setpts='PTS+if(gte(N,30),0.76/TB,0)'",
            '-fps_mode','passthrough','-c:v','ffv1','-pix_fmt','bgr0',str(cls.path)],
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
            self.assertEqual(reader.decoder_info,dict(codec='ffv1',hwaccel='none'))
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

    def test_preview_activation_counts_from_start_when_timestamps_are_unseekable(self):
        future = Future()
        index = VideoPtsIndex(str(self.path), self.index.pts, 25, True, (None,)*60, ())
        with patch('media.video_frame_reader.request_video_pts_index', return_value=future):
            reader = OrdinalVideoCapture(self.path, preview=True)
        try:
            reader.read_frame(20)
            future.set_result(index)
            reader.timeline.activate()
            for frame in (3, 45, 2):
                np.testing.assert_array_equal(reader.read_frame(frame), self.pictures[frame-1])
        finally:
            reader.release()

    def test_preview_activation_counts_from_start_when_verified_seek_fails(self):
        future = Future()
        with patch('media.video_frame_reader.request_video_pts_index', return_value=future):
            reader = OrdinalVideoCapture(self.path, preview=True)
        try:
            reader.read_frame(20)
            future.set_result(self.index)
            reader.timeline.activate()
            with patch.object(reader, '_start_pipe', side_effect=RuntimeError('Decoder unavailable')):
                for frame in (3, 45, 2):
                    np.testing.assert_array_equal(reader.read_frame(frame), self.pictures[frame-1])
        finally:
            reader.release()

    def test_damaged_mp4_samples_are_not_counted_as_decoded_pictures(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'damaged.mp4'
            encoded = subprocess.run(['ffmpeg', '-y', '-v', 'error', '-filter_complex',
                'testsrc2=size=64x48:rate=25:duration=4.8', '-c:v', 'libx264', '-g', '1',
                '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_hidden_subprocess_kwargs())
            if b'Unknown encoder' in encoded.stderr:
                self.skipTest('libx264 required for damaged MP4 regression')
            self.assertEqual(encoded.returncode, 0, encoded.stderr)
            command = ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                'packet=pos,size,pts_time,flags:stream=nb_frames,codec_name,field_order', '-of', 'json', str(path)]
            packets = json.loads(subprocess.check_output(command, **_hidden_subprocess_kwargs()))['packets']
            self.assertEqual(len(packets), 120)
            # Keep the sample table and packet flags intact, but replace one
            # late IDR slice with a header followed by a legal filler NAL.
            data = bytearray(path.read_bytes())
            position = int(packets[90]['pos'])
            end = position + int(packets[90]['size'])
            while position+4 < end:
                size = struct.unpack('>I', data[position:position+4])[0]
                if data[position+4] & 31 in (1, 5):
                    data[position:position+4] = struct.pack('>I', 1)
                    filler_size = size-5
                    data[position+5:position+9] = struct.pack('>I', filler_size)
                    data[position+9] = 12
                    data[position+10:position+4+size] = b'\xff'*(filler_size-1)
                    break
                position += 4+size
            else:
                self.fail('Generated MP4 did not contain the expected IDR slice')
            path.write_bytes(data)
            probed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                check=True, **_hidden_subprocess_kwargs())
            self.assertEqual(probed.stderr, b'')
            self.assertEqual(len(json.loads(probed.stdout)['packets']), 120)
            with patch('media.video_pts_index._cache_root', return_value=Path(folder)):
                index = load_or_build_video_pts_index(path, ffprobe_path=shutil.which('ffprobe'), nominal_fps=25, expected_frames=120)
            self.assertTrue(index.exact)
            self.assertEqual(index.frame_count, 119)


if __name__=='__main__':unittest.main()
