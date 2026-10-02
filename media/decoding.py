from __future__ import annotations
from PySide6.QtCore import QSettings
from pathlib import Path
from typing import Any
from media.video_frame_reader import OrdinalVideoCapture
import cv2
import os
import re
import shutil
import subprocess
from app.config import PROJECT_DIR, SETTINGS_INI_PATH, expand_portable_path


def open_video_capture(path: Path | str) -> cv2.VideoCapture:
    path_text = str(path)
    cap = None
    settings=QSettings(str(SETTINGS_INI_PATH),QSettings.Format.IniFormat)
    ffmpeg=resolve_ffmpeg_executable(str(settings.value('decoder/ffmpeg_path','ffmpeg')))
    ffprobe=resolve_ffprobe_executable(str(settings.value('decoder/ffprobe_path','ffprobe')),ffmpeg or 'ffmpeg')
    try:
        use_ffmpeg = str(QSettings(str(SETTINGS_INI_PATH), QSettings.Format.IniFormat).value("playback/use_ffmpeg_backend", "1")).lower() not in {"0", "false", "no"}
    except Exception:
        use_ffmpeg = True
    if use_ffmpeg and hasattr(cv2, "CAP_FFMPEG"):
        try:
            cap = OrdinalVideoCapture(path_text, cv2.CAP_FFMPEG,ffmpeg=ffmpeg,ffprobe=ffprobe,preview=True)
        except Exception:
            cap = None
    if cap is None or not cap.isOpened():
        try:
            if cap is not None:
                cap.release()
        except Exception:
            pass
        cap = OrdinalVideoCapture(path_text,ffmpeg=ffmpeg,ffprobe=ffprobe,preview=True)
    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 3)
    except Exception:
        pass
    return cap


def resolve_ffmpeg_executable(path_text: str) -> str | None:
    text = str(path_text or "").strip() or "ffmpeg"
    raw_path = Path(expand_portable_path(text)).expanduser()
    configured_path = raw_path if raw_path.is_absolute() else PROJECT_DIR / raw_path
    if configured_path.exists():
        return str(configured_path)
    if raw_path.exists():
        return str(raw_path)
    found = shutil.which(text)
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
        probe_path = raw_probe_path if raw_probe_path.is_absolute() else PROJECT_DIR / raw_probe_path
        if probe_path.exists():
            return str(probe_path)
        found = shutil.which(probe_text)
        if found:
            return found
    ffmpeg_text = str(ffmpeg_path_text or "").strip() or "ffmpeg"
    raw_ffmpeg_path = Path(expand_portable_path(ffmpeg_text)).expanduser()
    ffmpeg_path = raw_ffmpeg_path if raw_ffmpeg_path.is_absolute() else PROJECT_DIR / raw_ffmpeg_path
    if ffmpeg_path.exists():
        candidate = ffmpeg_path.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if candidate.exists():
            return str(candidate)
    return shutil.which("ffprobe")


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
) -> tuple[str, str]:
    """Return (codec_arg, source_codec). Empty codec_arg means let FFmpeg auto-select."""
    requested = str(requested_codec or "auto").strip().lower()
    hw = str(hwaccel or "none").strip().lower()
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


def ffmpeg_hwaccel_args(hwaccel: str) -> list[str]:
    hw = str(hwaccel or "none").strip().lower()
    if hw not in {"auto", "cuda", "d3d11va", "dxva2", "qsv", "videotoolbox", "vaapi"}:
        return []
    args = ["-hwaccel", hw]
    if hw in {"cuda", "d3d11va", "qsv", "vaapi"}:
        args += ["-hwaccel_output_format", hw if hw != "cuda" else "cuda"]
    return args


def ffmpeg_rawvideo_format_args(hwaccel: str) -> list[str]:
    hw = str(hwaccel or "none").strip().lower()
    if hw in {"cuda", "d3d11va", "qsv", "vaapi"}:
        return ["-vf", "hwdownload,format=nv12,format=bgr24"]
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
