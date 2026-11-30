from __future__ import annotations
from enum import Enum
from enum import auto
from pathlib import Path
import ctypes
import ctypes.util
import locale
import math
import sys
from app.paths import bundled_candidate


def resolve_libmpv_library(path_text: str = "") -> str | None:
    """Explicit user path, portable runtime, then system loader search."""
    if sys.platform == "win32":
        names = ("mpv-2.dll", "libmpv-2.dll", "mpv.dll", "libmpv.dll")
        runtime_dir = "runtime/bin"
    elif sys.platform == "darwin":
        names = ("libmpv.2.dylib", "libmpv.dylib", "mpv.dylib")
        runtime_dir = "runtime/lib"
    else:
        names = ("libmpv.so.2", "libmpv.so", "mpv.so")
        runtime_dir = "runtime/lib"
    candidates = []
    if path_text:
        configured = bundled_candidate(path_text)
        if configured.is_dir():
            candidates.extend(configured / name for name in names)
        else:
            candidates.append(configured)
    candidates.extend(bundled_candidate(runtime_dir + "/" + name) for name in names)
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    for name in ("mpv", "libmpv", "mpv-2", "libmpv-2"):
        found = ctypes.util.find_library(name)
        if found:
            return found
    return None


MPV_FORMAT_FLAG = 3


MPV_FORMAT_INT64 = 4


MPV_FORMAT_DOUBLE = 5


MPV_RENDER_PARAM_INVALID = 0


MPV_RENDER_PARAM_API_TYPE = 1


MPV_RENDER_PARAM_OPENGL_INIT_PARAMS = 2


MPV_RENDER_PARAM_OPENGL_FBO = 3


MPV_RENDER_PARAM_FLIP_Y = 4


MPV_RENDER_API_TYPE_OPENGL = b"opengl"


GL_RGBA = 0x1908


class MpvRenderParam(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("data", ctypes.c_void_p)]


class MpvOpenGLInitParams(ctypes.Structure):
    _fields_ = [
        ("get_proc_address", ctypes.c_void_p),
        ("get_proc_address_ctx", ctypes.c_void_p),
        ("extra_exts", ctypes.c_char_p),
    ]


class MpvOpenGLFBO(ctypes.Structure):
    _fields_ = [
        ("fbo", ctypes.c_int),
        ("w", ctypes.c_int),
        ("h", ctypes.c_int),
        ("internal_format", ctypes.c_int),
    ]


class LibMpvError(RuntimeError):
    pass


class PlaybackState(Enum):
    LOADING = auto()
    PAUSED = auto()
    PLAYING = auto()
    SEEKING = auto()
    STEPPING = auto()
    EOF = auto()


class LibMpvOpenGLRenderer:
    def __init__(self, dll_path: str, *, options=None):
        self.dll_path = str(dll_path)
        self.lib = ctypes.CDLL(self.dll_path)
        self.handle = ctypes.c_void_p()
        self.render_ctx = ctypes.c_void_p()
        self._get_proc_cb = None
        self._init_params = None
        self._update_callback = None
        self._render_update_cb = None
        self._setup_api()
        # libmpv requires LC_NUMERIC=C on every platform for its whole lifetime.
        # Qt may change it. Do not change LC_ALL or restore a non-C numeric locale.
        if locale.setlocale(locale.LC_NUMERIC) != "C":
            locale.setlocale(locale.LC_NUMERIC, "C")
        self.handle = ctypes.c_void_p(self.lib.mpv_create())
        if not self.handle:
            raise LibMpvError("mpv_create failed")
        self.set_option_string("terminal", "no")
        self.set_option_string("msg-level", "all=no")
        self.set_option_string("config", "no")
        self.set_option_string("vo", "libmpv")
        self.set_option_string("aid", "no")
        # Qt owns presentation; do not block its GUI thread waiting inside render().
        self.set_option_string("video-timing-offset", "0")
        self.set_option_string("hwdec", "auto-safe")
        from media.color import mpv_color_options
        options = {**mpv_color_options(), **(options or {})}
        # The portable runtime's explicit D3D11 device option is applied
        # after initialization, once the loaded library can report support.
        device = options.pop("d3d11-decode-device", "")
        for name, value in options.items():
            self.set_option_string(name, str(value))
        self.set_option_string("idle", "yes")
        self.set_option_string("keep-open", "yes")
        self.set_option_string("pause", "yes")
        rc = self.lib.mpv_initialize(self.handle)
        if rc < 0:
            message = self.error_string(rc)
            self.close()
            raise LibMpvError(f"mpv_initialize failed: {message}")
        if device:
            try:
                self.set_option_string("d3d11-decode-device", device)
            except LibMpvError:
                self.close()
                raise
        if self.get_string_property("options/hdr-reference-white"):
            from media.color import SDR_REFERENCE_WHITE
            self.set_option_string("hdr-reference-white", str(int(SDR_REFERENCE_WHITE)))

    def _setup_api(self) -> None:
        self.lib.mpv_create.restype = ctypes.c_void_p
        self.lib.mpv_initialize.argtypes = [ctypes.c_void_p]
        self.lib.mpv_initialize.restype = ctypes.c_int
        self.lib.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]
        self.lib.mpv_command.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
        self.lib.mpv_command.restype = ctypes.c_int
        self.lib.mpv_set_option_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        self.lib.mpv_set_option_string.restype = ctypes.c_int
        self.lib.mpv_set_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
        self.lib.mpv_set_property.restype = ctypes.c_int
        self.lib.mpv_get_property.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
        self.lib.mpv_get_property.restype = ctypes.c_int
        self.lib.mpv_free.argtypes = [ctypes.c_void_p]
        self.lib.mpv_error_string.argtypes = [ctypes.c_int]
        self.lib.mpv_error_string.restype = ctypes.c_char_p
        self.lib.mpv_render_context_create.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(MpvRenderParam)]
        self.lib.mpv_render_context_create.restype = ctypes.c_int
        self.lib.mpv_render_context_render.argtypes = [ctypes.c_void_p, ctypes.POINTER(MpvRenderParam)]
        self.lib.mpv_render_context_render.restype = ctypes.c_int
        self.lib.mpv_render_context_free.argtypes = [ctypes.c_void_p]
        self.lib.mpv_render_context_set_update_callback.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        self.lib.mpv_render_context_set_update_callback.restype = None

    def error_string(self, code: int) -> str:
        raw = self.lib.mpv_error_string(int(code))
        return raw.decode("utf-8", errors="replace") if raw else str(code)

    def check(self, code: int, context: str) -> None:
        if int(code) < 0:
            raise LibMpvError(f"{context}: {self.error_string(code)}")

    def set_option_string(self, name: str, value: str) -> None:
        self.check(self.lib.mpv_set_option_string(self.handle, name.encode("utf-8"), value.encode("utf-8")), f"set option {name}")

    def set_flag_property(self, name: str, value: bool) -> None:
        flag = ctypes.c_int(1 if value else 0)
        self.check(self.lib.mpv_set_property(self.handle, name.encode("utf-8"), MPV_FORMAT_FLAG, ctypes.byref(flag)), f"set property {name}")

    def set_double_property(self, name: str, value: float) -> None:
        number = ctypes.c_double(float(value))
        self.check(self.lib.mpv_set_property(self.handle, name.encode("utf-8"), MPV_FORMAT_DOUBLE, ctypes.byref(number)), f"set property {name}")

    def get_string_property(self, name: str) -> str:
        value = ctypes.c_char_p()
        rc = self.lib.mpv_get_property(self.handle, name.encode("utf-8"), 1, ctypes.byref(value))
        if rc < 0:
            return ""
        try:
            return value.value.decode("utf-8", errors="replace") if value.value else ""
        finally:
            self.lib.mpv_free(value)

    def get_double_property(self, name: str) -> float:
        number = ctypes.c_double(float("nan"))
        rc = self.lib.mpv_get_property(self.handle, name.encode("utf-8"), MPV_FORMAT_DOUBLE, ctypes.byref(number))
        if int(rc) < 0:
            return float("nan")
        return float(number.value)

    def get_int64_property(self, name: str) -> int | None:
        number = ctypes.c_int64(0)
        rc = self.lib.mpv_get_property(
            self.handle,
            name.encode("utf-8"),
            MPV_FORMAT_INT64,
            ctypes.byref(number),
        )
        if int(rc) < 0:
            return None
        return int(number.value)

    def get_flag_property(self, name: str) -> bool | None:
        flag = ctypes.c_int(0)
        rc = self.lib.mpv_get_property(
            self.handle,
            name.encode("utf-8"),
            MPV_FORMAT_FLAG,
            ctypes.byref(flag),
        )
        if int(rc) < 0:
            return None
        return bool(flag.value)

    def active_video_decoder(self, path: Path | None) -> str:
        """Report decoding only after the requested file has configured video output."""
        if path is None:
            return ""
        current_path = self.get_string_property("path")
        if (not current_path or Path(current_path) != Path(path)
                or self.get_flag_property("seeking") is not False
                or not self.get_string_property("video-out-params/pixelformat")):
            return ""
        return self.get_string_property("hwdec-current")

    def command(self, *args: str) -> None:
        encoded = [str(arg).encode("utf-8") for arg in args]
        argv = (ctypes.c_char_p * (len(encoded) + 1))(*encoded, None)
        self.check(self.lib.mpv_command(self.handle, argv), "mpv command")

    def set_update_callback(self, callback) -> None:
        self._update_callback = callback
        if self.render_ctx:
            if callback is None:
                self.lib.mpv_render_context_set_update_callback(self.render_ctx, None, None)
                self._render_update_cb = None
            else:
                self._install_update_callback()

    def _install_update_callback(self) -> None:
        if not self.render_ctx or self._update_callback is None:
            return
        callback_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p)

        def render_update(_ctx) -> None:
            try:
                self._update_callback()
            except Exception:
                pass

        self._render_update_cb = callback_type(render_update)
        self.lib.mpv_render_context_set_update_callback(
            self.render_ctx,
            ctypes.cast(self._render_update_cb, ctypes.c_void_p),
            None,
        )

    def ensure_render_context(self) -> None:
        if self.render_ctx:
            return
        get_proc_type = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)

        def get_proc(_ctx, name):
            try:
                from PySide6.QtGui import QOpenGLContext

                qt_ctx = QOpenGLContext.currentContext()
                if qt_ctx is None:
                    return None
                proc = qt_ctx.getProcAddress(name.decode("ascii", errors="ignore"))
                try:
                    return int(proc)
                except Exception:
                    pass
                try:
                    return int(proc.__int__())
                except Exception:
                    pass
                try:
                    return int(ctypes.cast(proc, ctypes.c_void_p).value or 0)
                except Exception:
                    return None
            except Exception:
                return None

        self._get_proc_cb = get_proc_type(get_proc)
        self._init_params = MpvOpenGLInitParams(ctypes.cast(self._get_proc_cb, ctypes.c_void_p), None, None)
        api = ctypes.c_char_p(MPV_RENDER_API_TYPE_OPENGL)
        params = (MpvRenderParam * 3)(
            MpvRenderParam(MPV_RENDER_PARAM_API_TYPE, ctypes.cast(api, ctypes.c_void_p)),
            MpvRenderParam(MPV_RENDER_PARAM_OPENGL_INIT_PARAMS, ctypes.cast(ctypes.byref(self._init_params), ctypes.c_void_p)),
            MpvRenderParam(MPV_RENDER_PARAM_INVALID, None),
        )
        ctx = ctypes.c_void_p()
        self.check(self.lib.mpv_render_context_create(ctypes.byref(ctx), self.handle, params), "mpv_render_context_create")
        self.render_ctx = ctx
        self._install_update_callback()

    def render(self, fbo: int, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            return
        self.ensure_render_context()
        fbo_struct = MpvOpenGLFBO(int(fbo), int(width), int(height), GL_RGBA)
        flip = ctypes.c_int(1)
        params = (MpvRenderParam * 3)(
            MpvRenderParam(MPV_RENDER_PARAM_OPENGL_FBO, ctypes.cast(ctypes.byref(fbo_struct), ctypes.c_void_p)),
            MpvRenderParam(MPV_RENDER_PARAM_FLIP_Y, ctypes.cast(ctypes.byref(flip), ctypes.c_void_p)),
            MpvRenderParam(MPV_RENDER_PARAM_INVALID, None),
        )
        self.check(self.lib.mpv_render_context_render(self.render_ctx, params), "mpv_render_context_render")

    def loadfile(self, path: Path) -> None:
        # Transport-stream seeks can land after the requested keyframe. Decode
        # from a little earlier; keep the requested presentation time unchanged.
        self.set_double_property('hr-seek-demuxer-offset',
                                 1.0 if Path(path).suffix.lower() in {'.mts', '.m2ts', '.ts'} else 0.0)
        self.command("loadfile", str(path), "replace")
        self.set_flag_property("pause", True)

    def seek_frame(self, frame: int, fps: float) -> None:
        fps = fps if math.isfinite(fps) and fps > 0 else 25.0
        seconds = max(0.0, (max(1, int(frame)) - 1) / fps)
        self.seek_pts(seconds)

    def seek_pts(self, seconds: float) -> None:
        seconds = max(0.0, float(seconds))
        self.command("seek", f"{seconds:.9f}", "absolute+exact")

    def set_paused(self, paused: bool) -> None:
        self.set_flag_property("pause", bool(paused))

    def set_speed(self, speed: float) -> None:
        self.set_double_property("speed", max(0.01, float(speed)))

    def close(self) -> None:
        if self.render_ctx:
            try:
                self.lib.mpv_render_context_set_update_callback(self.render_ctx, None, None)
                self._update_callback = None
                self._render_update_cb = None
                self.lib.mpv_render_context_free(self.render_ctx)
            except Exception:
                pass
            self.render_ctx = ctypes.c_void_p()
        if self.handle:
            try:
                self.lib.mpv_terminate_destroy(self.handle)
            except Exception:
                pass
            self.handle = ctypes.c_void_p()
