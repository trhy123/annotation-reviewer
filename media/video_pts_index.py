from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
import time
import os
import subprocess
import sys
import tempfile
import threading
import atexit
from concurrent.futures import Future, ThreadPoolExecutor
from functools import cached_property
from collections import OrderedDict, deque
from uuid import uuid4
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.paths import application_data_root, cache_data_root, macos_bundle


PTS_CACHE_VERSION = 3

_index_jobs = OrderedDict()
_index_jobs_lock = threading.Lock()
_index_slots = threading.Semaphore(2)
_probe_processes = set()
_probe_lock = threading.Lock()
_probe_shutdown = False


def _stop_probes():
    global _probe_shutdown
    with _probe_lock:
        _probe_shutdown = True
        for process in tuple(_probe_processes):
            if process.poll() is None:
                process.kill()


atexit.register(_stop_probes)


def _run_probe(command, **kwargs):
    """Keep ownership of background subprocesses through application exit."""
    kwargs.setdefault('stdin', subprocess.DEVNULL)
    timeout = kwargs.pop('timeout', None)
    kwargs.pop('check', None)
    job = kwargs.pop('job', None)
    cancel = getattr(job, "cancel_requested", None)
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Video indexing cancelled")
    with _probe_lock:
        if _probe_shutdown:
            raise RuntimeError('Video indexing is shutting down')
        process = subprocess.Popen(command, **kwargs)
        _probe_processes.add(process)
        if job is not None:
            job.index_process = process
    try:
        try:
            out, error = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Video indexing cancelled")
        return subprocess.CompletedProcess(command, process.returncode, out, error)
    finally:
        with _probe_lock:
            _probe_processes.discard(process)
            if job is not None:
                job.index_process = None


def request_video_pts_index(video_path, *, ffprobe_path, nominal_fps, expected_frames=0, stream_index=0,
                            ffmpeg_path=None, hwaccel="auto", threads=4, workers=0, background=False, index_path=None):
    """Share one background scan per source revision, including across readers.

    Daemon workers do not hold application shutdown hostage to a long scan.
    Readers must explicitly choose whether to wait for the returned Future.
    """
    signature = _source_signature(Path(video_path), stream_index)
    if index_path is None and stream_index == 0:
        sidecar = sidecar_index_path(video_path)
        if sidecar.is_file():
            index_path = sidecar
    key = json.dumps(signature, sort_keys=True)
    if index_path:
        key += str(Path(index_path).resolve())
    with _index_jobs_lock:
        future = _index_jobs.get(key)
        cancel = getattr(future, "cancel_requested", None)
        if future is not None and not (cancel is not None and cancel.is_set()) and not (
            future.done() and (future.cancelled() or future.exception() is not None)
        ):
            if not background:
                future.foreground_requested = True
            _index_jobs.move_to_end(key)
            return future
        future = Future()
        future.progress = {"stage": "queued", "frames": 0}
        future.foreground_requested = not background
        future.cancel_requested = threading.Event()
        future.index_process = None
        future.index_processes = set()
        future.partial_raw_pts = []
        future.partial_valid = False
        future.first_pts = None
        future.index_workers = 1
        _index_jobs[key] = future
        for old_key, old in list(_index_jobs.items()):
            if len(_index_jobs) <= 8:
                break
            if old.done():
                del _index_jobs[old_key]

    def build():
        try:
            with _index_slots:
                if not future.set_running_or_notify_cancel():
                    return
                def progress(stage, frames=0, first_pts=None):
                    future.progress = {"stage": stage, "frames": frames}
                    if first_pts is not None:
                        future.first_pts = first_pts
                result = _load_or_build_video_pts_index(video_path, ffprobe_path=ffprobe_path,
                    nominal_fps=nominal_fps, expected_frames=expected_frames, stream_index=stream_index,
                    ffmpeg_path=ffmpeg_path, hwaccel=hwaccel, threads=threads, workers=workers,
                    progress=progress, job=future, index_path=index_path)
            if result.raw_pts:
                future.first_pts = result.raw_pts[0]
            future.partial_raw_pts = result.raw_pts
            future.partial_valid = result.seekable
            future.progress = {"stage": "ready", "frames": result.frame_count}
            future.set_result(result)
        except Exception as exc:
            future.set_exception(exc)
    threading.Thread(target=build, daemon=True, name='video-frame-index').start()
    return future


def release_background_index(future):
    """A finished batch row needs statistics, not millions of in-memory PTS."""
    if not future.done() or getattr(future, "foreground_requested", False):
        return
    with _index_jobs_lock:
        for key, value in list(_index_jobs.items()):
            if value is future:
                del _index_jobs[key]


def cancel_video_pts_index(future):
    if future is None or future.done():
        return
    cancel = getattr(future, "cancel_requested", None)
    if cancel is not None:
        cancel.set()
        with _probe_lock:
            processes = set(getattr(future, "index_processes", ()))
            if (process := getattr(future, "index_process", None)) is not None:
                processes.add(process)
            for process in processes:
                if process.poll() is None:
                    process.kill()


def load_or_build_video_pts_index(video_path, *, ffprobe_path, nominal_fps, expected_frames, stream_index=0):
    return request_video_pts_index(video_path, ffprobe_path=ffprobe_path, nominal_fps=nominal_fps,
        expected_frames=expected_frames, stream_index=stream_index).result()


def _hidden_subprocess_kwargs() -> dict[str, object]:
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        "startupinfo": startupinfo,
        "creationflags": subprocess.CREATE_NO_WINDOW,
    }


def _cache_root() -> Path:
    # Keep the established default on Windows/Linux; honor an explicit portable
    # cache path on every platform, independently of the launch working directory.
    if sys.platform == "darwin" and macos_bundle() is not None:
        root = cache_data_root() / "pts"
    else:
        root = Path(tempfile.gettempdir()) / "AnnotationReviewerGUI" / "pts"
    ini = application_data_root() / "settings.ini"
    if ini.is_file():
        try:
            from PySide6.QtCore import QSettings
            configured = str(QSettings(str(ini), QSettings.IniFormat).value("paths/pts_cache_dir", "")).strip()
            if configured:
                candidate = Path(os.path.expandvars(configured)).expanduser()
                root = candidate if candidate.is_absolute() else application_data_root() / candidate
        except (OSError, ValueError):
            pass
    root.mkdir(parents=True, exist_ok=True)
    return root


def _source_signature(video_path: Path, stream_index: int) -> dict[str, object]:
    stat = video_path.stat()
    return {
        "version": PTS_CACHE_VERSION,
        "path": str(video_path.resolve()),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "stream_index": int(stream_index),
    }


def sidecar_index_path(video_path):
    return Path(str(video_path) + '.pts.json')


def _cache_path(signature: dict[str, object]) -> Path:
    payload = json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return _cache_root() / f"{hashlib.sha256(payload).hexdigest()}.json"


def mpegts_timestamp_filter(video_path, target_pts):
    if Path(video_path).suffix.lower() not in {".ts", ".mts", ".m2ts", ".m2t"}:
        return ""
    # Random TS seeks can expose a signed 33-bit PTS. Restore the period
    # nearest the indexed target before filtering and verifying pictures.
    period = (1 << 33) / 90000.
    return (f"setpts=PTS+floor(({target_pts:.12f}-T+{period/2:.12f})/"
            f"{period:.12f})*{period:.12f}/TB")


def _normalise_pts(
    raw_values: Iterable[float | None],
    *,
    nominal_fps: float,
    expected_frames: int,
) -> tuple[float, ...]:
    values = raw_values if isinstance(raw_values, (list, tuple)) else list(raw_values)
    # Container duration * nominal FPS is not a count of decoded pictures.
    frame_count = len(values)
    if frame_count <= 0:
        return tuple()
    fps = float(nominal_fps) if math.isfinite(nominal_fps) and nominal_fps > 0 else 25.0
    step = 1.0 / fps
    base = next(
        (
            float(value)
            for value in values
            if value is not None and math.isfinite(float(value))
        ),
        0.0,
    )
    result: list[float] = []
    previous = -step
    for index in range(frame_count):
        value = values[index] if index < len(values) else None
        if value is None or not math.isfinite(float(value)):
            current = previous + step
        else:
            current = float(value) - base
            if current <= previous:
                current = previous + step
        result.append(max(0.0, current))
        previous = result[-1]
    return tuple(result)


def _parse_ffprobe_pts(output: str) -> list[float]:
    """Return only timestamps belonging to actual ffprobe frame records.

    Some ffprobe builds emit blank separator lines in CSV output.  Treating
    those lines as missing frames doubles parts of the PTS index and makes the
    annotation frame drift away from mpv on longer videos.
    """
    values: list[float] = []
    for line in str(output or "").splitlines():
        token = line.strip().split(",", 1)[0].strip()
        if not token:
            continue
        try:
            value = float(token)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            values.append(value)
    return values


@dataclass(frozen=True)
class VideoPtsIndex:
    video_path: str
    pts: tuple[float, ...]
    nominal_fps: float
    exact: bool
    raw_pts: tuple[float | None, ...] = ()
    keyframes: tuple[int, ...] = ()
    estimated_frames: int = 0
    stream_clock: dict | None = None

    @cached_property
    def seekable(self) -> bool:
        return bool(self.raw_pts) and all(
            value is not None and math.isfinite(value)
            and (i == 0 or value > self.raw_pts[i-1])
            for i, value in enumerate(self.raw_pts)
        )

    @property
    def frame_count(self) -> int:
        return len(self.pts) or max(0, int(self.estimated_frames))

    def frame_to_pts(self, frame: int) -> float:
        if not self.pts:
            fps = self.nominal_fps if self.nominal_fps > 0 else 25.0
            frame = max(1, int(frame))
            if self.frame_count:
                frame = min(frame, self.frame_count)
            return (frame - 1) / fps
        index = max(0, min(int(frame) - 1, len(self.pts) - 1))
        return float(self.pts[index])

    def frame_to_seek_pts(self, frame: int) -> float:
        """Return a timestamp just inside a frame's presentation interval.

        Seeking to the exact timestamp boundary can resolve to the preceding
        decoded frame on some MP4/libmpv combinations.  A small bounded offset
        avoids that ambiguity without getting close to the next frame.
        """
        base = self.frame_to_pts(frame)
        if not self.pts:
            duration = 1.0 / (self.nominal_fps if self.nominal_fps > 0 else 25.0)
        else:
            index = max(0, min(int(frame) - 1, len(self.pts) - 1))
            if index + 1 < len(self.pts):
                duration = float(self.pts[index + 1]) - base
            elif index > 0:
                duration = base - float(self.pts[index - 1])
            else:
                duration = 1.0 / (self.nominal_fps if self.nominal_fps > 0 else 25.0)
        if not math.isfinite(duration) or duration <= 0:
            duration = 1.0 / (self.nominal_fps if self.nominal_fps > 0 else 25.0)
        offset = min(0.001, max(0.000001, duration * 0.02))
        return max(0.0, base + offset)

    def pts_to_frame(self, seconds: float, *, nearest: bool = False) -> int:
        if not self.pts:
            fps = self.nominal_fps if self.nominal_fps > 0 else 25.0
            position = max(0.0, float(seconds)) * fps
            index = int(math.ceil(position - .5)) if nearest else int(math.floor(position + 1e-7))
            frame = max(1, index + 1)
            return min(frame, self.frame_count) if self.frame_count else frame
        value = max(0.0, float(seconds))
        right = bisect.bisect_right(self.pts, value)
        index = max(0, min(right - 1, len(self.pts) - 1))
        if nearest and index + 1 < len(self.pts):
            if abs(self.pts[index + 1] - value) < abs(value - self.pts[index]):
                index += 1
        return index + 1

    @classmethod
    def fallback(cls, video_path: Path, *, nominal_fps: float, frame_count: int) -> "VideoPtsIndex":
        fps = nominal_fps if math.isfinite(nominal_fps) and nominal_fps > 0 else 25.0
        return cls(str(video_path), (), fps, False, estimated_frames=max(0, int(frame_count)))


_STREAM_ENTRIES = 'stream=avg_frame_rate,r_frame_rate,time_base,start_pts,duration_ts'

def _stream_clock(path, ffprobe, stream_index, job):
    """Read stream descriptors alongside the background picture scan."""
    if not ffprobe:
        return {}
    try:
        result = _run_probe([str(ffprobe), '-v', 'error', '-select_streams', f'v:{stream_index}',
            '-show_entries', _STREAM_ENTRIES,
            '-of', 'json', str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding='utf-8', timeout=8, job=job, **_hidden_subprocess_kwargs())
        return json.loads(result.stdout)['streams'][0]
    except (KeyError, ValueError, IndexError, OSError, subprocess.SubprocessError):
        return {}


def _load_or_build_video_pts_index(
    video_path: str | Path,
    *,
    ffprobe_path: str,
    nominal_fps: float,
    expected_frames: int,
    stream_index: int = 0,
    ffmpeg_path=None,
    hwaccel="auto",
    threads=4,
    workers=0,
    progress=None,
    job=None,
    index_path=None,
) -> VideoPtsIndex:
    path = Path(video_path)
    signature = _source_signature(path, stream_index)
    cache_path = Path(index_path) if index_path else _cache_path(signature)
    if index_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        # Older MP4-family caches may count packets rather than decoded pictures.
        decoded_cache = cached.get("verified_decoded") is True
        requires_decoded_cache = path.suffix.lower() in {'.mp4', '.mov', '.m4v'}
        if cached.get("signature") == signature and (decoded_cache or not requires_decoded_cache):
            pts = tuple(float(value) for value in cached.get("pts", ()))
            if pts:
                return VideoPtsIndex(str(path), pts, float(nominal_fps), True,
                                     tuple(cached.get("raw_pts", ())), tuple(cached.get("keyframes", ())),
                                     stream_clock=cached.get('stream_clock') or {})
    except Exception:
        pass

    sibling = Path(ffprobe_path).with_name("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    ffmpeg = Path(ffmpeg_path) if ffmpeg_path else sibling
    stream_clock = None
    if ffmpeg.is_file():
        try:
            raw, keyframes = _scan_parallel_index(path, ffmpeg, ffprobe_path=ffprobe_path,
                stream_index=stream_index, hwaccel=hwaccel, threads=threads, workers=workers,
                progress=progress, job=job)
        except InterruptedError:
            raise
        except RuntimeError:
            # Unsupported hardware formats still use the same verified decoder.
            try:
                raw, keyframes = _scan_picture_index(path, ffmpeg, stream_index=stream_index,
                    hwaccel="none", threads=threads, progress=progress, job=job)
            except RuntimeError:
                raw, keyframes, stream_clock = _scan_probe_index(path, ffprobe_path, stream_index, job=job)
    else:
        raw, keyframes, stream_clock = _scan_probe_index(path, ffprobe_path, stream_index, job=job)

    if progress:
        progress("finalizing", len(raw), raw[0] if raw else None)
    pts = _normalise_pts(raw, nominal_fps=float(nominal_fps), expected_frames=int(expected_frames))
    if not pts:
        raise RuntimeError("ffprobe returned no video-frame timestamps")
    if stream_clock is None:
        stream_clock = _stream_clock(path, ffprobe_path, stream_index, job)
    payload = {"signature": signature, "stream_clock": stream_clock, "pts": pts, "raw_pts": raw, "keyframes": keyframes,
               "verified_decoded": True}
    temporary = cache_path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary, cache_path)
    except OSError:
        temporary.unlink(missing_ok=True)
        if index_path:
            raise
    return VideoPtsIndex(str(path), pts, float(nominal_fps), True, tuple(raw), tuple(keyframes),
                         stream_clock=stream_clock)


def _scan_parallel_index(path, ffmpeg, *, ffprobe_path, stream_index=0, hwaccel="auto",
                         threads=4, workers=0, progress=None, job=None):
    if workers == 1:
        return _scan_picture_index(path, ffmpeg, stream_index=stream_index,
            hwaccel=hwaccel, threads=threads, progress=progress, job=job)
    try:
        probe = _run_probe([str(ffprobe_path), "-v", "error", "-select_streams", f"v:{stream_index}",
            "-show_entries", "stream=width,height,duration,start_time:format=duration", "-of", "json", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            timeout=20, job=job, **_hidden_subprocess_kwargs())
        info = json.loads(probe.stdout)
        stream = info["streams"][0]
        duration = float(stream.get("duration", info.get("format", {}).get("duration", 0)))
        origin = float(stream.get("start_time", 0))
        pixels = int(stream["width"]) * int(stream["height"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        duration, pixels, origin = 0, 0, 0
    from media.resources import IndexConcurrency
    control = IndexConcurrency(workers, pixels)
    if duration < 12 or not math.isfinite(duration) or control.maximum == 1 or (not control.capacity(0) and job is None):
        return _scan_picture_index(path, ffmpeg, stream_index=stream_index,
            hwaccel=hwaccel, threads=threads, progress=progress, job=job)
    # Small segments let later work adapt without killing a decoder in mid-scan.
    count = max(control.maximum, min(256, math.ceil(duration/30))) if not workers else (
            control.maximum if duration < 120 else min(256, control.maximum*4))
    totals = [0] * count
    lock = threading.Lock()
    def scan(part):
        start = max(0., duration*part/count - 2.)
        length = duration*(part+1)/count + 2. - start if part+1 < count else None
        started = time.monotonic()
        def report(stage, frames=0, first_pts=None):
            with lock:
                totals[part] = frames
                if progress:
                    progress("scanning", sum(totals), first_pts if part == 0 else None)
        options = dict(stream_index=stream_index, threads=threads, progress=report, job=job,
            start_seconds=start, duration=length, publish_prefix=part == 0, time_origin=origin)
        try:
            result = _scan_picture_index(path, ffmpeg, hwaccel=hwaccel, **options)
        except RuntimeError:
            result = _scan_picture_index(path, ffmpeg, hwaccel="none", **options)
        return result, len(result[0])/max(.001, time.monotonic()-started)
    results = [None]*count
    raw, keys = [], []
    next_join = 0
    active = {}
    next_part = 0
    from concurrent.futures import wait, FIRST_COMPLETED
    with ThreadPoolExecutor(max_workers=control.maximum, thread_name_prefix="video-index-part") as pool:
        last_completion = time.monotonic()
        wave_frames = 0
        while next_part < count or active:
            if job is not None and job.cancel_requested.is_set():
                raise InterruptedError("Video indexing cancelled")
            capacity = 0 if active else control.capacity(0)
            while next_part < count and len(active) < capacity:
                active[pool.submit(scan, next_part)] = next_part
                next_part += 1
            if job is not None:
                job.index_workers = len(active)
            if not active:
                if progress:
                    progress("waiting for memory", sum(totals))
                if job is not None:
                    job.cancel_requested.wait(.25)
                else:
                    time.sleep(.25)
                continue
            finished, _ = wait(active, timeout=.25, return_when=FIRST_COMPLETED)
            for future in finished:
                part = active.pop(future)
                result, rate = future.result()
                results[part] = result
                wave_frames += len(result[0])
            while next_join < count and results[next_join] is not None:
                values, part_keys = results[next_join]
                if not values or any(t is None or not math.isfinite(t) or (i and t <= values[i-1]) for i,t in enumerate(values)):
                    raise RuntimeError("Parallel index segment has ambiguous timestamps")
                if not raw:
                    raw, keys = values, part_keys
                else:
                    offset = bisect.bisect_left(raw, values[0]-2e-6)
                    overlap = min(len(raw)-offset, len(values))
                    if overlap <= 0 or any(abs(raw[offset+i]-values[i]) > 2e-6 for i in range(overlap)):
                        raise RuntimeError("Parallel index segments do not share the same pictures")
                    previous = len(raw)
                    if ({k-offset for k in keys if offset < k <= offset+overlap} !=
                            {k for k in part_keys if k <= overlap}):
                        raise RuntimeError("Parallel index keyframes disagree on the overlap")
                    keys.extend(offset+k for k in part_keys if offset+k > previous)
                    raw.extend(values[overlap:])
                results[next_join] = None
                next_join += 1
                if job is not None:
                    job.partial_raw_pts = raw
                    job.partial_valid = True
            # Compare aggregate throughput only after a whole admission wave.
            if finished and not active:
                now = time.monotonic()
                control.completed(wave_frames/max(.001, now-last_completion))
                last_completion, wave_frames = now, 0
    return raw, keys


def _scan_picture_index(path, ffmpeg, *, stream_index=0, hwaccel="auto", threads=4,
                        progress=None, job=None, start_seconds=0., duration=None, publish_prefix=True,
                        time_origin=0.):
    from media.decoding import ffmpeg_hwaccel_args
    hw = str(hwaccel).lower()
    if hw == "auto" and os.name == "nt":
        hw = "d3d11va"
    command = [str(ffmpeg), "-hide_banner", "-nostats", "-loglevel", "info",
        "-copyts", "-threads", str(max(1, min(8, int(threads or 4)))),
        *ffmpeg_hwaccel_args(hw), "-skip_idct", "all", "-skip_loop_filter", "all"]
    if start_seconds:
        command += ["-ss", f"{start_seconds:.9f}", "-noaccurate_seek"]
    if duration is not None:
        command += ["-t", f"{duration:.9f}"]
    unwrap = mpegts_timestamp_filter(path, start_seconds + time_origin) if start_seconds else ""
    filters = (unwrap + "," if unwrap else "") + "showinfo=checksum=0"
    command += ["-i", str(path), "-map", f"0:v:{int(stream_index)}", "-an", "-sn", "-dn",
        "-vf", filters, "-fps_mode", "passthrough", "-threads", "1", "-f", "null", "-"]
    cancelled = getattr(job, "cancel_requested", None)
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("Video indexing cancelled")
    options = _hidden_subprocess_kwargs()
    if os.name == "nt":
        options["creationflags"] |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
    raw, keyframes = [], []
    if job is not None and publish_prefix:
        job.partial_raw_pts = raw
        job.partial_valid = True
    recent = deque(maxlen=12)
    base = None
    reported_at = 0.
    pattern = re.compile(r"\bn:\s*(\d+)\s+pts:\s*(NOPTS|-?\d+).*?\biskey:\s*(\d+)")
    if progress:
        progress("scanning", 0)
    with _probe_lock:
        if _probe_shutdown:
            raise InterruptedError("Video indexing is shutting down")
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **options)
        _probe_processes.add(process)
        if job is not None:
            job.index_processes.add(process)
    try:
        for line in process.stderr:
            if cancelled is not None and cancelled.is_set():
                raise InterruptedError("Video indexing cancelled")
            if "showinfo" not in line:
                recent.append(line.strip())
                continue
            time_base = re.search(r"config in time_base:\s*(\d+)/(\d+)", line)
            if time_base:
                base = int(time_base[1]) / int(time_base[2])
            match = pattern.search(line)
            if match is None:
                continue
            if int(match[1]) != len(raw):
                raise RuntimeError("Video index decoder did not report consecutive pictures")
            stamp = int(match[2]) * base if match[2] != "NOPTS" and base is not None else None
            if job is not None and publish_prefix and (stamp is None or (raw and (raw[-1] is None or stamp <= raw[-1]))):
                job.partial_valid = False
            raw.append(stamp)
            if int(match[3]):
                keyframes.append(len(raw))
            now = time.monotonic()
            if progress and (len(raw) == 1 or now - reported_at >= .25):
                progress("scanning", len(raw), raw[0])
                reported_at = now
        code = process.wait()
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("Video indexing cancelled")
        if code or not raw:
            raise RuntimeError("Video index decoder failed: " + "\n".join(recent))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stderr.close()
        with _probe_lock:
            _probe_processes.discard(process)
            if job is not None:
                job.index_processes.discard(process)
    return raw, keyframes


def _scan_probe_index(path, ffprobe_path, stream_index, *, job=None):
    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-select_streams",
        f"v:{int(stream_index)}",
        "-show_entries",
        "frame=best_effort_timestamp_time,key_frame:" + _STREAM_ENTRIES,
        "-of",
        "json",
        str(path),
    ]
    completed = _run_probe(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=None,
        check=False,
        job=job,
        **_hidden_subprocess_kwargs(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"ffprobe exited with {completed.returncode}"
        raise RuntimeError(detail)
    if completed.stdout.lstrip().startswith('{'):
        payload = json.loads(completed.stdout)
        records = payload.get('frames', [])
        stream = (payload.get('streams') or [{}])[0]
        raw = []
        keyframes = []
        for i, record in enumerate(records):
            try:
                value = float(record.get('best_effort_timestamp_time'))
                raw.append(value if math.isfinite(value) else None)
            except (ValueError, TypeError):
                raw.append(None)
            if record.get('key_frame') == 1:
                keyframes.append(i+1)
    else:
        raw = _parse_ffprobe_pts(completed.stdout)
        keyframes = []
        stream = {}
    return raw, keyframes, stream
