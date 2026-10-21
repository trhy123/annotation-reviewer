"""Diagnostic checks for frozen media helpers; run with --diagnose.

Does not depend on the terminal CWD and never modifies macOS security policy.
"""
from __future__ import annotations

import ctypes
import json
import locale
import subprocess
import sys

from app.paths import application_data_root, bundled_binary_root, bundled_candidate, macos_bundle
from media.mpv import resolve_libmpv_library


def diagnose() -> int:
    binary = bundled_binary_root()
    details: dict[str, object] = {
        "bundle": str(macos_bundle()) if macos_bundle() else None,
        "binary_root": str(binary),
        "user_data_root": str(application_data_root()),
    }
    passed = True
    for name in ("ffmpeg", "ffprobe"):
        executable = bundled_candidate("runtime/bin/" + name + (".exe" if sys.platform == "win32" else ""))
        entry: dict[str, object] = {"path": str(executable), "exists": executable.is_file()}
        if executable.is_file():
            try:
                result = subprocess.run([str(executable), "-version"], capture_output=True, text=True, timeout=20)
                entry["returncode"] = result.returncode
                entry["version"] = result.stdout.splitlines()[0] if result.stdout else ""
                entry["stderr"] = result.stderr[-600:] if result.returncode else ""
                passed = passed and result.returncode == 0
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {exc}"
                passed = False
        else:
            passed = False
        details[name] = entry

    lib_path = resolve_libmpv_library()
    mpv: dict[str, object] = {"path": lib_path, "exists": bool(lib_path)}
    if lib_path:
        try:
            if sys.platform == "win32":
                from app import settings as _settings  # Registers portable DLL search directories.
            locale.setlocale(locale.LC_NUMERIC, "C")
            lib = ctypes.CDLL(str(lib_path))
            lib.mpv_create.restype = ctypes.c_void_p
            lib.mpv_initialize.argtypes = [ctypes.c_void_p]
            lib.mpv_initialize.restype = ctypes.c_int
            lib.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]
            lib.mpv_set_option_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
            lib.mpv_set_option_string.restype = ctypes.c_int
            handle = lib.mpv_create()
            mpv["created"] = bool(handle)
            if handle:
                try:
                    lib.mpv_set_option_string(handle, b"vo", b"null")
                    lib.mpv_set_option_string(handle, b"ao", b"null")
                    result = lib.mpv_initialize(handle)
                    mpv["initialize_status"] = result
                    passed = passed and result >= 0
                finally:
                    lib.mpv_terminate_destroy(handle)
            else:
                passed = False
        except Exception as exc:
            mpv["error"] = f"{type(exc).__name__}: {exc}"
            passed = False
    else:
        passed = False
    details["libmpv"] = mpv
    details["passed"] = passed
    print(json.dumps(details, ensure_ascii=False, indent=2), flush=True)
    return 0 if passed else 1
