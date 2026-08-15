from __future__ import annotations

import os
import sys
from pathlib import Path


_DLL_DIRECTORY_HANDLE = None


def _suite_root() -> Path:
    executable = Path(sys.executable).resolve()
    if sys.platform == "darwin" and ".app" in executable.as_posix():
        current = executable
        while current.name and current.suffix != ".app":
            current = current.parent
        if current.suffix == ".app":
            return current.parent
    return executable.parent


def _configure_windows_runtime() -> None:
    global _DLL_DIRECTORY_HANDLE
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return
    runtime_bin = _suite_root() / "runtime" / "bin"
    if not runtime_bin.is_dir():
        return
    _DLL_DIRECTORY_HANDLE = os.add_dll_directory(str(runtime_bin))
    os.environ["PATH"] = str(runtime_bin) + os.pathsep + os.environ.get("PATH", "")


_configure_windows_runtime()
