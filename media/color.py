"""One source-color policy for libmpv, decoded previews and thumbnails."""
from __future__ import annotations
from math import isfinite, log2
from functools import lru_cache
from threading import Lock

SDR_REFERENCE_WHITE = 203.0
DEFAULTS = dict(source="auto", range="auto", hdr="auto", peak=0)
SOURCE_CHOICES = ("auto", "bt601", "bt709", "bt2020", "pq", "hlg")
_live_settings = None


def color_settings():
    global _live_settings
    if _live_settings is None:
        from PySide6.QtCore import QSettings
        from app.config import SETTINGS_INI_PATH
        settings = QSettings(str(SETTINGS_INI_PATH), QSettings.IniFormat)
        _live_settings = {key: settings.value("color/"+key, default) for key, default in DEFAULTS.items()}
    return dict(_live_settings)


def configure_color(values):
    global _live_settings
    _live_settings = {key: values.get(key, default) for key, default in DEFAULTS.items()}


def source_color(stream, settings=None):
    settings = color_settings() if settings is None else settings
    source = settings.get("source", "auto")
    matrix = stream.get("color_space")
    if matrix in (None, "unknown", "unspecified"):
        matrix = "bt709" if int(stream.get("width", 0)) >= 1280 or int(stream.get("height", 0)) > 576 else "smpte170m"
    primaries = stream.get("color_primaries")
    if primaries in (None, "unknown", "unspecified"):
        primaries = "bt2020" if str(matrix).startswith("bt2020") else "bt709" if matrix == "bt709" else "smpte170m"
    transfer = stream.get("color_transfer", "bt709")
    if transfer in (None, "unknown", "unspecified"):
        transfer = "bt709"
    if source != "auto":
        matrix, primaries, transfer = {
            "bt601": ("smpte170m", "smpte170m", "smpte170m"),
            "bt709": ("bt709", "bt709", "bt709"),
            "bt2020": ("bt2020nc", "bt2020", "bt2020-10"),
            "pq": ("bt2020nc", "bt2020", "smpte2084"),
            "hlg": ("bt2020nc", "bt2020", "arib-std-b67"),
        }.get(source, (matrix, primaries, transfer))
    levels = settings.get("range", "auto")
    if levels == "auto":
        levels = stream.get("color_range")
        if levels not in ("pc", "tv"):
            levels = "pc" if str(stream.get("pix_fmt", "")).startswith(("yuvj", "rgb", "bgr", "gbr")) else "tv"
    levels = {"full":"pc", "limited":"tv"}.get(levels, levels)
    hdr = transfer in ("smpte2084", "arib-std-b67")
    try:
        peak = float(settings.get("peak", 0) or 0)
    except (TypeError, ValueError):
        peak = 0.
    if not peak:
        from fractions import Fraction
        for side in stream.get("side_data_list", []):
            for key in ("max_content", "max_luminance"):
                try:
                    candidate = float(Fraction(str(side.get(key, 0))))
                    if candidate > 0:
                        peak = max(peak, candidate)
                except (ValueError, ZeroDivisionError):
                    pass
    peak = min(10000., max(100., peak)) if isfinite(peak) and peak else 1000.
    return dict(matrix=matrix, primaries=primaries, transfer=transfer, range=levels, hdr=hdr,
                tone_map=hdr and settings.get("hdr", "auto") != "off", peak=peak)


def scale_options(stream, settings=None):
    info = source_color(stream, settings)
    if not str(stream.get("pix_fmt", "")).startswith(("yuv", "nv12", "p010", "p012", "p016")):
        return ""
    matrix = {"bt470bg":"bt601", "smpte170m":"bt601", "bt2020nc":"bt2020",
              "bt2020ncl":"bt2020", "bt2020c":"bt2020"}.get(info["matrix"], info["matrix"])
    if matrix not in ("bt601", "bt709", "bt2020", "smpte240m", "fcc"):
        return ""
    return f"in_color_matrix={matrix}:in_range={info['range']}:out_range=pc"


_cube_directory = None
_cube_lock = Lock()


def _map_hdr_rgb(rgb, transfer, primaries, peak, tone_map):
    import numpy as np
    if transfer == "smpte2084":
        power = rgb**(1/78.84375)
        rgb = (np.maximum(power-.8359375, 0)/(18.8515625-18.6875*power))**(1/.1593017578125)
        rgb *= 10000/SDR_REFERENCE_WHITE
    else:
        rgb = np.where(rgb <= .5, rgb*rgb/3,
                       (np.exp((rgb-.55991073)/.17883277)+.28466892)/12)
        luma = np.einsum("...j,j->...", rgb, [.2627, .6780, .0593])
        gamma = 1.2 * 1.111**log2(peak/1000.)
        rgb *= (peak/SDR_REFERENCE_WHITE)*np.maximum(luma, 1e-6)[...,None]**(gamma-1)
    if primaries == "bt2020":
        matrix = np.array([[1.660491,-.587641,-.072850],[-.124550,1.132900,-.008349],
                           [-.018151,-.100579,1.118730]])
        rgb = np.einsum("...j,ij->...i", rgb, matrix)
    if tone_map:
        luma = np.einsum("...j,j->...", rgb, [.2126,.7152,.0722])
        over = np.maximum(luma-2,1e-6)/np.maximum(luma,1e-6)
        rgb = rgb*(1-over[...,None])+luma[...,None]*over[...,None]
    signal = np.maximum(rgb.max(axis=-1),1e-6)
    if tone_map:
        def hable(x):
            return (x*(.15*x+.05)+.004)/(x*(.15*x+.5)+.06)-.02/.3
        mapped = hable(signal)/hable(peak/SDR_REFERENCE_WHITE)
    else:
        mapped = np.minimum(signal,1)
    rgb *= (mapped/signal)[...,None]
    rgb = np.clip(rgb,0,1)
    return np.where(rgb <= .0031308,12.92*rgb,1.055*rgb**(1/2.4)-.055)


@lru_cache(maxsize=16)
def _hdr_cube_file(transfer, primaries, peak, tone_map):
    """Generate once per color policy; never evaluate HDR equations per frame."""
    import hashlib
    import tempfile
    from pathlib import Path
    import numpy as np
    global _cube_directory
    with _cube_lock:
        if _cube_directory is None:
            base = Path(tempfile.gettempdir())/"AnnotationReviewerGUI"/"color"
            base.mkdir(parents=True,exist_ok=True)
            _cube_directory = tempfile.TemporaryDirectory(prefix="lut-",dir=base,ignore_cleanup_errors=True)
        signature = hashlib.sha256(repr((transfer,primaries,peak,tone_map)).encode()).hexdigest()[:24]
        path = Path(_cube_directory.name)/(signature+".cube")
        if not path.exists():
            size = 33
            values = np.linspace(0,1,size)
            blue,green,red = np.meshgrid(values,values,values,indexing="ij")
            rgb = np.stack((red,green,blue),axis=-1)
            mapped = _map_hdr_rgb(rgb,transfer,primaries,peak,tone_map)
            np.savetxt(path,mapped.reshape(-1,3),fmt="%.7f",
                header=f"LUT_3D_SIZE {size}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1",comments="")
        return path


def ffmpeg_color_filter(stream, settings=None):
    """Keep SDR's inexpensive path; HDR uses a reusable tetrahedral 3D LUT."""
    info = source_color(stream, settings)
    scale = scale_options(stream, settings)
    filters = ["scale="+scale] if scale else []
    if info["hdr"]:
        path = _hdr_cube_file(info["transfer"],info["primaries"],info["peak"],info["tone_map"])
        # Quotes protect graph separators; the backslash protects the drive
        # colon in FFmpeg's option parser (argv is passed without a shell).
        filename = path.as_posix().replace(":", "\\:").replace("'", "'\\''")
        filters += ["format=gbrp16le", f"lut3d=file='{filename}':interp=tetrahedral",
                    "setparams=color_primaries=bt709:color_trc=iec61966-2-1:colorspace=gbr:range=full"]
    elif info["primaries"] == "bt2020":
        filters += [f"colorspace=iall=bt2020:itrc=bt2020-10:irange={info['range']}:all=bt709:range=pc"]
    return ",".join(filters)


def mpv_color_options(settings=None, stream=None):
    settings = color_settings() if settings is None else settings
    source = settings.get("source", "auto")
    vf = []
    profiles = {
        "bt601":"colormatrix=bt.601:primaries=bt.601-525:gamma=bt.1886",
        "bt709":"colormatrix=bt.709:primaries=bt.709:gamma=bt.1886",
        "bt2020":"colormatrix=bt.2020-ncl:primaries=bt.2020:gamma=bt.1886",
        "pq":"colormatrix=bt.2020-ncl:primaries=bt.2020:gamma=pq",
        "hlg":"colormatrix=bt.2020-ncl:primaries=bt.2020:gamma=hlg",
    }
    if source in profiles:
        vf.append(profiles[source])
    levels = settings.get("range", "auto")
    if levels in ("limited", "full"):
        vf.append("colorlevels="+levels)
    info = source_color(stream or {}, settings)
    if info["hdr"]:
        vf.append(f"sig-peak={info['peak']/SDR_REFERENCE_WHITE:.6f}")
        if settings.get("hdr") == "sdr":
            graph = ffmpeg_color_filter(stream or {}, settings)
            output = "format=colormatrix=bt.709:primaries=bt.709:gamma=srgb:light=display:sig-peak=1"
            filtered = "lavfi=["+graph+",format=rgb24],"+output
        else:
            filtered = "format="+":".join(vf)
        return {"vf":filtered, "target-prim":"bt.709", "target-trc":"srgb",
                "target-peak":str(int(SDR_REFERENCE_WHITE)),
                "tone-mapping":"clip" if settings.get("hdr") == "off" else "hable", "hdr-compute-peak":"no"}
    # Preserve native SDR rendering defaults and its inexpensive path.
    return {"vf":"format="+":".join(vf) if vf else "", "target-prim":"auto",
            "target-trc":"auto", "target-peak":"auto", "tone-mapping":"auto", "hdr-compute-peak":"auto"}
