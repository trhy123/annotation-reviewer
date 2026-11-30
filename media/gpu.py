"""Adapter selection without changing global driver or display settings."""
from __future__ import annotations
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import uuid
from functools import lru_cache


def _indirect_display_adapter(luid):
    # IddCx / remote-display adapters can copy the physical GPU's description.
    # Preserve DXGI's real indices and retain distinct physical GPUs.
    class Open(ctypes.Structure):
        _fields_ = [("luid", ctypes.c_longlong), ("handle", ctypes.c_uint)]
    class Query(ctypes.Structure):
        _fields_ = [("handle", ctypes.c_uint), ("kind", ctypes.c_uint),
                    ("data", ctypes.c_void_p), ("size", ctypes.c_uint)]
    try:
        gdi = ctypes.WinDLL("gdi32")
        for name, structure in (("D3DKMTOpenAdapterFromLuid", Open), ("D3DKMTQueryAdapterInfo", Query)):
            function = getattr(gdi, name)
            function.argtypes = [ctypes.POINTER(structure)]
            function.restype = ctypes.c_long
        gdi.D3DKMTCloseAdapter.argtypes = [ctypes.POINTER(ctypes.c_uint)]
        gdi.D3DKMTCloseAdapter.restype = ctypes.c_long
        opened = Open(luid)
        if gdi.D3DKMTOpenAdapterFromLuid(ctypes.byref(opened)) < 0:
            return False
        try:
            flags = ctypes.c_uint()
            query = Query(opened.handle, 15, ctypes.addressof(flags), ctypes.sizeof(flags))  # KMTQAITYPE_ADAPTERTYPE
            return gdi.D3DKMTQueryAdapterInfo(ctypes.byref(query)) >= 0 and bool(flags.value & (1 << 6))
        finally:
            gdi.D3DKMTCloseAdapter(ctypes.byref(ctypes.c_uint(opened.handle)))
    except (OSError, AttributeError):
        return False


@lru_cache(maxsize=1)
def windows_adapters():
    if sys.platform != "win32":
        return []
    class Desc(ctypes.Structure):
        _fields_ = [("name", ctypes.c_wchar*128), ("vendor", ctypes.c_uint), ("device", ctypes.c_uint),
                    ("subsystem", ctypes.c_uint), ("revision", ctypes.c_uint),
                    ("video_ram", ctypes.c_size_t), ("system_ram", ctypes.c_size_t),
                    ("shared_ram", ctypes.c_size_t), ("luid", ctypes.c_longlong), ("flags", ctypes.c_uint)]
    def method(obj, index, result, *args):
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(vtable[index])
    factory = ctypes.c_void_p()
    results = []
    try:
        guid = (ctypes.c_ubyte*16).from_buffer_copy(uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le)
        create = ctypes.WinDLL("dxgi").CreateDXGIFactory1
        create.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        create.restype = ctypes.c_long
        if create(ctypes.byref(guid), ctypes.byref(factory)) < 0:
            return results
        for index in range(32):
            adapter = ctypes.c_void_p()
            if method(factory, 12, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(factory, index, ctypes.byref(adapter)) < 0:
                break
            try:
                desc = Desc()
                if method(adapter, 10, ctypes.c_long, ctypes.POINTER(Desc))(adapter, ctypes.byref(desc)) >= 0 and not desc.flags & 2:
                    if not _indirect_display_adapter(desc.luid):
                        results.append((str(index), desc.name))
            finally:
                method(adapter, 2, ctypes.c_ulong)(adapter)
    except (OSError, AttributeError):
        pass
    finally:
        if factory:
            method(factory, 2, ctypes.c_ulong)(factory)
    return results


@lru_cache(maxsize=8)
def decode_devices(hw):
    if hw in ("d3d11va", "dxva2"):
        return windows_adapters()
    if hw == "cuda":
        from media.decoding import hidden_subprocess_kwargs
        try:
            run = subprocess.run(["nvidia-smi", "--query-gpu=index,name", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=2, **hidden_subprocess_kwargs())
            return [tuple(x.strip() for x in line.split(",", 1)) for line in run.stdout.splitlines() if "," in line]
        except (OSError, subprocess.SubprocessError):
            return []
    if hw in ("vaapi", "qsv") and sys.platform.startswith("linux"):
        return [(str(path), path.name) for path in sorted(Path("/dev/dri").glob("renderD*"))]
    return []


def set_render_preference(preference):
    """Windows applies its per-executable preference on the next process start."""
    if sys.platform != "win32":
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\DirectX\UserGpuPreferences") as key:
        executable = str(Path(sys.executable).resolve())
        try:
            current = str(winreg.QueryValueEx(key, executable)[0])
        except FileNotFoundError:
            current = ""
        flags = [item for item in current.split(";") if item and not item.startswith("GpuPreference=")]
        if preference != "auto":
            flags.append("GpuPreference="+("2" if preference == "high" else "1"))
        if flags:
            winreg.SetValueEx(key, executable, 0, winreg.REG_SZ, ";".join(flags)+";")
        elif current:
            winreg.DeleteValue(key, executable)


def prepare_render_environment(settings):
    # Qt/WGL cannot migrate an existing context between adapters.
    if sys.platform.startswith("linux"):
        value = str(settings.value("decoder/render_gpu", "auto"))
        if value in ('0', '1'):
            os.environ["DRI_PRIME"] = value


def opengl_environment(mode):
    if mode == "software":
        if sys.platform == "win32":
            return {"QT_OPENGL": "software", "AR_REQUIRE_SOFTWARE_GL": "1"}
        if sys.platform.startswith("linux"):
            return {"LIBGL_ALWAYS_SOFTWARE": "1", "AR_REQUIRE_SOFTWARE_GL": "1"}
    if mode == "hardware":
        return {"QT_OPENGL": "desktop", "AR_REQUIRE_HARDWARE_GL": "1"}
    return {}


def software_opengl(renderer):
    return any(name in renderer.lower() for name in (
        "llvmpipe", "softpipe", "gdi generic", "swiftshader", "software rasterizer", "swrast",
    ))


def render_gpu_name(context):
    if context is None:
        return ""
    address = int(context.getProcAddress("glGetString"))
    if not address:
        return ""
    function_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    get_string = function_type(ctypes.c_char_p, ctypes.c_uint)(address)
    return (get_string(0x1F01) or b"").decode("utf-8", errors="replace")


def mpv_device_options(hw, device):
    if hw in ("", "auto"):
        return {"hwdec":"auto-safe"}
    if hw == "none":
        return {"hwdec":"no"}
    names = {"d3d11va":"d3d11va-copy", "dxva2":"dxva2-copy", "cuda":"nvdec-copy",
             "vaapi":"vaapi-copy", "videotoolbox":"videotoolbox"}
    result = {"hwdec":names.get(hw, "auto-safe")}
    if device and device != "auto":
        if hw == "d3d11va" and str(device) in dict(windows_adapters()):
            result["d3d11-decode-device"] = str(device)
        elif hw == "cuda":
            result["cuda-decode-device"] = str(device)
        elif hw == "vaapi":
            result["vaapi-device"] = str(device)
    return result
