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

import cv2
import numpy as np

from video_pts_index import load_or_build_video_pts_index, _hidden_subprocess_kwargs


def _media_executable(name):
    filename=name+'.exe' if sys.platform=='win32' else name
    for root in (Path(sys.executable).parent,Path(__file__).resolve().parent):
        candidate=root/'runtime'/'bin'/filename
        if candidate.is_file():return str(candidate)
    return shutil.which(name)


class OrdinalVideoCapture:
    def __init__(self, path, api=None, *, ffmpeg=None, ffprobe=None, input_args=(), output_filter='', prefer_ffmpeg=False):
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
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.fallback_reason = ''
        self.closed = False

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
        while self.cache_bytes > 96*1024*1024 and len(self.cache) > 1:
            self.cache_bytes -= self.cache.popitem(last=False)[1].nbytes
        return image

    def _stop_pipe(self):
        process, self.process = self.process, None
        self.pipe_position = None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdout.close()
            # stderr is owned and closed by the drain thread.

    def _start_pipe(self, frame):
        self._stop_pipe()
        # Start before the preceding keyframe, with margin for transport streams.
        keys = self.index.keyframes
        anchor = keys[max(0, bisect.bisect_right(keys, frame)-1)] if keys else frame
        start = max(0., self.index.frame_to_pts(anchor)-1.)
        command = [self.ffmpeg, '-hide_banner', '-loglevel', 'info', '-copyts']
        if start:
            command += ['-ss', f'{start:.9f}']
        command += self.input_args + ['-i', self.path, '-map', '0:v:0', '-an', '-sn', '-dn',
            '-vf', self.output_filter + 'showinfo', '-fps_mode', 'passthrough', '-pix_fmt', 'bgr24', '-f', 'rawvideo', 'pipe:1']
        self.process = process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_hidden_subprocess_kwargs())
        self.stamps = stamps = queue.Queue()
        def drain():
            time_base = None
            try:
                for raw in process.stderr:
                    line = raw.decode('utf-8', errors='replace')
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
        image = np.frombuffer(b''.join(chunks), np.uint8).reshape(height, width, 3).copy()
        self._remember(ordinal, image)
        return ordinal, image

    def read_frame(self, frame):
        if self.closed or frame < 1:
            return None
        if self.index is not None and frame > self.index.frame_count:
            return None
        if frame in self.cache:
            self.cache.move_to_end(frame)
            return self.cache[frame]
        if self.process is not None and self.pipe_position == frame-1:
            try:
                ordinal, image = self._pipe_read()
                return image if ordinal == frame else None
            except Exception as exc:
                self.fallback_reason = str(exc)
                self._stop_pipe()
        if frame == self.cv_position+1 and not self.prefer_ffmpeg:
            ok, image = self.cap.read()
            if not ok:
                return None
            self.cv_position = frame
            return self._remember(frame, image)
        self._index()
        if self.index is not None and frame > self.index.frame_count:
            return None
        if self.seekable and self.ffmpeg:
            try:
                self._start_pipe(frame)
                while True:
                    ordinal, image = self._pipe_read()
                    if ordinal == frame:
                        return image
                    if ordinal > frame:
                        raise RuntimeError('Seek landed after the requested picture')
            except Exception as exc:
                self.fallback_reason = f'Verified seek failed; sequential decoding: {exc}'
                self._stop_pipe()
        # Counting from the beginning is slower, but cannot silently return a
        # timestamp/FPS-derived frame. Never use CAP_PROP_POS_FRAMES to seek.
        if frame <= self.cv_position:
            self.cap.release()
            self.cap = cv2.VideoCapture(self.path)
            self.cv_position = 0
        while self.cv_position < frame:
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
