from __future__ import annotations

import os
import json
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from app.paths import INFERENCE_WORKER_NAME, LEGACY_WORKER_NAME, bundled_binary_root

from PySide6.QtCore import QSettings


_MEDIA_RUNTIME_DLL_HANDLES: list[object] = []


def migrate_inference_settings(settings: QSettings) -> None:
    """Use the inference section while preserving values from older INIs."""
    legacy_prefix = 'detection/'
    legacy_keys = [key for key in settings.allKeys() if key.startswith(legacy_prefix)]
    if not legacy_keys:
        return
    for key in legacy_keys:
        new_key = 'inference/' + key[len(legacy_prefix):]
        if not settings.contains(new_key):
            settings.setValue(new_key, settings.value(key))
    settings.remove('detection')
    worker_path = str(settings.value('inference/worker_path', '') or '').replace('\\', '/')
    legacy_worker = f'{LEGACY_WORKER_NAME}/{LEGACY_WORKER_NAME}'
    if worker_path.casefold() in (legacy_worker.casefold(), legacy_worker.casefold()+'.exe'):
        suffix = Path(worker_path).suffix
        settings.setValue('inference/worker_path', f'{INFERENCE_WORKER_NAME}/{INFERENCE_WORKER_NAME}{suffix}')


def migrate_annotation_file_settings(settings: QSettings) -> None:
    from core.boutlist_fields import ANNOTATION_FILE_COLUMNS

    for alias in ANNOTATION_FILE_COLUMNS[1:]:
        old = 'boutlist_sync/' + alias
        new = 'boutlist_sync/annotation_file'
        settings.beginGroup(old)
        keys = settings.allKeys()
        settings.endGroup()
        for key in keys:
            destination = new + '/' + key
            if not settings.contains(destination):
                value = settings.value(old + '/' + key)
                if key == 'column' and value in ANNOTATION_FILE_COLUMNS:
                    value = 'annotation_file'
                settings.setValue(destination, value)
        if keys:
            settings.remove(old)
        old = 'boutlist_fields/' + alias
        new = 'boutlist_fields/annotation_file'
        if settings.contains(old):
            if not settings.contains(new):
                value = settings.value(old)
                settings.setValue(new, 'annotation_file' if value in ANNOTATION_FILE_COLUMNS else value)
            settings.remove(old)


def read_postprocess_settings(settings: QSettings) -> dict[str, Any] | None:
    """Also accept the older JSON form of the postprocessing settings."""
    legacy = settings.value('inference/postprocess_config', '')
    if legacy:
        values = json.loads(str(legacy))
        if not isinstance(values, dict) or not values:
            raise ValueError('Expected a postprocessing settings object')
        return values
    prefix = 'inference/postprocess/'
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
    settings.remove('inference/postprocess')
    def write(prefix, value):
        if isinstance(value, dict) and value:
            for key, item in value.items():
                write(prefix+'/'+key, item)
        else:
            settings.setValue(prefix, json.dumps(value, ensure_ascii=False, separators=(',', ':')))
    write('inference/postprocess', config)
    settings.remove('inference/postprocess_config')


def remove_transient_settings(settings: QSettings) -> None:
    for key in ('inference/lab/interval_cache', 'inference/lab/start', 'inference/lab/end',
                'export/range_text', 'export/range_start_end', 'save_csv/target_only',
                'inference/raw_cache', 'camera/active_anchor'):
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


def _ini_sections(text):
    """Keep Qt's serialized values intact; only move complete setting records."""
    import re
    preamble, sections = [], []
    for line in text.splitlines(keepends=True):
        header = re.fullmatch(r'\s*\[([^\]]+)\]\s*',line.rstrip('\r\n'))
        if header:
            sections.append([header[1],line,[]])
        elif not sections:
            preamble.append(line)
        else:
            records=sections[-1][2]
            key=line.partition('=')[0].strip()
            if '=' in line and key and not key.startswith((';','#')):
                records.append([key,[line]])
            elif records:
                records[-1][1].append(line)
            else:
                sections[-1][1]+=line
    return ''.join(preamble),sections


@lru_cache(maxsize=8)
def _ini_order_schema(path, modified, size):
    return _ini_sections(Path(path).read_text(encoding='utf-8-sig'))[1]


@lru_cache(maxsize=1)
def _ai_key_order():
    # Profiles are created on demand and never copied into platform templates.
    from ui.reviewer_providers import EMBEDDINGS, PROVIDERS

    keys = ['provider']
    for slug, _, _ in PROVIDERS.values():
        fields = ['executable', 'base', 'key', 'model', 'effort', 'language',
                  'actions', 'always', 'images', 'save_chat']
        if slug == 'codex':
            fields.extend(['reuse', 'https_only'])
        keys.extend(f'{slug}_{field}' for field in [*fields, 'models'])
    keys.append('vector_provider')
    for name in EMBEDDINGS:
        slug = name.lower().replace(' ', '_')
        keys.extend(f'vector_{slug}_{field}' for field in ('base', 'key', 'model'))
    return {key: i for i, key in enumerate(keys)}


def order_settings_ini(path, template=None):
    """Follow the platform template and the provider menu for dynamic AI profiles."""
    from PySide6.QtCore import QSaveFile,QIODevice
    import re
    if template is None:
        from app.config import platform_settings_template_path
        template=platform_settings_template_path()
    path,template=Path(path),Path(template)
    if not path.is_file() or not template.is_file():
        return
    data=path.read_bytes()
    text=data.decode('utf-8-sig')
    stat=template.stat()
    schema=_ini_order_schema(str(template),stat.st_mtime_ns,stat.st_size)
    section_names = [name for name, _, _ in schema]
    if 'event_types' in section_names:
        if 'marker_types' in section_names:
            section_names.remove('marker_types')
        section_names.insert(section_names.index('event_types'), 'marker_types')
    if 'ai' not in section_names:
        section_names.append('ai')
    section_order = {name: index for index, name in enumerate(section_names)}
    trees,depths={},{}
    for name,_,records in schema:
        tree,levels=trees.setdefault(name,{}),depths.setdefault(name,{})
        for key,_ in records:
            parts=key.split('\\')
            for depth,part in enumerate(parts):
                children=tree.setdefault(tuple(parts[:depth]),{})
                children.setdefault(part,len(children))
                children=levels.setdefault(depth,{})
                children.setdefault(part,len(children))
    def natural(value):
        return tuple((0,int(part)) if part.isdigit() else (1,part.casefold()) for part in re.split(r'(\d+)',value))
    def record_order(section,key):
        if section == 'ai':
            order = _ai_key_order()
            # Each endpoint has its own credential and model catalogue.
            field = re.sub(r'_(key|models)_[0-9a-f]{64}$', r'_\1', key)
            return order.get(field, len(order)), natural(key), key
        parts=key.split('\\')
        tree,levels=trees.get(section,{}),depths.get(section,{})
        result=[]
        for depth,part in enumerate(parts):
            children=tree.get(tuple(parts[:depth]),levels.get(depth,{}))
            result.append((children.get(part,len(children)),natural(part)))
        return result
    preamble,sections=_ini_sections(text)
    sections.sort(key=lambda section:(section_order.get(section[0],len(section_order)),natural(section[0])))
    newline='\r\n' if '\r\n' in text else '\n'
    result=[preamble.rstrip('\r\n')] if preamble.strip() else []
    for name,header,records in sections:
        records.sort(key=lambda record:record_order(name,record[0]))
        result.append(header.rstrip('\r\n')+newline+
            newline.join(''.join(lines).rstrip('\r\n') for _,lines in records))
    ordered=(newline*2).join(result).rstrip('\r\n')+newline
    encoded=(b'\xef\xbb\xbf' if data.startswith(b'\xef\xbb\xbf') else b'')+ordered.encode('utf-8')
    if encoded!=data:
        output=QSaveFile(str(path))
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        if output.write(encoded)!=len(encoded) or not output.commit():
            raise OSError(output.errorString())


class OrderedSettings(QSettings):
    def setValue(self, key, value):
        from app.config import format_settings_path, is_path_setting
        if key == 'paths/relative_paths':
            self.path_mode = int(value)
            super().setValue(key, value)
            for path_key in self.allKeys():
                if is_path_setting(path_key):
                    super().setValue(path_key, format_settings_path(self.value(path_key), relative=self.path_mode != 0))
            return
        if is_path_setting(key):
            mode = self.path_mode if hasattr(self, 'path_mode') else read_int(self, 'paths/relative_paths', 2, minimum=0, maximum=2)
            value = format_settings_path(value, relative=mode != 0)
        super().setValue(key, value)

    def sync(self):
        super().sync()
        if self.status()==QSettings.Status.NoError:
            order_settings_ini(self.fileName())

    def event(self,event):
        from PySide6.QtCore import QEvent
        result=super().event(event)
        if event.type()==QEvent.Type.UpdateRequest and self.status()==QSettings.Status.NoError:
            order_settings_ini(self.fileName())
        return result


def refresh_ui_theme_widgets(app):
    from PySide6.QtWidgets import QAbstractButton, QTableView
    from app.i18n import live_widgets
    from ui.tables import apply_table_theme
    palette = app.palette()
    for widget in live_widgets(app):
        if isinstance(widget, QTableView):
            apply_table_theme(widget)
        elif widget.styleSheet() or isinstance(widget, QAbstractButton):
            # Qt's stylesheet style retains the palette from when it was polished.
            widget.setPalette(palette)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()


def apply_ui_theme(app,theme):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor,QPalette
    from PySide6.QtCore import QTimer
    if not hasattr(app, '_reviewer_theme_timer'):
        app._reviewer_theme_timer = QTimer(app)
        app._reviewer_theme_timer.setSingleShot(True)
        app._reviewer_theme_timer.timeout.connect(lambda: refresh_ui_theme_widgets(app))
        app.paletteChanged.connect(lambda _palette: app._reviewer_theme_timer.start(0))
    app._reviewer_theme_timer.start(0)
    if getattr(app,'_reviewer_theme_fallback',False):
        app.setPalette(app._reviewer_system_palette)
        app._reviewer_theme_fallback=False
    app._reviewer_system_palette=QPalette(app.palette())
    scheme={'light':Qt.ColorScheme.Light,'dark':Qt.ColorScheme.Dark}.get(theme,Qt.ColorScheme.Unknown)
    app.styleHints().setColorScheme(scheme)
    if scheme==Qt.ColorScheme.Unknown or app.styleHints().colorScheme()==scheme:
        return
    # Some platform plugins cannot override the native scheme. Use a palette
    # only there; normal desktop plugins retain their native styling.
    dark=theme=='dark'
    palette=QPalette(app.palette())
    for role,night,day in (
        (QPalette.Window,'#202020','#f3f3f3'),(QPalette.WindowText,'#eeeeee','#202020'),
        (QPalette.Base,'#181818','#ffffff'),(QPalette.AlternateBase,'#292929','#eeeeee'),
        (QPalette.Text,'#eeeeee','#202020'),(QPalette.Button,'#303030','#efefef'),
        (QPalette.ButtonText,'#eeeeee','#202020'),(QPalette.ToolTipBase,'#303030','#ffffff'),
        (QPalette.ToolTipText,'#eeeeee','#202020'),(QPalette.Highlight,'#3daee9','#0078d7'),
        (QPalette.HighlightedText,'#ffffff','#ffffff'),(QPalette.PlaceholderText,'#999999','#808080'),
        (QPalette.Light,'#525252','#ffffff'),(QPalette.Midlight,'#404040','#dadada'),
        (QPalette.Mid,'#3a3a3a','#b8b8b8'),(QPalette.Dark,'#121212','#808080'),
        (QPalette.Shadow,'#000000','#606060')):
        palette.setColor(role,QColor(night if dark else day))
    for role in (QPalette.Text,QPalette.ButtonText,QPalette.WindowText):
        palette.setColor(QPalette.Disabled,role,QColor('#777777' if dark else '#999999'))
    app.setPalette(palette)
    app._reviewer_theme_fallback=True
