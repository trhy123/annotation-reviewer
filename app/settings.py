from __future__ import annotations

import os
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from app.paths import bundled_binary_root

from PySide6.QtCore import QSettings


_MEDIA_RUNTIME_DLL_HANDLES: list[object] = []


def read_postprocess_settings(settings: QSettings) -> dict[str, Any] | None:
    """Also accept a last legacy write from an older, still-running GUI."""
    legacy = settings.value('detection/postprocess_config', '')
    if legacy:
        return json.loads(str(legacy))
    prefix = 'detection/postprocess/'
    keys = [key for key in settings.allKeys() if key.startswith(prefix)]
    if not keys:
        return None
    result = {}
    for key in keys:
        parts = key[len(prefix):].split('/')
        target = result
        for part in parts[:-1]:
            target = target.setdefault(part, {})
            if not isinstance(target, dict):
                raise ValueError('Conflicting postprocess setting: '+key)
        target[parts[-1]] = json.loads(str(settings.value(key)))
    return result


def write_postprocess_settings(settings: QSettings, config: dict[str, Any]) -> None:
    settings.remove('detection/postprocess')
    def write(prefix, value):
        if isinstance(value, dict) and value:
            for key, item in value.items():
                write(prefix+'/'+key, item)
        else:
            settings.setValue(prefix, json.dumps(value, ensure_ascii=False, separators=(',', ':')))
    write('detection/postprocess', config)
    settings.remove('detection/postprocess_config')


def remove_transient_settings(settings: QSettings) -> None:
    for key in ('detection/lab/interval_cache', 'detection/lab/start', 'detection/lab/end',
                'export/range_text', 'export/range_start_end', 'save_csv/target_only',
                'detection/raw_cache', 'camera/active_anchor'):
        settings.remove(key)


def configure_media_runtime_dll_search() -> None:
    """Add the bundled Windows media runtime to the process DLL search path."""
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return

    candidates = (
        bundled_binary_root() / "runtime" / "bin",
        Path(sys.executable).resolve().parent / "runtime" / "bin",
        Path(__file__).resolve().parent.parent / "runtime" / "bin",
    )
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            candidate = candidate.resolve()
        except OSError:
            continue
        if candidate in seen or not candidate.is_dir():
            continue
        seen.add(candidate)
        handle = os.add_dll_directory(str(candidate))
        _MEDIA_RUNTIME_DLL_HANDLES.append(handle)
        current_path = os.environ.get("PATH", "")
        entries = current_path.split(os.pathsep) if current_path else []
        if str(candidate) not in entries:
            os.environ["PATH"] = str(candidate) + (os.pathsep + current_path if current_path else "")


configure_media_runtime_dll_search()


def cpu_count() -> int:
    return max(1, int(os.cpu_count() or 1))


def default_preview_workers() -> int:
    return 1


def default_export_workers() -> int:
    return 1


def read_int(settings: QSettings, key: str, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    raw = settings.value(key, str(default))
    try:
        value = int(float(str(raw).strip()))
    except Exception:
        value = int(default)
    if maximum is None:
        maximum = 2**31 - 1
    return max(int(minimum), min(int(maximum), int(value)))


def write_int(settings: QSettings, key: str, value: Any, *, minimum: int = 1, maximum: int | None = None) -> int:
    if maximum is None:
        maximum = 2**31 - 1
    try:
        number = int(float(str(value).strip()))
    except Exception:
        number = int(minimum)
    number = max(int(minimum), min(int(maximum), number))
    settings.setValue(key, str(number))
    return number


@dataclass(frozen=True)
class OverlayWorkerSettings:
    preview_workers: int
    export_workers: int


def load_overlay_worker_settings(settings: QSettings) -> OverlayWorkerSettings:
    max_workers = cpu_count()
    preview = read_int(
        settings,
        "display/overlay_preview_workers",
        default_preview_workers(),
        minimum=1,
        maximum=max_workers,
    )
    export = read_int(
        settings,
        "display/overlay_export_workers",
        read_int(settings, "export/render_workers", default_export_workers(), minimum=1, maximum=max_workers),
        minimum=1,
        maximum=max_workers,
    )
    return OverlayWorkerSettings(preview, export)


def save_overlay_worker_settings(settings: QSettings, preview_workers: Any, export_workers: Any) -> OverlayWorkerSettings:
    max_workers = cpu_count()
    preview = write_int(settings, "display/overlay_preview_workers", preview_workers, minimum=1, maximum=max_workers)
    export = write_int(settings, "display/overlay_export_workers", export_workers, minimum=1, maximum=max_workers)
    settings.setValue("export/render_workers", str(export))
    settings.sync()
    return load_overlay_worker_settings(settings)


def settings_path_text(settings: QSettings) -> str:
    path = str(settings.fileName() or "").strip()
    return str(Path(path)) if path else "(unknown settings path)"
