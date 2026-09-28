from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import subprocess
import tempfile
import threading
import atexit
from concurrent.futures import Future
from collections import OrderedDict
from uuid import uuid4
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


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
    with _probe_lock:
        if _probe_shutdown:
            raise RuntimeError('Video indexing is shutting down')
        process = subprocess.Popen(command, **kwargs)
        _probe_processes.add(process)
    try:
        try:
            out, error = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        return subprocess.CompletedProcess(command, process.returncode, out, error)
    finally:
        with _probe_lock:
            _probe_processes.discard(process)


def request_video_pts_index(video_path, *, ffprobe_path, nominal_fps, expected_frames=0, stream_index=0):
    """Share one background scan per source revision, including across readers.

    Daemon workers do not hold application shutdown hostage to a long scan.
    Readers must explicitly choose whether to wait for the returned Future.
    """
    signature = _source_signature(Path(video_path), stream_index)
    key = json.dumps(signature, sort_keys=True)
    with _index_jobs_lock:
        future = _index_jobs.get(key)
        if future is not None:
            _index_jobs.move_to_end(key)
            return future
        future = Future()
        _index_jobs[key] = future
        for old_key, old in list(_index_jobs.items()):
            if len(_index_jobs) <= 8:
                break
            if old.done():
                del _index_jobs[old_key]

    def build():
        try:
            with _index_slots:
                result = _load_or_build_video_pts_index(video_path, ffprobe_path=ffprobe_path,
                    nominal_fps=nominal_fps, expected_frames=expected_frames, stream_index=stream_index)
            future.set_result(result)
        except Exception as exc:
            future.set_exception(exc)
    threading.Thread(target=build, daemon=True, name='video-frame-index').start()
    return future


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
    root = Path(tempfile.gettempdir()) / "AnnotationReviewerGUI" / "pts"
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


def _cache_path(signature: dict[str, object]) -> Path:
    payload = json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return _cache_root() / f"{hashlib.sha256(payload).hexdigest()}.json"


def _normalise_pts(
    raw_values: Iterable[float | None],
    *,
    nominal_fps: float,
    expected_frames: int,
) -> tuple[float, ...]:
    values = list(raw_values)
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

    @property
    def seekable(self) -> bool:
        return bool(self.raw_pts) and all(
            value is not None and math.isfinite(value)
            and (i == 0 or value > self.raw_pts[i-1])
            for i, value in enumerate(self.raw_pts)
        )

    @property
    def frame_count(self) -> int:
        return len(self.pts)

    def frame_to_pts(self, frame: int) -> float:
        if not self.pts:
            fps = self.nominal_fps if self.nominal_fps > 0 else 25.0
            return max(0.0, (max(1, int(frame)) - 1) / fps)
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
            index = int(round(position)) if nearest else int(math.floor(position + 1e-7))
            return max(1, index + 1)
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
        pts = tuple(index / fps for index in range(max(0, int(frame_count))))
        return cls(str(video_path), pts, fps, False)


def _packet_frame_index(path, ffprobe_path, nominal_fps, stream_index):
    """Cheap container check. Only accept a complete, regular MP4 sample table.

    Transport streams, timestamp gaps, ambiguous packets and damaged inputs
    still require decoded-picture counting. A packet is not generally a frame.
    """
    if path.suffix.lower() not in {'.mp4', '.mov', '.m4v', '.mts', '.m2ts', '.ts'}:
        return None
    result = _run_probe([str(ffprobe_path), '-v', 'error', '-select_streams', f'v:{stream_index}',
        '-show_entries', 'packet=pts_time,flags:stream=codec_name,nb_frames,field_order', '-of', 'json', str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
        timeout=120., check=False, **_hidden_subprocess_kwargs())
    if result.returncode or result.stderr.strip():
        return None
    try:
        payload = json.loads(result.stdout)
        stream = payload.get('streams', [{}])[0]
        packets = payload.get('packets', [])
        if path.suffix.lower() not in {'.mp4', '.mov', '.m4v'}:
            return None
        if (stream.get('codec_name') not in {'h264', 'hevc'} or
                stream.get('field_order') not in {'progressive', 'unknown', None} or
                int(stream.get('nb_frames', 0)) != len(packets) or not packets):
            return None
        records = sorted((float(p['pts_time']), p.get('flags', '')) for p in packets)
        raw = tuple(t for t, flags in records)
        step = 1. / nominal_fps
        if any(not math.isfinite(t) or 'C' in flags or 'D' in flags for t, flags in records):
            return None
        if any(abs(b-a-step) > max(2e-6, step*.001) for a, b in zip(raw, raw[1:])):
            return None
        keys = tuple(i+1 for i, (_, flags) in enumerate(records) if 'K' in flags)
        if not keys or keys[0] != 1:
            return None
        return raw, keys
    except (ValueError, TypeError, KeyError, IndexError):
        return None


def _load_or_build_video_pts_index(
    video_path: str | Path,
    *,
    ffprobe_path: str,
    nominal_fps: float,
    expected_frames: int,
    stream_index: int = 0,
) -> VideoPtsIndex:
    path = Path(video_path)
    signature = _source_signature(path, stream_index)
    cache_path = _cache_path(signature)
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("signature") == signature:
            pts = tuple(float(value) for value in cached.get("pts", ()))
            if pts:
                return VideoPtsIndex(str(path), pts, float(nominal_fps), True,
                                     tuple(cached.get("raw_pts", ())), tuple(cached.get("keyframes", ())))
    except Exception:
        pass

    try:
        packet_index = _packet_frame_index(path, ffprobe_path, nominal_fps, stream_index)
    except (OSError, subprocess.TimeoutExpired):
        packet_index = None
    if packet_index is not None:
        raw, keyframes = packet_index
        pts = tuple(t-raw[0] for t in raw)
        payload = {'signature': signature, 'pts': pts, 'raw_pts': raw, 'keyframes': keyframes}
        temporary = cache_path.with_suffix(f'.{uuid4().hex}.tmp')
        try:
            temporary.write_text(json.dumps(payload, separators=(',', ':')), encoding='utf-8')
            os.replace(temporary, cache_path)
        except OSError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
        return VideoPtsIndex(str(path), pts, float(nominal_fps), True, raw, keyframes)

    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-select_streams",
        f"v:{int(stream_index)}",
        "-show_entries",
        "frame=best_effort_timestamp_time,key_frame",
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
        timeout=600.0,
        check=False,
        **_hidden_subprocess_kwargs(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"ffprobe exited with {completed.returncode}"
        raise RuntimeError(detail)
    if completed.stdout.lstrip().startswith('{'):
        records = json.loads(completed.stdout).get('frames', [])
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
    pts = _normalise_pts(
        raw,
        nominal_fps=float(nominal_fps),
        expected_frames=int(expected_frames),
    )
    if not pts:
        raise RuntimeError("ffprobe returned no video-frame timestamps")
    payload = {"signature": signature, "pts": pts, "raw_pts": raw, "keyframes": keyframes}
    temporary = cache_path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temporary, cache_path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except Exception:
            pass
    return VideoPtsIndex(str(path), pts, float(nominal_fps), True, tuple(raw), tuple(keyframes))
