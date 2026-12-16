"""Ordinal frame reader. Never infer a decoded frame number from duration/FPS.

Sequential OpenCV reads are inexpensive. Random reads use an FFmpeg timestamp
index and verify every decoded picture; unavailable/ambiguous timestamps fall
back to counting pictures from the start. No new binary dependency is needed.
Each reader belongs to one decode thread. Returned images are immutable inputs.
"""
import bisect
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from collections import OrderedDict, deque
from pathlib import Path
from app.paths import bundled_binary_root, bundled_candidate

import cv2
import numpy as np

from media.video_pts_index import load_or_build_video_pts_index, request_video_pts_index, _hidden_subprocess_kwargs, mpegts_timestamp_filter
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


def _start_rawvideo_process(command):
    options = dict(stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, **_hidden_subprocess_kwargs())
    if sys.platform != 'win32':
        return subprocess.Popen(command, stdout=subprocess.PIPE, **options)

    # A single UHD BGR picture is ~24 MiB. A larger pipe lets FFmpeg and the
    # reader transfer it without waking each other for every few KiB.
    import _winapi
    import msvcrt
    try:
        read_handle, write_handle = _winapi.CreatePipe(None, 1024 * 1024)
    except OSError:
        return subprocess.Popen(command, stdout=subprocess.PIPE, **options)
    try:
        read_fd = msvcrt.open_osfhandle(read_handle, os.O_RDONLY | os.O_BINARY)
        read_handle = None  # the descriptor now owns this handle
        reader = os.fdopen(read_fd, 'rb')
        try:
            write_fd = msvcrt.open_osfhandle(write_handle, os.O_WRONLY | os.O_BINARY)
            write_handle = None
            with os.fdopen(write_fd, 'wb') as writer:
                process = subprocess.Popen(command, stdout=writer, **options)
        except BaseException:
            reader.close()
            raise
    finally:
        for handle in (read_handle, write_handle):
            if handle is not None:
                _winapi.CloseHandle(handle)
    process.stdout = reader
    return process


class OrdinalVideoCapture:
    def __init__(self, path, api=None, *, ffmpeg=None, ffprobe=None, input_args=(), output_filter='', prefer_ffmpeg=False, preview=False, cache_limit_bytes=96*1024*1024, cancelled=None, seek_mode='fast'):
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
        self.seek_margin = 1. if seek_mode == 'accurate' else .05
        self.seek_lookbehind = 0
        self.decoder_info = {}
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.cache_limit_bytes = max(0,int(cache_limit_bytes))
        self.cancelled = cancelled
        self.fallback_reason = ''
        self.software_fallback = False
        self.report_hw_fallback = None
        self._reported_hw_fallback = False
        self._pending_hw_fallback = None
        self.color_scale_options = None
        from media.color import color_settings
        self.color_settings = color_settings()
        self.color_metadata = {}
        self.color_metadata_ready = False
        self.managed_color = False
        if preview:
            self.prepare_color()
        self._pipe_preview = False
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

    def prepare_color(self):
        from media.color import source_color
        if not self.color_metadata_ready:
            from media.decoding import video_color_metadata
            self.color_metadata = video_color_metadata(self.path, self.ffprobe)
            self.color_metadata_ready = True
        info = source_color(self.color_metadata, self.color_settings)
        self.managed_color = bool(info["hdr"] or info["primaries"] == "bt2020" or
            self.color_settings.get("source","auto") != "auto" or self.color_settings.get("range","auto") != "auto")
        if self.managed_color and self.ffmpeg:
            self.prefer_ffmpeg = True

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
        if self._pending_hw_fallback:
            self._notify_hw_fallback(*self._pending_hw_fallback)
            self._pending_hw_fallback = None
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
        if getattr(self, "managed_color", False) and self.ffmpeg:
            return self._color_preview_frame(frame)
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

    def _color_preview_frame(self, frame):
        if frame in self.cache:
            return self.cache[frame]
        if self.process is None or not self._pipe_preview or self.pipe_position is None or not 0 < frame-self.pipe_position <= 64:
            self._start_pipe(frame, preview=True)
        while self.pipe_position < frame:
            if self.cancelled is not None and self.cancelled():
                raise InterruptedError("Frame request cancelled.")
            ordinal, image = self._pipe_read()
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

    def _note_decoder_log(self, line, info):
        device=re.search(r'Using device\s+[0-9a-f]+:[0-9a-f]+\s+\((.+)\)',line,re.I)
        if device:
            info['device']=device[1]
        if 'auto hwaccel' in line.lower():
            match = re.search(r'Using auto hwaccel type (\w+)', line, re.I)
            if match:
                info['hwaccel'] = match[1].lower()
                info.pop('hw_warning', None)
            elif 'disabled' in line.lower():
                info['hwaccel'] = 'none'
                info['hw_warning'] = line.strip()
        if 'Stream #' in line and '->' in line:
            match = re.search(r'\b(\w+)\s*\(([^()]+)\)\s*->', line)
            if match:
                info['codec'] = match[1] if match[2] == 'native' else match[2]
                if info['codec'].endswith('_cuvid'):
                    info['hwaccel'] = 'cuda'
                elif info['codec'].endswith('_qsv'):
                    info['hwaccel'] = 'qsv'
                if info.get('hwaccel') not in (None, 'none'):
                    info.pop('hw_warning', None)

    def _start_pipe(self, frame, *, seek_margin=.05, preview=False):
        self._stop_pipe()
        # Verify a close keyframe seek first; unreliable transport-stream seeks
        # retry with the established one-second margin before counting fallback.
        self._pipe_preview = preview
        if preview:
            ref = self.timeline.reference(frame)
            seconds = float(ref.get("seconds", (frame-1)/self.timeline.fps))
            origin = getattr(self.timeline.future, "first_pts", None)
            if origin is None:
                try:
                    origin = float(self.color_metadata.get("start_time", 0))
                except (TypeError, ValueError):
                    origin = 0.
            self._preview_origin = origin
            self._preview_counted = frame == 1
            self.pipe_position = frame-1
            target_pts = origin+seconds
            start = max(0., target_pts-1.) if frame > 1 else 0.
            short_seek = bool(start)
        else:
            keys = self.index.keyframes
            anchor = keys[max(0, bisect.bisect_right(keys, frame)-1)] if keys else frame
            short_seek = seek_margin < 1. and anchor <= frame
            start = (self.index.raw_pts[anchor-1] + .000001 if short_seek
                     else max(0., self.index.frame_to_pts(anchor)-seek_margin) if anchor <= frame else 0.)
            target_pts = self.index.raw_pts[frame-1]
        command = [self.ffmpeg, '-hide_banner', '-loglevel', 'level+verbose', '-copyts']
        self._pipe_errors = errors = deque(maxlen=4)
        hw = self.input_args[self.input_args.index('-hwaccel')+1] if '-hwaccel' in self.input_args else 'none'
        info = dict(hwaccel='none' if hw == 'auto' else hw)
        if hw in ('d3d11va', 'dxva2', 'cuda', 'vaapi'):
            from media.gpu import decode_devices
            if '-hwaccel_device' in self.input_args:
                device = self.input_args[self.input_args.index('-hwaccel_device')+1]
                info['device'] = dict(decode_devices(hw)).get(device, device)
        self._pipe_decoder_info = info
        if start:
            if short_seek:
                command += ['-seek_timestamp', '1']
            command += ['-ss', f'{start:.9f}']
            if short_seek:
                command += ['-noaccurate_seek']
        unwrap = mpegts_timestamp_filter(self.path, target_pts) if start else ""
        if unwrap and not short_seek:
            command += ['-noaccurate_seek']
        if self.color_scale_options is None:
            from media.decoding import video_color_metadata
            from media.color import ffmpeg_color_filter
            metadata = video_color_metadata(self.path, self.ffprobe)
            self.color_scale_options = ffmpeg_color_filter(metadata, self.color_settings)
            pixel_format = metadata.get('pix_fmt', '')
            if 'hwdownload,' in self.output_filter and pixel_format:
                # Hardware download must preserve the surface's actual bit depth;
                # format=nv12|p010le always negotiates NV12, even for a 10-bit surface.
                match = re.search(r'p(10|12|16)', pixel_format)
                download_format = 'p010le' if match and match[1] == '10' else 'p016le' if match else 'nv12'
                self.output_filter = self.output_filter.replace('format=nv12|p010le', 'format='+download_format)
        output_filter = self.output_filter
        if self.color_scale_options:
            output_filter = output_filter.replace('format=bgr24,', '') + self.color_scale_options + ','
        filters = f'select=gte(t\\,{target_pts-1e-7:.12f}),' + output_filter + 'showinfo=checksum=0'
        if unwrap:
            filters = unwrap + ',' + filters
        threads = int(self.input_args[self.input_args.index('-threads')+1]) if '-threads' in self.input_args else 4
        command += ['-filter_threads', str(max(1, min(4, threads or 4)))]
        command += self.input_args + ['-i', self.path, '-map', '0:v:0', '-an', '-sn', '-dn',
            '-vf', filters, '-fps_mode', 'passthrough', '-threads', '1',
            '-pix_fmt', 'bgr24', '-f', 'rawvideo', 'pipe:1']
        self.process = process = _start_rawvideo_process(command)
        self.stamps = stamps = queue.Queue()
        def drain():
            time_base = None
            try:
                for raw in process.stderr:
                    line = raw.decode('utf-8', errors='replace')
                    if any(level in line for level in ('[error]', '[fatal]', '[panic]')):
                        errors.append(line.strip()[:512])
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
        image = np.empty((height, width, 3), np.uint8)
        view = memoryview(image).cast('B')
        offset = 0
        while offset < len(view):
            # Huge Windows pipe reads pin the same multi-megabyte buffer for
            # every tiny pipe transfer. Bound each read and avoid a second copy.
            count = self.process.stdout.readinto(view[offset:offset+1024*1024])
            if not count:
                detail = '\n'.join(getattr(self, '_pipe_errors', ()))
                raise EOFError(detail or 'End of decoded stream')
            offset += count
        stamp = self.stamps.get(timeout=10)
        if stamp is None:
            raise RuntimeError('Decoded picture has no verified timestamp')
        if getattr(self, '_pipe_preview', False):
            ordinal = self.pipe_position+1
            if self._preview_counted and ordinal == 1:
                self._preview_origin = stamp
            seconds = stamp-self._preview_origin
            ref = self.timeline.identities.get(ordinal, {})
            if "seconds" in ref and abs(ref["seconds"]-seconds) > 2e-6:
                raise RuntimeError("Preview decoder could not return the previously selected picture.")
            self.cache_refs[ordinal] = self.timeline.remember(ordinal, seconds=seconds,
                ordinal=ordinal if self._preview_counted else None)
        else:
            raw = self.index.raw_pts
            ordinal = bisect.bisect_left(raw, stamp-1e-6)+1
            if ordinal > len(raw) or abs(raw[ordinal-1]-stamp) > 2e-6:
                raise RuntimeError(f'Decoded timestamp {stamp} is absent from the frame index')
            if self.pipe_position is not None and ordinal != self.pipe_position+1:
                raise RuntimeError('Decoder skipped or repeated an indexed picture')
        self.pipe_position = ordinal
        self.decoder_info = dict(self._pipe_decoder_info)
        if self.decoder_info.get('hw_warning'):
            self._notify_hw_fallback('auto', self.decoder_info['hw_warning'])
        image.setflags(write=False)
        self._remember(ordinal, image)
        return ordinal, image

    def _notify_hw_fallback(self, requested, reason):
        if self.report_hw_fallback and not self._reported_hw_fallback:
            self._reported_hw_fallback = True
            self.report_hw_fallback((self.path, requested, reason))

    def _retry_with_software(self, error):
        if self.software_fallback:
            return False
        args = iter(self.input_args)
        software_args = []
        requested = ''
        for arg in args:
            if arg == '-hwaccel':
                requested = next(args)
            elif arg in ('-hwaccel_output_format', '-hwaccel_device'):
                next(args)
            elif arg == '-c:v':
                codec = next(args)
                if codec.endswith(('_cuvid', '_qsv')):
                    requested = codec
                else:
                    software_args.extend((arg, codec))
            else:
                software_args.append(arg)
        if requested in ('', 'none'):
            return False
        self._stop_pipe()
        self.input_args = software_args
        if self.output_filter.startswith('hwdownload,'):
            self.output_filter = ','.join(self.output_filter.split(',')[2:])
        self.software_fallback = True
        self.fallback_reason = f'Hardware decode unavailable; retrying in software: {error}'
        self._pending_hw_fallback = (requested, error)
        return True

    def read_frame(self, frame):
        if self.cancelled is not None and self.cancelled():
            raise InterruptedError('Frame request cancelled.')
        if self.closed or frame < 1:
            return None
        if not self.color_metadata_ready:
            self.prepare_color()
        if self.process is not None and self.process.poll() is not None:
            self._stop_pipe()
        if self.timeline is not None:
            if not self.timeline.active:
                try:
                    return self._preview_frame(frame)
                except InterruptedError:
                    raise
                except (EOFError, OSError, RuntimeError) as exc:
                    if not self._pipe_preview or not self._retry_with_software(str(exc)):
                        raise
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
                    # Paused navigation can cache earlier pictures from the same
                    # verified seek. The requested ordinal still ends the read.
                    self._start_pipe(max(1, frame - self.seek_lookbehind), seek_margin=margin)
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
            if self._retry_with_software(last_error):
                return self.read_frame(frame)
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
