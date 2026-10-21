from __future__ import annotations
from app.constants import PERFORMANCE_DEFAULTS
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from media.video_frame_reader import OrdinalVideoCapture
import cv2
import math
import numpy as np
import queue
import threading
from media.decoding import auto_ffmpeg_codec, auto_ffmpeg_hwaccel, ffmpeg_hwaccel_args, ffmpeg_rawvideo_format_args, open_video_capture, resolve_ffmpeg_executable, resolve_ffprobe_executable


class Playback_DecodeMixin:
    def read_video_frame(self, frame_id: int, *, sequential_skip: bool = False) -> np.ndarray | None:
        frame_id = self.navigation_frame(frame_id)
        if frame_id in self.frame_cache:
            frame = self.frame_cache.pop(frame_id)
            self.frame_cache[frame_id] = frame
            return frame
        if self.cap is None or self.session.video_path is None:
            return None
        if sequential_skip and self.last_cap_frame < frame_id:
            frame = None
            while self.last_cap_frame < frame_id:
                if self.last_cap_frame + 1 < frame_id:
                    ret = self.cap.grab()
                    if not ret:
                        frame = None
                        break
                    self.last_cap_frame += 1
                else:
                    ret, frame = self.cap.read()
                    if not ret:
                        frame = None
                        break
                    self.last_cap_frame += 1
            if frame is None:
                return None
            self.frame_cache[frame_id] = frame
            while len(self.frame_cache) > self.frame_cache_limit:
                self.frame_cache.popitem(last=False)
            return frame
        if self.last_cap_frame + 1 != frame_id:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame_id - 1)
        ret, frame = self.cap.read()
        if not ret:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame_id - 1)
            ret, frame = self.cap.read()
        if not ret:
            return None
        self.last_cap_frame = frame_id
        self.frame_cache[frame_id] = frame
        while len(self.frame_cache) > self.frame_cache_limit:
            self.frame_cache.popitem(last=False)
        return frame

    def clear_decode_queue(self) -> None:
        self.decoded_frame_buffer.clear()
        while True:
            try:
                self.decode_queue.get_nowait()
            except queue.Empty:
                break

    def stop_decode_worker(self) -> None:
        self.decode_stop.set()
        capture = getattr(self, 'decode_capture', None)
        process = getattr(capture, 'process', None)
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        thread = self.decode_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.05)
        self.decode_thread = None
        self.clear_decode_queue()

    def ffmpeg_decode_worker_loop(self, video_path: str, start_frame: int, max_frame: int, stop=None, output=None) -> None:
        stop = self.decode_stop if stop is None else stop
        output = self.decode_queue if output is None else output
        if stop.is_set():
            return
        width = int(self.session.width or 0)
        height = int(self.session.height or 0)
        fps = safe_float(self.session.fps, 25.0)
        if width <= 0 or height <= 0 or not math.isfinite(fps) or fps <= 0:
            self.decode_error_message = "FFmpeg decoder needs known video width, height, and FPS. Select OpenCV backend explicitly if you want OpenCV decoding."
            return
        ffmpeg_text = self.decoder_ffmpeg_edit.text().strip() if hasattr(self, "decoder_ffmpeg_edit") else str(self.settings.value("decoder/ffmpeg_path", "ffmpeg"))
        ffmpeg = resolve_ffmpeg_executable(ffmpeg_text)
        if not ffmpeg:
            self.decode_error_message = "FFmpeg executable was not found. Select OpenCV backend or configure decoder/ffmpeg_path."
            return
        start_frame = max(1, int(start_frame))
        start_sec = self.frame_to_video_pts(start_frame)
        threads = int(self.decoder_threads_spin.value()) if hasattr(self, "decoder_threads_spin") else (safe_int(self.settings.value("decoder/threads", PERFORMANCE_DEFAULTS["decoder/threads"]), PERFORMANCE_DEFAULTS["decoder/threads"]) or 0)
        hwaccel = self.decoder_hwaccel_combo.currentText().strip().lower() if hasattr(self, "decoder_hwaccel_combo") else str(self.settings.value("decoder/hwaccel", "none")).strip().lower()
        requested_codec = self.decoder_codec_combo.currentText().strip().lower() if hasattr(self, "decoder_codec_combo") else str(self.settings.value("decoder/video_codec", "auto")).strip().lower()
        ffprobe_text = self.decoder_ffprobe_edit.text().strip() if hasattr(self, "decoder_ffprobe_edit") else str(self.settings.value("decoder/ffprobe_path", "ffprobe"))
        codec, source_codec = auto_ffmpeg_codec(video_path, requested_codec, hwaccel, ffmpeg, ffprobe_text)
        effective_hwaccel = auto_ffmpeg_hwaccel(hwaccel, source_codec)
        input_args = ffmpeg_hwaccel_args(effective_hwaccel)
        if codec:
            input_args += ['-c:v', codec]
        if threads > 0:
            input_args += ['-threads', str(threads)]
        format_args = ffmpeg_rawvideo_format_args(effective_hwaccel)
        output_filter = format_args[1]+',' if format_args[0] == '-vf' else ''
        capture = OrdinalVideoCapture(video_path, ffmpeg=ffmpeg,
            ffprobe=resolve_ffprobe_executable(ffprobe_text, ffmpeg),
            input_args=input_args, output_filter=output_filter, prefer_ffmpeg=True, preview=True,
            cancelled=stop.is_set)
        if not stop.is_set():
            self.decode_capture = capture
        try:
            capture.set(cv2.CAP_PROP_POS_FRAMES, start_frame-1)
            for frame_id in range(start_frame, int(max_frame)+1):
                if stop.is_set():
                    break
                ok, frame = capture.read()
                if not ok or stop.is_set():
                    break
                self.decode_last_frame = frame_id
                while not stop.is_set():
                    try:
                        output.put((frame_id, frame), timeout=.02)
                        break
                    except queue.Full:
                        continue
        except Exception as exc:
            if not stop.is_set():
                self.decode_error_message = str(exc)
        finally:
            if getattr(self, 'decode_capture', None) is capture:
                self.decode_capture = None
            capture.release()

    def decode_worker_loop(self, video_path: str, start_frame: int, max_frame: int, stop=None, output=None) -> None:
        backend = self.decoder_backend_combo.currentText().strip().lower() if hasattr(self, "decoder_backend_combo") else str(self.settings.value("decoder/backend", "ffmpeg")).strip().lower()
        if backend == "ffmpeg":
            self.ffmpeg_decode_worker_loop(video_path, start_frame, max_frame, stop, output)
            return
        self.decode_worker_loop_opencv(video_path, start_frame, max_frame, stop, output)

    def decode_worker_loop_opencv(self, video_path: str, start_frame: int, max_frame: int, stop=None, output=None) -> None:
        stop = self.decode_stop if stop is None else stop
        output = self.decode_queue if output is None else output
        if stop.is_set():
            return
        cap = open_video_capture(video_path)
        try:
            if not cap.isOpened():
                return
            start_frame = max(1, int(start_frame))
            cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame - 1)
            frame_id = start_frame - 1
            while not stop.is_set() and frame_id < int(max_frame):
                ret, frame = cap.read()
                if not ret or stop.is_set():
                    break
                frame_id += 1
                self.decode_last_frame = frame_id
                while not stop.is_set():
                    try:
                        output.put((frame_id, frame), timeout=0.02)
                        break
                    except queue.Full:
                        continue
        finally:
            cap.release()

    def start_decode_worker(self, start_frame: int) -> None:
        self.stop_decode_worker()
        if self.session.video_path is None:
            return
        self.decode_stop = threading.Event()
        self.decode_queue = queue.Queue(maxsize=self.decode_queue.maxsize)
        self.decode_start_frame = max(1, int(start_frame))
        self.decode_last_frame = self.decode_start_frame - 1
        self.decode_error_message = ""
        self.decode_error_reported = False
        self.decode_thread = threading.Thread(
            target=self.decode_worker_loop,
            args=(str(self.session.video_path), self.decode_start_frame, int(self.session.max_frame), self.decode_stop, self.decode_queue),
            name="annotation-reviewer-decode",
            daemon=True,
        )
        self.decode_thread.start()

    def drain_decode_queue(self) -> None:
        while True:
            try:
                frame_id, frame = self.decode_queue.get_nowait()
            except queue.Empty:
                break
            self.decoded_frame_buffer[int(frame_id)] = frame
            while len(self.decoded_frame_buffer) > self.decode_buffer_limit:
                self.decoded_frame_buffer.popitem(last=False)

    def take_decoded_frame(self, target_frame: int) -> tuple[int, np.ndarray] | None:
        self.drain_decode_queue()
        if not self.decoded_frame_buffer:
            return None
        target = int(target_frame)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if old_frame <= self.current_frame:
                self.decoded_frame_buffer.pop(old_frame, None)
        if target not in self.decoded_frame_buffer:
            return None
        frame = self.decoded_frame_buffer.pop(target)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if old_frame < target:
                self.decoded_frame_buffer.pop(old_frame, None)
        return target, frame

    def take_decoded_frame_at_or_before(self, target_frame: int) -> tuple[int, np.ndarray] | None:
        self.drain_decode_queue()
        if not self.decoded_frame_buffer:
            return None
        target = int(target_frame)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if old_frame <= self.current_frame:
                self.decoded_frame_buffer.pop(old_frame, None)
        candidates = [frame_id for frame_id in self.decoded_frame_buffer.keys() if self.current_frame < frame_id <= target]
        if not candidates:
            return None
        frame_id = max(candidates)
        frame = self.decoded_frame_buffer.pop(frame_id)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if old_frame < frame_id:
                self.decoded_frame_buffer.pop(old_frame, None)
        return int(frame_id), frame
