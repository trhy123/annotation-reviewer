from __future__ import annotations
from PySide6.QtCore import QSettings
from media.still import IMAGE_EXTENSIONS, ImageCapture
from pathlib import Path
from typing import Any
from media.video_frame_reader import OrdinalVideoCapture
import cv2
import os
import re
import shutil
import subprocess
import json
from functools import lru_cache
from app.config import PROJECT_DIR, SETTINGS_INI_PATH, expand_portable_path
from app.paths import bundled_candidate
from app.constants import PERFORMANCE_DEFAULTS


_preview_decoder_options = None


def configure_preview_decoder(options):
    global _preview_decoder_options
    _preview_decoder_options = dict(options)


def apply_preview_decoder(capture, options=None):
    """Paused stepping/tracking use the same FFmpeg device as playback."""
    if options is None:
        options = _preview_decoder_options
    if options is None:
        settings = QSettings(str(SETTINGS_INI_PATH), QSettings.IniFormat)
        options = {key:settings.value("decoder/"+key, default) for key, default in
                   (("backend","ffmpeg"), ("hwaccel","none"), ("video_codec","auto"),
                    ("ffmpeg_seek","fast"),
                    ("device","auto"), ("threads",PERFORMANCE_DEFAULTS["decoder/threads"]))}
    capture.seek_margin = 1. if options.get("ffmpeg_seek") == "accurate" else .05
    capture.report_hw_fallback = options.get("report_hw_fallback") if options.get("hwaccel") != "auto" else None
    capture.software_fallback = False
    capture._reported_hw_fallback = False
    capture._pending_hw_fallback = None
    if options.get("backend") != "ffmpeg" or not capture.ffmpeg:
        capture.input_args = []
        capture.output_filter = ""
        capture.prefer_ffmpeg = capture.managed_color
        return
    hw = str(options.get("hwaccel","none"))
    codec, _ = auto_ffmpeg_codec(capture.path, str(options.get("video_codec","auto")), hw,
        capture.ffmpeg, capture.ffprobe, source_codec=capture.color_metadata.get("codec_name"))
    capture.input_args = ffmpeg_hwaccel_args(hw, str(options.get("device","auto")))
    if codec:
        capture.input_args += ["-c:v",codec]
    threads = max(0,int(options.get("threads",PERFORMANCE_DEFAULTS["decoder/threads"]) or 0))
    if threads:
        capture.input_args += ["-threads",str(threads)]
    formatting = ffmpeg_rawvideo_format_args(hw)
    capture.output_filter = formatting[1]+"," if formatting[0] == "-vf" else ""
    capture.color_scale_options = None
    capture.prefer_ffmpeg = True


def open_video_capture(path: Path | str, *, preview=True) -> cv2.VideoCapture | ImageCapture:
    if Path(path).suffix.lower() in IMAGE_EXTENSIONS:
        return ImageCapture(path)
    path_text = str(path)
    cap = None
    settings=QSettings(str(SETTINGS_INI_PATH),QSettings.Format.IniFormat)
    options = _preview_decoder_options or {}
    seek_mode = options.get("ffmpeg_seek", settings.value("decoder/ffmpeg_seek", "fast"))
    ffmpeg = resolve_ffmpeg_executable(options.get("ffmpeg_path", str(settings.value("decoder/ffmpeg_path", "ffmpeg"))))
    ffprobe = resolve_ffprobe_executable(options.get("ffprobe_path", str(settings.value("decoder/ffprobe_path", "ffprobe"))),
                                        ffmpeg or "ffmpeg")
    try:
        use_ffmpeg = str(QSettings(str(SETTINGS_INI_PATH), QSettings.Format.IniFormat).value("playback/use_ffmpeg_backend", "1")).lower() not in {"0", "false", "no"}
    except Exception:
        use_ffmpeg = True
    if use_ffmpeg and hasattr(cv2, "CAP_FFMPEG"):
        try:
            cap = OrdinalVideoCapture(path_text, cv2.CAP_FFMPEG,ffmpeg=ffmpeg,ffprobe=ffprobe,preview=preview,seek_mode=seek_mode)
        except Exception:
            cap = None
    if cap is None or not cap.isOpened():
        try:
            if cap is not None:
                cap.release()
        except Exception:
            pass
        cap = OrdinalVideoCapture(path_text,ffmpeg=ffmpeg,ffprobe=ffprobe,preview=preview,seek_mode=seek_mode)
    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 3)
    except Exception:
        pass
    if isinstance(cap, OrdinalVideoCapture) and preview:
        apply_preview_decoder(cap, options or None)
    return cap


def resolve_ffmpeg_executable(path_text: str) -> str | None:
    text = str(path_text or "").strip() or "ffmpeg"
    raw_path = Path(expand_portable_path(text)).expanduser()
    configured_path = bundled_candidate(raw_path)
    if configured_path.exists():
        return str(configured_path)
    found = shutil.which(text) if raw_path.name == text else None
    if found:
        return found
    if os.name == "nt":
        for candidate in [r"D:\env\ffmpeg\bin\ffmpeg.exe", r"D:\ffmpeg\bin\ffmpeg.exe"]:
            if Path(candidate).exists():
                return candidate
    return None


def resolve_ffprobe_executable(ffprobe_path_text: str = "", ffmpeg_path_text: str = "ffmpeg") -> str | None:
    probe_text = str(ffprobe_path_text or "").strip()
    if probe_text:
        raw_probe_path = Path(expand_portable_path(probe_text)).expanduser()
        probe_path = bundled_candidate(raw_probe_path)
        if probe_path.exists():
            return str(probe_path)
        found = shutil.which(probe_text) if raw_probe_path.name == probe_text else None
        if found:
            return found
    ffmpeg_text = str(ffmpeg_path_text or "").strip() or "ffmpeg"
    raw_ffmpeg_path = Path(expand_portable_path(ffmpeg_text)).expanduser()
    ffmpeg_path = bundled_candidate(raw_ffmpeg_path)
    if ffmpeg_path.exists():
        candidate = ffmpeg_path.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if candidate.exists():
            return str(candidate)
    return shutil.which("ffprobe")


def video_color_metadata(video_path, ffprobe_path) -> dict:
    try:
        path = Path(video_path)
        stat = path.stat()
        return _cached_color_metadata(str(path.resolve()), str(ffprobe_path), stat.st_size, stat.st_mtime_ns)
    except OSError:
        return {}


@lru_cache(maxsize=32)
def _cached_color_metadata(video_path, ffprobe_path, size, mtime_ns):
    try:
        result = subprocess.run([ffprobe_path, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height,pix_fmt,start_time,color_space,color_range,color_primaries,color_transfer:stream_side_data=max_luminance,max_content,max_average", "-of", "json", video_path],
            capture_output=True, text=True, encoding="utf-8", timeout=5, **hidden_subprocess_kwargs())
        return json.loads(result.stdout)["streams"][0]
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return {}


def video_color_scale_options(video_path, ffprobe_path) -> str:
    from media.color import scale_options
    return scale_options(video_color_metadata(video_path, ffprobe_path))


def probe_video_codec_name(
    video_path: Path | str,
    ffmpeg_path_text: str = "ffmpeg",
    ffprobe_path_text: str = "",
) -> str:
    ffprobe = resolve_ffprobe_executable(ffprobe_path_text, ffmpeg_path_text)
    if ffprobe:
        cmd = [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ]
        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                text=True,
                timeout=5.0,
                **hidden_subprocess_kwargs(),
            )
            text = (result.stdout or "").strip().splitlines()
            if text:
                return text[0].strip().lower()
        except Exception:
            pass
    try:
        cap = OrdinalVideoCapture(str(video_path))
        if cap.isOpened():
            fourcc_int = int(cap.get(cv2.CAP_PROP_FOURCC))
            fourcc = "".join(chr((fourcc_int >> (8 * i)) & 0xFF) for i in range(4)).strip().lower()
            cap.release()
            fourcc_map = {
                "avc1": "h264",
                "h264": "h264",
                "x264": "h264",
                "hev1": "hevc",
                "hvc1": "hevc",
                "hevc": "hevc",
                "h265": "hevc",
                "mp4v": "mpeg4",
                "xvid": "mpeg4",
                "divx": "mpeg4",
                "mjpg": "mjpeg",
                "mjpg": "mjpeg",
            }
            return fourcc_map.get(fourcc, fourcc)
        cap.release()
    except Exception:
        pass
    return ""


def auto_ffmpeg_codec(
    video_path: Path | str,
    requested_codec: str,
    hwaccel: str,
    ffmpeg_path_text: str = "ffmpeg",
    ffprobe_path_text: str = "",
    *, source_codec: str | None = None,
) -> tuple[str, str]:
    """Return (codec_arg, source_codec). Empty codec_arg means let FFmpeg auto-select."""
    requested = str(requested_codec or "auto").strip().lower()
    hw = str(hwaccel or "none").strip().lower()
    if source_codec is None:
        source_codec = probe_video_codec_name(video_path, ffmpeg_path_text, ffprobe_path_text)
    cuvid_map = {
        "h264": "h264_cuvid",
        "avc1": "h264_cuvid",
        "hevc": "hevc_cuvid",
        "h265": "hevc_cuvid",
        "av1": "av1_cuvid",
        "vp8": "vp8_cuvid",
        "vp9": "vp9_cuvid",
    }
    qsv_map = {
        "h264": "h264_qsv",
        "avc1": "h264_qsv",
        "hevc": "hevc_qsv",
        "h265": "hevc_qsv",
        "mpeg2video": "mpeg2_qsv",
        "mpeg2": "mpeg2_qsv",
        "vp9": "vp9_qsv",
    }
    if requested in {"", "auto"}:
        return "", source_codec
    if requested in {"cuda_auto", "cuvid_auto", "auto_cuvid"}:
        return cuvid_map.get(source_codec, requested), source_codec
    if requested in {"qsv_auto", "auto_qsv"}:
        return qsv_map.get(source_codec, requested), source_codec
    if requested.endswith("_cuvid"):
        expected = requested.replace("_cuvid", "")
        if expected == "hevc":
            compatible = source_codec in {"hevc", "h265"}
        elif expected == "h264":
            compatible = source_codec in {"h264", "avc1"}
        else:
            compatible = (not source_codec) or source_codec == expected
        return requested, source_codec
    return requested, source_codec


def auto_ffmpeg_hwaccel(requested_hwaccel: str, source_codec: str) -> str:
    hw = str(requested_hwaccel or "none").strip().lower()
    return hw


def ffmpeg_hwaccel_args(hwaccel: str, device: str = "") -> list[str]:
    hw = str(hwaccel or "none").strip().lower()
    if hw not in {"auto", "cuda", "d3d11va", "dxva2", "qsv", "videotoolbox", "vaapi"}:
        return []
    args = ["-hwaccel", hw]
    if device and device != "auto":
        args += ["-hwaccel_device", str(device)]
    if hw in {"cuda", "d3d11va", "qsv", "vaapi"}:
        args += ["-hwaccel_output_format", "d3d11" if hw == "d3d11va" else hw]
    return args


def ffmpeg_rawvideo_format_args(hwaccel: str) -> list[str]:
    hw = str(hwaccel or "none").strip().lower()
    if hw in {"cuda", "d3d11va", "qsv", "vaapi"}:
        return ["-vf", "hwdownload,format=nv12|p010le,format=bgr24"]
    return ["-pix_fmt", "bgr24"]


def hidden_subprocess_kwargs() -> dict[str, Any]:
    """Keep helper subprocesses from flashing console windows on Windows."""
    if os.name != "nt":
        return {}
    kwargs: dict[str, Any] = {}
    creation_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if creation_flag:
        kwargs["creationflags"] = creation_flag
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = startupinfo
    except Exception:
        pass
    return kwargs


_FFMPEG_ENCODER_CACHE: dict[tuple[str, int], tuple[frozenset[str], str]] = {}


def probe_ffmpeg_encoders(path_text: str) -> tuple[set[str], str]:
    executable = resolve_ffmpeg_executable(path_text)
    if not executable:
        return set(), "FFmpeg executable was not found."
    path = Path(executable)
    try:
        stamp = int(path.stat().st_mtime_ns) if path.exists() else 0
    except OSError:
        stamp = 0
    cache_key = (str(path.resolve() if path.exists() else executable).casefold(), stamp)
    cached = _FFMPEG_ENCODER_CACHE.get(cache_key)
    if cached is not None:
        return set(cached[0]), cached[1]
    try:
        result = subprocess.run(
            [executable, "-hide_banner", "-encoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=8.0,
            **hidden_subprocess_kwargs(),
        )
    except Exception as exc:
        return set(), f"Could not inspect FFmpeg encoders: {exc}"
    output = "\n".join(part for part in (result.stdout, result.stderr) if part)
    encoders = set(
        re.findall(r"^\s*[VAS][A-Z\.]{5}\s+(\S+)", output, flags=re.MULTILINE)
    )
    error = "" if result.returncode == 0 and encoders else (output.strip() or "FFmpeg returned no encoder list.")
    _FFMPEG_ENCODER_CACHE[cache_key] = (frozenset(encoders), error)
    return encoders, error
