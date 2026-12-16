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
    def test_qimage_owns_its_pixels_at_odd_width(self):
        from ui.image_helpers import bgr_to_qimage
        bgr = np.zeros((2, 10, 3), np.uint8)[:, ::2]
        bgr[1, 4] = [7, 19, 203]
        image = bgr_to_qimage(bgr)
        bgr[:] = 255
        self.assertEqual(image.pixelColor(4, 1).getRgb(), (203, 19, 7, 255))
        self.assertEqual(image.pixelColor(4, 0).getRgb(), (0, 0, 0, 255))

    def test_color_tags_and_manual_overrides_control_sdr_and_hdr(self):
        from media.color import source_color, ffmpeg_color_filter, mpv_color_options
        hdr=dict(width=3840,height=2160,pix_fmt="yuv420p10le",color_space="bt2020nc",
                 color_primaries="bt2020",color_transfer="smpte2084",color_range="tv",
                 side_data_list=[dict(max_content=1500)])
        settings=dict(source="auto",range="auto",hdr="auto",peak=0)
        info=source_color(hdr,settings)
        self.assertTrue(info["hdr"]);self.assertEqual(info["peak"],1500)
        self.assertEqual(mpv_color_options(settings,dict(width=1920,height=1080,color_transfer="bt709"))["vf"],"")
        shared=mpv_color_options(dict(settings,hdr="sdr"),hdr)
        self.assertIn("lavfi=[",shared["vf"])
        self.assertIn("gamma=srgb:light=display:sig-peak=1",shared["vf"])
        filters=ffmpeg_color_filter(hdr,settings)
        self.assertIn("format=gbrp16le,lut3d=",filters)
        self.assertEqual(filters,ffmpeg_color_filter(hdr,settings))
        self.assertNotEqual(filters,ffmpeg_color_filter(hdr,dict(settings,peak=1000)))
        self.assertIn("sig-peak=7.389163",mpv_color_options(settings,hdr)["vf"])
        filters=ffmpeg_color_filter(hdr,dict(source="bt709",range="full",hdr="auto"))
        self.assertNotIn("tonemap",filters)
        self.assertIn("in_color_matrix=bt709:in_range=pc",filters)
        self.assertEqual(source_color(dict(width=720,height=480),settings)["matrix"],"smpte170m")

    def test_pq_and_hlg_grey_ramps_follow_sdr_tone_curve(self):
        from media.color import ffmpeg_color_filter
        ffmpeg=shutil.which("ffmpeg")
        if not ffmpeg:self.skipTest("FFmpeg unavailable")
        x=np.linspace(0,1,256)
        pixels=np.repeat((x*65535).astype("<u2")[None,:,None],3,axis=2).repeat(8,axis=0)
        def hable(v):
            return (v*(.15*v+.05)+.004)/(v*(.15*v+.5)+.06)-.02/.3
        for transfer in ("smpte2084","arib-std-b67"):
            meta=dict(pix_fmt="rgb48le",color_range="pc",color_space="gbr",
                      color_primaries="bt2020",color_transfer=transfer)
            filters=ffmpeg_color_filter(meta,dict(source="auto",range="auto",hdr="auto",peak=1000))
            result=subprocess.run([ffmpeg,"-v","error","-f","rawvideo","-pixel_format","rgb48le",
                "-video_size","256x8","-i","pipe:0","-vf",filters,"-frames:v","1","-pix_fmt","bgr24",
                "-f","rawvideo","pipe:1"],input=pixels.tobytes(),capture_output=True,**_hidden_subprocess_kwargs())
            self.assertEqual(result.returncode,0,result.stderr.decode())
            output=np.frombuffer(result.stdout,np.uint8).reshape(8,256,3)[0,:,0]
            if transfer=="smpte2084":
                power=x**(1/78.84375)
                lum=(10000/203)*(np.maximum(power-.8359375,0)/(18.8515625-18.6875*power))**(1/.1593017578125)
            else:
                scene=np.where(x<=.5,x*x/3,(np.exp((x-.55991073)/.17883277)+.28466892)/12)
                lum=(1000/203)*scene**1.2
            linear=np.clip(hable(lum)/hable(1000/203),0,1)
            expected=255*np.where(linear<=.0031308,12.92*linear,1.055*linear**(1/2.4)-.055)
            self.assertLess(np.abs(output-expected).max(),4,transfer)

    def test_realtime_worker_coalesces_forward_targets_without_restarting(self):
        import queue
        import threading
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin();worker.decode_reverse_chunk_frames=64;worker.decode_catchup_frames=12
        output=worker.decode_queue=queue.Queue();output.realtime=True;output.latest_target=1
        class Capture:
            frame=0
            def set(self, prop, value):self.frame=int(value)
            def read(self):
                self.frame+=1
                if self.frame==3:output.latest_target=150
                return True,np.full((2,2,3),self.frame,np.uint8)
        worker.stream_decoded_frames(Capture(),1,152,threading.Event(),output,1)
        frames=[]
        while not output.empty():
            frame,image=output.get_nowait();frames.append(frame)
            self.assertTrue(np.all(image==frame))
        self.assertEqual(frames,[1,2,3,150,151,152])

    def test_reverse_prefills_then_skips_obsolete_blocks_without_tiny_slices(self):
        import queue
        import threading
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin();worker.decode_reverse_chunk_frames=64
        class Output(queue.Queue):
            realtime=True;latest_target=80;reverse_start_frames=8
            def put(self, block, **kwargs):
                super().put(block,**kwargs)
                self.latest_target=20
        output=worker.decode_queue=Output()
        class Capture:
            frame=0;index=SimpleNamespace(keyframes=(1,21,41,61))
            def set(self,prop,value):self.frame=int(value)
            def read(self):
                self.frame+=1
                return True,np.full((2,2,3),self.frame,np.uint8)
        worker.stream_decoded_frames(Capture(),80,80,threading.Event(),output,-1)
        first=output.get_nowait()
        self.assertEqual([f for f,_ in first],list(range(80,72,-1)))
        self.assertEqual([f for f,_ in output.get_nowait()],list(range(20,0,-1)))
        self.assertTrue(output.empty())

    def test_realtime_reverse_prefetch_reuses_each_keyframe_within_budget(self):
        import queue
        import threading
        from workers.playback_decode import Playback_DecodeMixin

        class Capture:
            index = SimpleNamespace(keyframes=(1, 31, 61, 91))

            def set(self, prop, position):
                self.frame = position

            def read(self):
                self.frame += 1
                return True, self.frame

        for budget in (7, 32):
            worker = Playback_DecodeMixin()
            worker.decode_reverse_chunk_frames = budget
            output = worker.decode_queue = queue.Queue()
            output.realtime = True
            output.latest_target = 96
            output.reverse_start_frames = 8
            worker.stream_decoded_frames(Capture(), 96, 96, threading.Event(), output, -1)
            blocks = list(output.queue)
            self.assertEqual([n for block in blocks for n, image in block], list(range(96, 0, -1)))
            self.assertLessEqual(max(map(len, blocks)), budget)
            if budget == 32:
                self.assertEqual(list(map(len, blocks)), [8, 28, 30, 30])

    def test_reverse_budget_is_reclamped_at_every_start_and_does_not_fill_the_budget(self):
        import queue
        from workers.playback_decode import Playback_DecodeMixin
        worker=Playback_DecodeMixin()
        worker.session=SimpleNamespace(video_path='video.mkv',width=3840,height=2160,max_frame=10000,fps=50)
        worker.decode_queue=queue.Queue(maxsize=240);worker.decode_buffer_limit=240
        worker.settings=SimpleNamespace(value=lambda key,default:8192)
        with patch.object(worker,'stop_decode_worker'),patch('workers.playback_decode.threading.Thread'), \
             patch('psutil.virtual_memory',return_value=SimpleNamespace(available=8*1024**3)):
            worker.start_decode_worker(9000,direction=-1)
            self.assertLess(worker.decode_reverse_memory_budget,2*1024**3)
            self.assertGreater(worker.decode_reverse_memory_budget,1024**3)
            self.assertLessEqual(3 * worker.decode_reverse_chunk_frames * 3840 * 2160 * 3,
                                 worker.decode_reverse_memory_budget)
            self.assertEqual(worker.decode_queue.reverse_start_frames, 38)
        with patch.object(worker,'stop_decode_worker'),patch('workers.playback_decode.threading.Thread'), \
             patch('psutil.virtual_memory',return_value=SimpleNamespace(available=1024**3)):
            worker.start_decode_worker(9000,direction=-1)
            self.assertEqual(worker.decode_reverse_memory_budget,3*3840*2160*3)
            self.assertEqual(worker.decode_reverse_chunk_frames,1)

    def test_raw_pipe_reads_are_bounded_and_preserve_partial_transfers(self):
        import io
        import queue
        from unittest.mock import Mock
        image=np.arange(1024*512*3,dtype=np.uint8).reshape(512,1024,3)
        requests=[]
        class Pipe(io.BytesIO):
            def readinto(self, target):
                requests.append(len(target))
                return super().readinto(target[:12345])
        reader=OrdinalVideoCapture(self.path,cache_limit_bytes=0)
        reader.index=VideoPtsIndex(str(self.path),(0.,),25,True,(0.,),(1,))
        reader.process=Mock(stdout=Pipe(image.tobytes()))
        reader._pipe_decoder_info={};reader.stamps=queue.Queue();reader.stamps.put(0.)
        try:
            with patch.object(reader,'cap') as cap:
                cap.get.side_effect=lambda prop:1024 if prop==cv2.CAP_PROP_FRAME_WIDTH else 512
                frame,decoded=reader._pipe_read()
            self.assertEqual(frame,1);np.testing.assert_array_equal(decoded,image)
            self.assertFalse(decoded.flags.writeable)
            self.assertGreater(len(requests),2)
            self.assertLessEqual(max(requests),1024**2)
        finally:
            reader.process=None;reader.release()

    def test_color_conversion_respects_tags_and_uses_the_hd_sd_fallback(self):
        from media.decoding import video_color_scale_options
        cases=[
            (dict(pix_fmt='yuv420p',width=1920,height=1080),'bt709','tv'),
            (dict(pix_fmt='yuv420p',width=720,height=576),'bt601','tv'),
            (dict(pix_fmt='yuv420p10le',width=3840,height=2160,color_space='bt709',color_range='pc'),'bt709','pc'),
            (dict(pix_fmt='yuvj420p',width=1920,height=1080,color_space='smpte170m'),'bt601','pc'),
        ]
        for stream,matrix,levels in cases:
            with self.subTest(stream=stream),patch('media.decoding.video_color_metadata',return_value=stream):
                self.assertEqual(video_color_scale_options(self.path,'ffprobe'),
                    f'in_color_matrix={matrix}:in_range={levels}:out_range=pc')

    def test_hardware_download_format_preserves_ten_bit_surfaces_and_color_tags(self):
        from unittest.mock import Mock
        reader=OrdinalVideoCapture(self.path,prefer_ffmpeg=True,
            input_args=['-hwaccel','d3d11va','-hwaccel_output_format','d3d11'],
            output_filter='hwdownload,format=nv12|p010le,format=bgr24,')
        reader.index=self.index
        stream=dict(pix_fmt='yuv420p10le',width=3840,height=2160,color_space='bt709',color_range='pc')
        try:
            with patch('media.decoding.video_color_metadata',return_value=stream), \
                 patch('media.video_frame_reader.subprocess.Popen') as launch:
                launch.return_value.poll.return_value=0
                reader._start_pipe(31)
                command=launch.call_args.args[0];filters=command[command.index('-vf')+1]
                self.assertIn('hwdownload,format=p010le,scale=',filters)
                self.assertIn('in_color_matrix=bt709:in_range=pc:out_range=pc',filters)
                self.assertNotIn('format=bgr24,scale=',filters)
                self.assertIn('-filter_threads',command)
        finally:reader.release()

    def test_prefetch_overlaps_presentation_without_publishing_an_unrequested_frame(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder
        ready = Event(); started = Event(); release = Event()
        received = []; reads = []
        class Capture:
            cancelled = None
            frame = 0
            def isOpened(self):return True
            def set(self, prop, value):self.frame = int(value)
            def get(self, prop):return self.frame
            def read(self):
                self.frame += 1
                reads.append(self.frame)
                if self.frame == 2:
                    started.set()
                    release.wait(2)
                return True, np.full((8, 8, 3), self.frame, np.uint8)
            def release(self):pass
        with patch('workers.decoding.open_video_capture', return_value=Capture()):
            decoder = ExactPausedFrameDecoder(lambda *result: (received.append(result), ready.set()))
            try:
                decoder.request(1, 'video.mkv', 1)
                self.assertTrue(ready.wait(1))
                decoder.prefetch('video.mkv', 2)
                self.assertTrue(started.wait(1))
                self.assertEqual([r[:2] for r in received], [(1, 1)])
                ready.clear()
                decoder.request(2, 'video.mkv', 2)
                release.set()
                self.assertTrue(ready.wait(1))
                self.assertEqual([r[:2] for r in received], [(1, 1), (2, 2)])
                self.assertEqual(reads, [1, 2])
                self.assertTrue(np.all(received[-1][2] == 2))
            finally:
                release.set()
                decoder.close()

    def test_explicit_navigation_replaces_queued_prefetch(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder
        ready = Event(); started = Event(); release = Event()
        received = []; reads = []
        class Capture:
            cancelled = None
            frame = 0
            def isOpened(self):return True
            def set(self, prop, value):self.frame = int(value)
            def get(self, prop):return self.frame
            def read(self):
                self.frame += 1
                reads.append(self.frame)
                if self.frame == 1:
                    started.set()
                    release.wait(2)
                return True, np.full((8, 8, 3), self.frame, np.uint8)
            def release(self):pass
        with patch('workers.decoding.open_video_capture', return_value=Capture()):
            decoder = ExactPausedFrameDecoder(lambda *result: (received.append(result), ready.set()))
            try:
                decoder.request(1, 'video.mkv', 1)
                self.assertTrue(started.wait(1))
                decoder.prefetch('video.mkv', 2)
                decoder.request(3, 'video.mkv', 8)
                release.set()
                self.assertTrue(ready.wait(1))
                self.assertEqual([r[:2] for r in received], [(3, 8)])
                self.assertEqual(reads, [1, 8])
            finally:
                release.set()
                decoder.close()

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
        cap._note_decoder_log('[D3D11VA @ 1234] Using device 10de:2b85 (NVIDIA GeForce RTX 5090).',info)
        self.assertEqual(info['device'],'NVIDIA GeForce RTX 5090')

    def test_hardware_frame_format_uses_d3d11_for_d3d11va(self):
        from media.decoding import ffmpeg_hwaccel_args
        self.assertEqual(ffmpeg_hwaccel_args('d3d11va'),
                         ['-hwaccel','d3d11va','-hwaccel_output_format','d3d11'])
        self.assertEqual(ffmpeg_hwaccel_args('cuda'),
                         ['-hwaccel','cuda','-hwaccel_output_format','cuda'])
        self.assertEqual(ffmpeg_hwaccel_args('auto'),['-hwaccel','auto'])
        self.assertEqual(ffmpeg_hwaccel_args('none'),[])
        self.assertEqual(ffmpeg_hwaccel_args('videotoolbox'),['-hwaccel','videotoolbox'])

    def test_backward_steps_can_use_verified_frames_while_the_previous_block_loads(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder
        started, release, ready = Event(), Event(), Event()
        received = []
        reader = OrdinalVideoCapture(self.path, prefer_ffmpeg=True)
        reader.seekable = True
        for i in range(20, 26):
            reader._remember(i, self.pictures[i-1])
        def read(frame):
            if frame < 20:
                started.set()
                release.wait(3)
            return self.pictures[frame-1]
        with patch('workers.decoding.open_video_capture', return_value=reader), patch.object(reader, 'read_frame', read):
            decoder = ExactPausedFrameDecoder(lambda *item: (received.append(item), ready.set()))
            try:
                for i in (25, 24):
                    ready.clear()
                    decoder.request(i, self.path, i)
                    self.assertTrue(ready.wait(1))
                self.assertTrue(started.wait(1))
                for i in (23, 22, 21, 20):
                    ready.clear()
                    decoder.request(i, self.path, i)
                    self.assertTrue(ready.wait(.5))
                    np.testing.assert_array_equal(received[-1][2], self.pictures[i-1])
                self.assertEqual([r[1] for r in received], [25, 24, 23, 22, 21, 20])
                self.assertLessEqual(decoder._cache_bytes, decoder._cache_limit_bytes)
            finally:
                release.set()
                decoder.close()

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


    def test_long_transport_stream_signed_timestamps_restore_the_indexed_picture(self):
        from media.video_pts_index import mpegts_timestamp_filter
        target = 64000.08
        unwrap = mpegts_timestamp_filter("long.MTS", target)
        # Reproduce a seek exposing the signed 33-bit PTS without a 20-hour fixture.
        offset = 64000 * 90000 - (1 << 33)
        filters = (f"settb=1/90000,setpts=PTS+({offset}),{unwrap},"
                   f"select=gte(t\\,{target-1e-7:.12f}),showinfo=checksum=0")
        result = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "info", "-i", str(self.path),
            "-map", "0:v:0", "-an", "-vf", filters, "-frames:v", "1", "-fps_mode", "passthrough",
            "-threads", "1", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"],
            check=True, capture_output=True, timeout=10, **_hidden_subprocess_kwargs())
        image = np.frombuffer(result.stdout, np.uint8).reshape(48,64,3)
        np.testing.assert_array_equal(image, self.pictures[2])
        self.assertIn(b"5760007200", result.stderr)
        self.assertEqual(mpegts_timestamp_filter("normal.mp4", target), "")


    def test_forward_playback_takes_the_positioned_seek_decoder_once(self):
        from threading import Event
        from workers.decoding import ExactPausedFrameDecoder

        reader = OrdinalVideoCapture(self.path, prefer_ffmpeg=True)
        ready = Event()
        frames = []
        decoder = ExactPausedFrameDecoder(lambda *result: (frames.append(result), ready.set()))
        try:
            with patch('workers.decoding.open_video_capture', return_value=reader):
                decoder.request(1, self.path, 2)
                self.assertTrue(ready.wait(10))
            self.assertFalse(frames[0][-1], frames[0][-1])
            self.assertIn(1, reader.cache)
            np.testing.assert_array_equal(reader.cache[1], self.pictures[0])
            process = reader.process
            self.assertIsNotNone(process)
            self.assertIsNone(decoder.take_sequential_capture(self.path, 4, reader.ffmpeg, []))
            self.assertIsNone(decoder.take_sequential_capture(self.path, 3, reader.ffmpeg, ['-threads', '1']))
            self.assertIs(decoder.take_sequential_capture(self.path, 3, reader.ffmpeg, []), reader)
            self.assertIsNone(decoder.take_sequential_capture(self.path, 3, reader.ffmpeg, []))
            decoder.close()
            np.testing.assert_array_equal(reader.read_frame(3), self.pictures[2])
            self.assertIs(reader.process, process)
        finally:
            decoder.close()
            reader.release()

    def test_hardware_failure_retries_verified_software_instead_of_counting_from_start(self):
        reader = OrdinalVideoCapture(self.path, prefer_ffmpeg=True, input_args=[
            "-hwaccel","d3d11va","-hwaccel_output_format","d3d11","-c:v","hevc_cuvid","-threads","4"],
            output_filter="hwdownload,format=nv12|p010le,format=bgr24,")
        reported = []
        reader.report_hw_fallback = reported.append
        original = reader._start_pipe
        def start(*args, **kwargs):
            if not reader.software_fallback:
                raise RuntimeError("hardware unavailable")
            return original(*args, **kwargs)
        try:
            with patch.object(reader, "_start_pipe", side_effect=start):
                image = reader.read_frame(31)
            np.testing.assert_array_equal(image, self.pictures[30])
            self.assertTrue(reader.software_fallback)
            self.assertEqual(reader.cv_position, 0)
            self.assertEqual(reader.input_args, ["-threads","4"])
            reader.read_frame(32)
            self.assertEqual(reported, [(str(self.path), "hevc_cuvid", "hardware unavailable")])
        finally:
            reader.release()

    def test_short_verified_seek_uses_the_known_keyframe_without_discarding_it(self):
        reader = OrdinalVideoCapture(self.path, prefer_ffmpeg=True)
        try:
            np.testing.assert_array_equal(reader.read_frame(25), self.pictures[24])
            command = reader.process.args
            self.assertIn("-seek_timestamp", command)
            self.assertIn("-noaccurate_seek", command)
            self.assertAlmostEqual(float(command[command.index("-ss")+1]), self.index.raw_pts[24]+.000001)
        finally:
            reader.release()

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

    def test_accurate_seek_starts_earlier_and_preserves_picture_identity(self):
        reader = OrdinalVideoCapture(self.path, prefer_ffmpeg=True, seek_mode='accurate')
        try:
            with patch.object(reader, '_start_pipe', wraps=reader._start_pipe) as starts:
                np.testing.assert_array_equal(reader.read_frame(31), self.pictures[30])
                self.assertEqual([call.kwargs['seek_margin'] for call in starts.call_args_list], [1.])
        finally:
            reader.release()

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
                self.assertLessEqual(starts.call_count,len(self.index.keyframes)+1)
                for call in starts.call_args_list[1:]:
                    self.assertIn(call.args[0], self.index.keyframes)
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
        worker.decode_budget_sample_at=time.monotonic()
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
        worker.decode_budget_sample_at=time.monotonic()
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
        worker.decode_budget_sample_at=time.monotonic()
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
        self.assertLessEqual(3*worker.decode_reverse_chunk_frames*size,worker.decode_reverse_memory_budget)
        self.assertEqual(worker.decode_direction,-1)
        with patch.object(worker,'stop_decode_worker'),patch('workers.playback_decode.threading.Thread'):
            worker.start_decode_worker(900000,direction=1)
        self.assertLessEqual((worker.decode_queue.maxsize+worker.decode_active_buffer_limit)*size,256*1024*1024)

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
        import os
        from PySide6.QtWidgets import QApplication
        from workers.seek_thumbnail import SeekThumbnailWorker
        # Other tests may need widgets later in this same Qt process.
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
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
