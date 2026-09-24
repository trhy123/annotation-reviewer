from __future__ import annotations

import bisect
import hashlib
import json
import math
import os
import subprocess
import tempfile
from uuid import uuid4
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


PTS_CACHE_VERSION = 3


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


def load_or_build_video_pts_index(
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
    completed = subprocess.run(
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
