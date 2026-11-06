"""Ordinal frame reader. Never infer a decoded frame number from duration/FPS.

Sequential OpenCV reads are inexpensive. Random reads use an FFmpeg timestamp
index and verify every decoded picture; unavailable/ambiguous timestamps fall
back to counting pictures from the start. No new binary dependency is needed.
Each reader belongs to one decode thread. Returned images are immutable inputs.
"""
import bisect
import queue
import re
import shutil
import subprocess
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from app.paths import bundled_binary_root, bundled_candidate

import cv2
import numpy as np

from media.video_pts_index import load_or_build_video_pts_index, request_video_pts_index, _hidden_subprocess_kwargs
from media.video_timeline import get_video_timeline, begin_video_timeline


def _media_executable(name):
    filename=name+'.exe' if sys.platform=='win32' else name
    packaged = bundled_candidate('runtime/bin/' + filename)
    if packaged.is_file():
        return str(packaged)
    for root in (bundled_binary_root(), Path(sys.executable).parent, Path(__file__).resolve().parent.parent):
        candidate=root/'runtime'/'bin'/filename
        if candidate.is_file():return str(candidate)
    return shutil.which(name)


class OrdinalVideoCapture:
    def __init__(self, path, api=None, *, ffmpeg=None, ffprobe=None, input_args=(), output_filter='', prefer_ffmpeg=False, preview=False, cache_limit_bytes=96*1024*1024, cancelled=None):
        self.path = str(path)
        self.cap = cv2.VideoCapture(self.path) if api is None else cv2.VideoCapture(self.path, api)
        self.ffmpeg = ffmpeg or _media_executable('ffmpeg')
        sibling = Path(self.ffmpeg).with_name('ffprobe.exe' if Path(self.ffmpeg).suffix == '.exe' else 'ffprobe') if self.ffmpeg else None
        self.ffprobe = ffprobe or (str(sibling) if sibling and sibling.exists() else _media_executable('ffprobe'))
        self.input_args = list(input_args)
        self.output_filter = output_filter
        self.prefer_ffmpeg = prefer_ffmpeg
        self.index = None
        self.index_checked = False
        self.seekable = False
        self.position = self.cv_position = 0
        self.process = None
        self.pipe_position = None
        self.seek_margin = .05
        self.decoder_info = {}
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.cache_limit_bytes = max(0,int(cache_limit_bytes))
        self.cancelled = cancelled
        self.fallback_reason = ''
        self.closed = False
        self.preview = preview
        self.timeline = None
        self.timeline_epoch = 0
        self.cache_refs = {}
        self.cv_counted = True
        if preview and self.ffprobe:
            try:
                future = request_video_pts_index(self.path, ffprobe_path=self.ffprobe,
                    nominal_fps=self.cap.get(cv2.CAP_PROP_FPS), expected_frames=0)
                self.timeline = begin_video_timeline(self.path, self.cap.get(cv2.CAP_PROP_FPS), future)
            except OSError as exc:
                self.fallback_reason = str(exc)

    def isOpened(self):
        return not self.closed and self.cap.isOpened()

    def get(self, prop):
        if prop == cv2.CAP_PROP_POS_FRAMES:
            return self.position
        if prop == cv2.CAP_PROP_FRAME_COUNT and self.index is not None:
            return self.index.frame_count
        return self.cap.get(prop)

    def set(self, prop, value):
        if prop == cv2.CAP_PROP_POS_FRAMES:
            self.position = max(0, int(round(value)))
            return True
        return self.cap.set(prop, value)

    def getBackendName(self):
        return 'Ordinal / ' + self.cap.getBackendName()

    def _index(self):
        if self.index_checked:
            return
        self.index_checked = True
        if self.ffprobe:
            try:
                self.index = load_or_build_video_pts_index(self.path, ffprobe_path=self.ffprobe,
                    nominal_fps=self.cap.get(cv2.CAP_PROP_FPS), expected_frames=0)
                self.seekable = self.index.seekable
            except Exception as exc:
                self.fallback_reason = f'Timestamp index unavailable; sequential decoding: {exc}'

    def _remember(self, frame, image):
        previous = self.cache.pop(frame, None)
        if previous is not None:
            self.cache_bytes -= previous.nbytes
        self.cache[frame] = image
        self.cache_bytes += image.nbytes
        while self.cache_bytes > self.cache_limit_bytes and len(self.cache) > 1:
            old, value = self.cache.popitem(last=False)
            self.cache_bytes -= value.nbytes
            self.cache_refs.pop(old, None)
        return image

    def _preview_frame(self, frame):
        """Fast preview with the returned picture's timestamp, never the seek target's.

        Already visited pictures are sought by their saved identity. Sequential
        reads from the beginning can record an exact ordinal immediately.
        """
        self.decoder_info = dict(hwaccel='none', codec='OpenCV')
        book = self.timeline
        if frame in self.cache:
            ref = self.cache_refs.get(frame)
            if ref is not None:
                with book.lock:
                    book.identities[frame] = dict(ref)
            self.cache.move_to_end(frame)
            return self.cache[frame]
        sequential = frame == self.cv_position+1
        with book.lock:
            ref = book.identities.get(frame)
        if not sequential:
            self.cv_counted = False
            if frame == 1:
                self.cap.release()
                self.cap = cv2.VideoCapture(self.path)
                self.cv_counted = True
            elif ref and 'seconds' in ref:
                self.cap.set(cv2.CAP_PROP_POS_MSEC, max(0., ref['seconds']-.5)*1000.)
            else:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame-1)
        ok, image = self.cap.read()
        if not ok:
            return None
        seconds = self.cap.get(cv2.CAP_PROP_POS_MSEC)/1000.
        if ref and 'seconds' in ref:
            if sequential and abs(seconds-ref['seconds']) > .00001:
                # A different decoder may have already visited this preview label.
                self.cv_counted = False
                self.cap.set(cv2.CAP_PROP_POS_MSEC, max(0., ref['seconds']-.5)*1000.)
                ok, image = self.cap.read()
                if not ok:
                    return None
                seconds = self.cap.get(cv2.CAP_PROP_POS_MSEC)/1000.
            while seconds < ref['seconds']-.00001:
                ok, image = self.cap.read()
                if not ok:
                    return None
                seconds = self.cap.get(cv2.CAP_PROP_POS_MSEC)/1000.
            if abs(seconds-ref['seconds']) > .00001:
                raise RuntimeError('Preview decoder could not return the previously selected picture.')
        self.cv_position = frame
        identity = book.remember(frame, ordinal=frame if self.cv_counted else None,
                                 seconds=seconds if seconds > 0 or frame == 1 else None)
        self.cache_refs[frame] = identity
        return self._remember(frame, image)

    def _stop_pipe(self):
        process, self.process = self.process, None
        self.pipe_position = None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdout.close()
            # stderr is owned and closed by the drain thread.

    def _note_decoder_log(self, line, info):
        if 'auto hwaccel' in line.lower():
            match = re.search(r'Using auto hwaccel type (\w+)', line, re.I)
            if match:
                info['hwaccel'] = match[1].lower()
            elif 'disabled' in line.lower():
                info['hwaccel'] = 'none'
        if 'Stream #' in line and '->' in line:
            match = re.search(r'\b(\w+)\s*\(([^()]+)\)\s*->', line)
            if match:
                info['codec'] = match[1] if match[2] == 'native' else match[2]
                if info['codec'].endswith('_cuvid'):
                    info['hwaccel'] = 'cuda'
                elif info['codec'].endswith('_qsv'):
                    info['hwaccel'] = 'qsv'

    def _start_pipe(self, frame, *, seek_margin=.05):
        self._stop_pipe()
        # Verify a close keyframe seek first; unreliable transport-stream seeks
        # retry with the established one-second margin before counting fallback.
        keys = self.index.keyframes
        anchor = keys[max(0, bisect.bisect_right(keys, frame)-1)] if keys else frame
        start = max(0., self.index.frame_to_pts(anchor)-seek_margin)
        command = [self.ffmpeg, '-hide_banner', '-loglevel', 'verbose', '-copyts']
        hw = self.input_args[self.input_args.index('-hwaccel')+1] if '-hwaccel' in self.input_args else 'none'
        info = dict(hwaccel='none' if hw == 'auto' else hw)
        self._pipe_decoder_info = info
        if start:
            command += ['-ss', f'{start:.9f}']
        target_pts = self.index.raw_pts[frame-1]
        filters = f'select=gte(t\\,{target_pts-1e-7:.12f}),' + self.output_filter + 'showinfo=checksum=0'
        command += self.input_args + ['-i', self.path, '-map', '0:v:0', '-an', '-sn', '-dn',
            '-vf', filters, '-fps_mode', 'passthrough', '-threads', '1',
            '-pix_fmt', 'bgr24', '-f', 'rawvideo', 'pipe:1']
        self.process = process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_hidden_subprocess_kwargs())
        self.stamps = stamps = queue.Queue()
        def drain():
            time_base = None
            try:
                for raw in process.stderr:
                    line = raw.decode('utf-8', errors='replace')
                    self._note_decoder_log(line, info)
                    if 'showinfo' not in line:
                        continue
                    base = re.search(r'config in time_base:\s*(\d+)/(\d+)', line)
                    if base:
                        time_base = int(base[1])/int(base[2])
                    match = re.search(r'\bn:\s*\d+\s+pts:\s*(-?\d+)\s+pts_time:', line)
                    if match and time_base is not None:
                        stamps.put(int(match[1])*time_base)
            finally:
                stamps.put(None)
                process.stderr.close()
        threading.Thread(target=drain, daemon=True, name='frame-pts').start()

    def _pipe_read(self):
        width, height = (int(self.cap.get(p)) for p in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
        size = width*height*3
        chunks, remaining = [], size
        while remaining:
            chunk = self.process.stdout.read(remaining)
            if not chunk:
                raise EOFError('End of decoded stream')
            chunks.append(chunk)
            remaining -= len(chunk)
        stamp = self.stamps.get(timeout=10)
        if stamp is None:
            raise RuntimeError('Decoded picture has no verified timestamp')
        raw = self.index.raw_pts
        ordinal = bisect.bisect_left(raw, stamp-1e-6)+1
        if ordinal > len(raw) or abs(raw[ordinal-1]-stamp) > 2e-6:
            raise RuntimeError(f'Decoded timestamp {stamp} is absent from the frame index')
        if self.pipe_position is not None and ordinal != self.pipe_position+1:
            raise RuntimeError('Decoder skipped or repeated an indexed picture')
        self.pipe_position = ordinal
        self.decoder_info = dict(self._pipe_decoder_info)
        image = np.frombuffer(b''.join(chunks), np.uint8).reshape(height, width, 3).copy()
        self._remember(ordinal, image)
        return ordinal, image

    def read_frame(self, frame):
        if self.cancelled is not None and self.cancelled():
            raise InterruptedError('Frame request cancelled.')
        if self.closed or frame < 1:
            return None
        if self.process is not None and self.process.poll() is not None:
            self._stop_pipe()
        if self.timeline is not None:
            if not self.timeline.active:
                return self._preview_frame(frame)
            if self.timeline_epoch != self.timeline.epoch:
                self._stop_pipe()
                self.cache.clear()
                self.cache_refs.clear()
                self.cache_bytes = 0
                self.cv_position = -1
                self.index = self.timeline.future.result()
                self.index_checked = True
                self.seekable = self.index.seekable
                self.timeline_epoch = self.timeline.epoch
        if self.index is not None and frame > self.index.frame_count:
            return None
        if frame in self.cache:
            self.cache.move_to_end(frame)
            return self.cache[frame]
        if (self.process is not None and self.pipe_position is not None
                and 0 < frame-self.pipe_position <= 64):
            try:
                while self.pipe_position < frame:
                    if self.cancelled is not None and self.cancelled():
                        raise InterruptedError('Frame request cancelled.')
                    ordinal, image = self._pipe_read()
                return image if ordinal == frame else None
            except InterruptedError:
                self._stop_pipe()
                raise
            except Exception as exc:
                self.fallback_reason = str(exc)
                self._stop_pipe()
        if frame == self.cv_position+1 and not self.prefer_ffmpeg:
            self.decoder_info = dict(hwaccel='none', codec='OpenCV')
            ok, image = self.cap.read()
            if not ok:
                return None
            self.cv_position = frame
            return self._remember(frame, image)
        self._index()
        if self.index is not None and frame > self.index.frame_count:
            return None
        if self.seekable and self.ffmpeg:
            last_error = ''
            for margin in ((.05, 1.) if self.seek_margin < 1. else (1.,)):
                try:
                    self._start_pipe(frame, seek_margin=margin)
                    while True:
                        if self.cancelled is not None and self.cancelled():
                            raise InterruptedError('Frame request cancelled.')
                        ordinal, image = self._pipe_read()
                        if ordinal == frame:
                            return image
                        if ordinal > frame:
                            raise RuntimeError('Seek landed after the requested picture')
                except InterruptedError:
                    self._stop_pipe()
                    raise
                except Exception as exc:
                    last_error = str(exc)
                    self.seek_margin = 1.
                    self._stop_pipe()
            self.fallback_reason = f'Verified seek failed; sequential decoding: {last_error}'
        # Counting from the beginning is slower, but cannot silently return a
        # timestamp/FPS-derived frame. Never use CAP_PROP_POS_FRAMES to seek.
        self.decoder_info = dict(hwaccel='none', codec='OpenCV')
        if self.cv_position < 0 or frame <= self.cv_position:
            self.cap.release()
            self.cap = cv2.VideoCapture(self.path)
            self.cv_position = 0
        while self.cv_position < frame:
            if self.cancelled is not None and self.cancelled():
                raise InterruptedError('Frame request cancelled.')
            ok, image = self.cap.read()
            if not ok:
                return None
            self.cv_position += 1
            if self.cv_position >= frame-2:
                self._remember(self.cv_position, image)
        return image

    def read(self):
        image = self.read_frame(self.position+1)
        if image is not None:
            self.position += 1
        return image is not None, image

    def grab(self):
        return self.read()[0]

    def release(self):
        self.closed = True
        self._stop_pipe()
        self.cap.release()
        self.cache.clear()
        self.cache_bytes = 0
