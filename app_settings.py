from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSettings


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
