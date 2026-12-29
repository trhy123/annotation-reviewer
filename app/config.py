from __future__ import annotations
from PySide6.QtCore import QSettings
from pathlib import Path
from core.reviewer_core import safe_float
from core.session_recovery import DEFAULT_LAYER_CACHE_DIR
from core.session_recovery import DEFAULT_RECOVERY_DIR
from typing import Any
import csv
import json
import math
import numpy as np
import os
import pandas as pd
import re
import shutil
import sys
from app.constants import SCALE_CALIBRATION_COLUMN, PERFORMANCE_DEFAULTS
from app.paths import INFERENCE_WORKER_NAME, application_data_root, bundled_binary_root, bundled_candidate, bundled_resources_root, macos_bundle, macos_legacy_suite_root, settings_template_path


def boutlist_text_value(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass
    if isinstance(value, (np.integer, int)):
        return str(int(value))
    if isinstance(value, (np.floating, float)):
        number = float(value)
        if not math.isfinite(number):
            return ""
        if math.isclose(number, round(number), abs_tol=1e-9):
            return str(int(round(number)))
        return f"{number:.12g}"
    text = str(value).strip()
    numeric = safe_float(text, math.nan)
    if math.isfinite(numeric) and re.fullmatch(r"[-+]?\d+(?:\.0+)?", text):
        return str(int(round(numeric)))
    return text


INTEGER_BOUTLIST_FIELDS = {
    "analysis_start_frame",
    "analysis_end_frame",
    "capture_frame",
    "nest_x_px",
    "nest_y_px",
    "hive_reference_frame",
    "trk_align_first_frame",
    "trk_align_last_frame",
    "trk_reverse",
    "frame_offset",
    "x_offset",
    "y_offset",
    "victim_id_at_capture",
    "captor_id_at_capture",
    "resolution_width",
    "resolution_height",
    "video_width",
    "video_height",
    "camera_motion",
}

BOOLEAN_BOUTLIST_FIELDS = {'camera_motion', 'trk_reverse'}


BOUTLIST_PATH_FIELDS = {
    "annotation_file",
    "origin_video_file",
    "manual_track_file",
    "trk_file",
}


def expand_portable_path(value: Any) -> str:
    """Expand cross-platform environment variables and ``~`` in a path."""
    text = str(value or "").strip()
    if not text:
        return ""

    def replace_windows_variable(match: re.Match[str]) -> str:
        name = match.group(1)
        return os.environ.get(name, match.group(0))

    text = re.sub(r"%([^%]+)%", replace_windows_variable, text)
    text = os.path.expandvars(text)
    return os.path.expanduser(text)


def resolve_boutlist_path(value: Any, boutlist_path: Path | None = None) -> Path | None:
    """Resolve file cells from the application root, then the Boutlist folder."""
    text = expand_portable_path(value)
    if not text:
        return None
    path = Path(text)
    candidates = [path] if path.is_absolute() else [PROJECT_DIR / path]
    if not path.is_absolute() and boutlist_path is not None:
        candidates.append(Path(boutlist_path).resolve().parent / path)
    try:
        return next((candidate for candidate in candidates if candidate.exists()), candidates[0]).resolve()
    except (OSError, ValueError):
        return None


def _portable_path_is_symbolic(text: str) -> bool:
    stripped = str(text or "").strip()
    return bool(
        re.match(r"^%[^%]+%([\\/]|$)", stripped)
        or re.match(r"^\$[A-Za-z_][A-Za-z0-9_]*(?:[\\/]|$)", stripped)
        or re.match(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}(?:[\\/]|$)", stripped)
        or stripped == "~"
        or stripped.startswith(("~/", "~\\"))
    )


def _portable_relative_path(path_text: str, root_text: str) -> Path | None:
    """Return a relative path using lexical normalization before resolve().

    On Windows, environment variables can contain an 8.3 short user path while
    ``Path.resolve()`` or a file dialog returns the long equivalent.  Comparing
    normalized strings first avoids needlessly persisting a full absolute path.
    """
    try:
        path_abs = os.path.abspath(os.path.normpath(expand_portable_path(path_text)))
        root_abs = os.path.abspath(os.path.normpath(expand_portable_path(root_text)))
        path_cmp = os.path.normcase(path_abs)
        root_cmp = os.path.normcase(root_abs)
        if os.path.commonpath((path_cmp, root_cmp)) != root_cmp:
            return None
        relative_text = os.path.relpath(path_abs, root_abs)
        return Path() if relative_text == "." else Path(relative_text)
    except (OSError, ValueError):
        return None


def _portable_path_relative_to_root(path_text: str, root_text: str) -> Path | None:
    """Return a lexical relative path even when the target is outside *root*.

    Unlike :func:`_portable_relative_path`, this helper intentionally permits
    ``..`` segments.  It therefore provides a portable project-relative value
    for any target on the same filesystem volume.  On Windows, ``relpath``
    raises ``ValueError`` for different drive letters; callers can then fall
    back to an environment-variable expression or an absolute path.
    """
    try:
        path_abs = os.path.abspath(os.path.normpath(expand_portable_path(path_text)))
        root_abs = os.path.abspath(os.path.normpath(expand_portable_path(root_text)))
        relative_text = os.path.relpath(path_abs, root_abs)
        return Path() if relative_text == "." else Path(relative_text)
    except (OSError, ValueError):
        return None


def collapse_portable_path(value: Any) -> str:
    """Collapse an absolute path to a portable stored representation.

    Existing symbolic and relative values are preserved.  Absolute values are
    stored as a direct project-relative path when already inside the project,
    otherwise as an environment-variable path when possible, then as a
    ``..``-containing project-relative path when the target is on the same
    volume.  A full absolute path is the final fallback only.
    """
    raw_text = str(value or "").strip()
    if not raw_text:
        return ""
    # Do not expand and rewrite an existing portable expression or relative path.
    if _portable_path_is_symbolic(raw_text) or not Path(expand_portable_path(raw_text)).is_absolute():
        return raw_text

    text = expand_portable_path(raw_text)
    path = Path(text)
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path.absolute()

    project_relative = _portable_relative_path(str(resolved), str(PROJECT_DIR))
    if project_relative is not None:
        return str(project_relative)

    if os.name == "nt":
        variable_names = ("TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE")
    else:
        variable_names = ("TMPDIR", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "HOME")
    candidates: list[tuple[int, str, Path]] = []
    for name in variable_names:
        root_text = os.environ.get(name, "").strip()
        if not root_text:
            continue
        relative = _portable_relative_path(str(resolved), root_text)
        if relative is None:
            continue
        candidates.append((len(os.path.normpath(expand_portable_path(root_text))), name, relative))
    if candidates:
        _length, name, relative = max(candidates, key=lambda item: item[0])
        prefix = f"%{name}%" if os.name == "nt" else f"${name}"
        return prefix if not str(relative) else str(Path(prefix) / relative)

    # A target outside the application directory can still be represented
    # portably with ``..`` segments as long as both paths are on the same
    # filesystem volume.  This is preferred over persisting a machine-specific
    # absolute path such as E:\\...\\OriginVideos.
    general_relative = _portable_path_relative_to_root(str(resolved), str(PROJECT_DIR))
    if general_relative is not None:
        return str(general_relative)
    return str(resolved)


def canonical_boutlist_value(field: Any, value: Any, boutlist_path: Path | None = None) -> Any:
    """Return a typed value suitable for Boutlist equality comparisons."""
    key = str(field or "").strip()
    from core.boutlist_fields import JSON_FIELDS
    if key in JSON_FIELDS:
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(str(value))
        except (ValueError, TypeError):
            return str(value or '').strip() or None
    text = boutlist_text_value(value)
    if not text:
        return None
    if key in {'bout_id', 'trial_id', 'phase', 'review_notes', 'trk_video_reference'}:
        return text
    if key in BOOLEAN_BOUTLIST_FIELDS:
        if text.lower() in {'true', 'yes', 'on', '1'}:
            return True
        if text.lower() in {'false', 'no', 'off', '0'}:
            return False
    if key in INTEGER_BOUTLIST_FIELDS:
        numeric = safe_float(text, math.nan)
        if math.isfinite(numeric):
            result = int(round(numeric))
            return int(bool(result)) if key == "trk_reverse" else result
        return text
    if key in BOUTLIST_PATH_FIELDS:
        resolved = resolve_boutlist_path(text, boutlist_path)
        normalized = str(resolved) if resolved is not None else expand_portable_path(text)
        return os.path.normcase(os.path.normpath(normalized))
    numeric = safe_float(text, math.nan)
    if math.isfinite(numeric):
        return float(f"{numeric:.12g}")
    return text


def boutlist_values_equal(field: Any, left: Any, right: Any, boutlist_path: Path | None = None, *, boolean_fields=()) -> bool:
    """Compare stored values, allowing float serialization noise, not frame/ID changes."""
    if field in boolean_fields:
        from core.type_catalog import review_bool
        return review_bool(left) == review_bool(right)
    a = canonical_boutlist_value(field, left, boutlist_path)
    b = canonical_boutlist_value(field, right, boutlist_path)
    if field in {'bout_id', 'trial_id', 'phase', 'review_notes', 'trk_video_reference'}:
        return ('' if left is None else str(left).strip()) == ('' if right is None else str(right).strip())
    if field in INTEGER_BOUTLIST_FIELDS or field in BOOLEAN_BOUTLIST_FIELDS:
        return a == b
    from core.boutlist_fields import JSON_FIELDS
    absolute_tolerance = 1e-12 if field in JSON_FIELDS else 5e-7

    def equal(a, b):
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(equal(a[key], b[key]) for key in a)
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            if isinstance(a, bool) or isinstance(b, bool):
                return a == b
            if (isinstance(a, int) or a.is_integer()) and (isinstance(b, int) or b.is_integer()):
                return a == b
            return math.isclose(a, b, rel_tol=1e-7, abs_tol=absolute_tolerance)
        return a == b

    return equal(a, b)


def boutlist_display_value(field: Any, value: Any) -> str:
    canonical = canonical_boutlist_value(field, value)
    if canonical is None:
        return ""
    if isinstance(canonical, bool):
        return str(int(canonical))
    if isinstance(canonical, int):
        return str(canonical)
    if isinstance(canonical, float):
        return f"{canonical:.12g}"
    return str(value).strip()


def boutlist_field_text(field: Any, value: Any) -> str:
    from core.boutlist_fields import JSON_FIELDS
    if field in JSON_FIELDS and isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return boutlist_display_value(field, value)


def boutlist_path_value(field: Any, value: Any, boutlist_path: Path, *, relative: bool = True) -> Any:
    """Store known file fields portably without changing unrelated cells."""
    key = str(field or "").strip()
    text = str(value or "").strip()
    if key not in BOUTLIST_PATH_FIELDS or not text:
        return value
    expanded = Path(os.path.expandvars(text)).expanduser()
    if not relative:
        return str(resolve_boutlist_path(text, boutlist_path))
    if not expanded.is_absolute():
        return text
    try:
        resolved = expanded.resolve()
        relative = resolved.relative_to(Path(boutlist_path).resolve().parent)
        return str(relative)
    except (OSError, ValueError):
        return collapse_portable_path(expanded)


def update_boutlist_cells_preserve_text(path: Path, row_idx: int, updates: dict[str, Any], *, field_mapping=None) -> None:
    path = Path(path)
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    if row_idx < 0 or row_idx >= len(rows):
        raise IndexError(f"boutlist row index out of range: {row_idx}")
    from core.boutlist_fields import ANNOTATION_FILE_COLUMNS, annotation_file_columns, annotation_file_value, mapped_updates
    if field_mapping is not None:
        updates = mapped_updates({key: boutlist_field_text(key, value) for key, value in updates.items()}, field_mapping)
    elif any(key in updates for key in ANNOTATION_FILE_COLUMNS):
        path_value = annotation_file_value(updates)
        updates = {key: value for key, value in updates.items() if key not in ANNOTATION_FILE_COLUMNS}
        updates['annotation_file'] = path_value
    columns = annotation_file_columns(fieldnames, field_mapping)
    if columns and 'annotation_file' in updates:
        if len(columns) > 1:
            for row in rows:
                annotation_file_value(row, columns)
        updates.update(dict.fromkeys(columns, updates.pop('annotation_file')))
    for key in updates:
        if key not in fieldnames:
            if key == SCALE_CALIBRATION_COLUMN and "scale_px_per_cm" in fieldnames:
                insert_at = fieldnames.index("scale_px_per_cm") + 1
                fieldnames.insert(insert_at, key)
            else:
                fieldnames.append(key)
            for row in rows:
                row[key] = ""
    for key, value in updates.items():
        rows[row_idx][key] = str(value) if field_mapping is not None else boutlist_field_text(key, value)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def application_directory() -> Path:
    """Writable root in a frozen macOS .app; existing portable root otherwise."""
    return application_data_root()


PROJECT_DIR = application_directory()


GUI_ROOT_DIR = PROJECT_DIR


SCRIPT_DIR = PROJECT_DIR


SETTINGS_INI_PATH = PROJECT_DIR / "settings.ini"


DEFAULT_COMMAND_PANEL_HEIGHT = 250


DEFAULT_BOUTLIST_CONFIG = "boutlist.csv"


DEFAULT_INFERENCE_OUTPUT_CONFIG = "inference_results"


DEFAULT_MODEL_CONFIG = "models/model.pt"


INFERENCE_RESULTS_DIR = (PROJECT_DIR / DEFAULT_INFERENCE_OUTPUT_CONFIG).resolve()


DEFAULT_BOUTLIST_PATH = (PROJECT_DIR / DEFAULT_BOUTLIST_CONFIG).resolve()


DEFAULT_MODEL_PATH = (PROJECT_DIR / DEFAULT_MODEL_CONFIG).resolve()


SELECTED_BOX_FILL_ALPHA = 55


MANUAL_ID_RESERVED_COLORS = (
    (35, 210, 80),   # confirmed bee box green
    (255, 220, 0),   # confirmed hornet yellow
    (255, 165, 0),   # orange variants used by hornet themes
)


def resolve_config_path(value: Any, fallback: Path) -> Path:
    text = expand_portable_path(value)
    if not text:
        return Path(fallback)
    path = Path(text).expanduser()
    if path.is_absolute():
        return path
    return bundled_candidate(path).resolve()


PATH_SETTING_KEYS = frozenset({
    'decoder/ffmpeg_path', 'decoder/ffprobe_path', 'playback/libmpv_path',
    'inference/model_path', 'inference/output_dir', 'inference/worker_path', 'inference/worker_python',
    'export/ffmpeg_path',
})


def is_path_setting(key: str) -> bool:
    return key in PATH_SETTING_KEYS or (key.startswith('paths/') and key.endswith(('_dir', '_file', '_path', '_boutlist')))


def format_settings_path(value: Any, *, relative: bool = True) -> str:
    text = str(value or '').strip()
    # Command names retain PATH lookup semantics.
    if not text or text.lower() in {'ffmpeg', 'ffmpeg.exe', 'ffprobe', 'ffprobe.exe', 'python', 'python.exe'}:
        return text
    if relative:
        return collapse_portable_path(text)
    return str(resolve_config_path(text, PROJECT_DIR))


def config_path_value(path_text: Any) -> str:
    return collapse_portable_path(path_text)


def platform_settings_template_path() -> Path:
    return settings_template_path()


_session_settings = None


def prepare_session_settings():
    """Validate before Qt, the renderer or migration can write to a broken INI."""
    import configparser
    import tempfile
    from app.config_issues import report
    from app.settings import read_postprocess_settings
    from core.class_catalog import load_class_catalog
    from inference.inference_config import load_config
    global SETTINGS_INI_PATH, _session_settings
    path = SETTINGS_INI_PATH
    template = platform_settings_template_path()
    try:
        _initialize_macos_user_files()
        if not path.exists() and macos_bundle() is not None:
            shutil.copyfile(template, path)
        if not path.read_text(encoding='utf-8-sig').strip():
            raise ValueError('Empty settings file')
        load_class_catalog(path, fallback=template)
        settings = QSettings(str(path), QSettings.Format.IniFormat)
        settings.allKeys()
        if settings.status() != QSettings.Status.NoError or not settings.isWritable():
            raise OSError(f'Cannot use settings file ({settings.status().name})')
        for key in ('inference/yolo_conf', 'inference/yolo_iou', 'inference/yolo_imgsz',
                    'inference/yolo_max_det', 'inference/lab/before_seconds', 'inference/lab/after_seconds',
                    'tracking/match_workers', 'display/pick_before_frames', 'display/pick_after_frames'):
            if not settings.contains(key):
                continue
            parser = float if key.endswith(('_conf', '_iou', '_seconds')) else int
            try:
                value = parser(settings.value(key))
                if not math.isfinite(value) or abs(value) > 2147483647:
                    raise ValueError('out of range')
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f'{key}: {exc}') from exc
        saved = read_postprocess_settings(settings)
        if saved is not None:
            load_config(saved['preset'], saved)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError, configparser.Error) as exc:
        report(path, exc)
        _session_settings = tempfile.TemporaryDirectory(prefix='reviewer-defaults-')
        SETTINGS_INI_PATH = Path(_session_settings.name) / 'settings.ini'
        shutil.copyfile(template, SETTINGS_INI_PATH)


def ensure_startup_settings(parent=None) -> bool:
    """Locate a missing/unreadable INI before constructing the GUI class catalog."""
    import configparser
    import tempfile
    from PySide6.QtWidgets import QFileDialog
    from ui.widgets import QMessageBox
    from core.class_catalog import load_class_catalog
    from app.i18n import tr

    def read_problem(path):
        try:
            with path.open('rb') as stream:stream.read()
            settings=QSettings(str(path),QSettings.Format.IniFormat)
            settings.allKeys()
            if settings.status()!=QSettings.Status.NoError:return tr('The INI file cannot be parsed.')
        except OSError as exc:return str(exc)
        return ''

    problem=read_problem(SETTINGS_INI_PATH)
    if not problem:
        try:load_class_catalog(SETTINGS_INI_PATH,fallback=platform_settings_template_path())
        except (OSError,ValueError,configparser.Error) as exc:problem=str(exc)
    while problem:
        box=QMessageBox(parent);box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr('Settings file unavailable'))
        box.setText(tr('Locate your settings.ini before opening Reviewer.'))
        box.setInformativeText(tr('Expected location:\n{path}\n\n{problem}\n\nThe selected INI will be copied here. Use defaults creates a new configuration.',path=SETTINGS_INI_PATH,problem=problem))
        locate=box.addButton(tr('Locate settings.ini…'),QMessageBox.ButtonRole.ActionRole)
        defaults=box.addButton(tr('Use defaults'),QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel);box.setDefaultButton(locate)
        defaults.setEnabled(platform_settings_template_path().is_file())
        box.exec();choice=box.clickedButton()
        if choice not in (locate,defaults):return False
        temporary=None
        try:
            if choice is locate:
                selected,_=QFileDialog.getOpenFileName(parent,tr('Locate settings.ini'),str(PROJECT_DIR),
                    tr('INI files (*.ini);;All files (*.*)'))
                if not selected:continue
                source=Path(selected).expanduser().resolve()
            else:source=platform_settings_template_path()
            error=read_problem(source)
            if error:raise ValueError(error)
            load_class_catalog(source,fallback=platform_settings_template_path())
            SETTINGS_INI_PATH.parent.mkdir(parents=True,exist_ok=True)
            if source!=SETTINGS_INI_PATH.resolve():
                if SETTINGS_INI_PATH.is_file():
                    with tempfile.NamedTemporaryFile(dir=SETTINGS_INI_PATH.parent,prefix='settings-backup-',suffix='.ini',delete=False) as stream:
                        stream.write(SETTINGS_INI_PATH.read_bytes())
                with tempfile.NamedTemporaryFile(dir=SETTINGS_INI_PATH.parent,prefix='.settings-',suffix='.ini',delete=False) as stream:
                    temporary=Path(stream.name)
                shutil.copyfile(source,temporary)
                os.replace(temporary,SETTINGS_INI_PATH)
        except (OSError,ValueError,configparser.Error) as exc:
            QMessageBox.warning(parent,tr('Cannot use settings file'),tr(str(exc)));continue
        finally:
            if temporary is not None:temporary.unlink(missing_ok=True)
        problem=read_problem(SETTINGS_INI_PATH)
    return True


def _initialize_macos_user_files() -> None:
    """Provision writable defaults; never rewrite a signed .app bundle."""
    if macos_bundle() is None:
        return
    PROJECT_DIR.mkdir(parents=True, exist_ok=True)
    presets = PROJECT_DIR / "presets_inference"
    bundled_presets = bundled_resources_root() / "presets_inference"
    if not presets.exists() and not (PROJECT_DIR / "presets_detection").is_dir() and bundled_presets.is_dir():
        from app.config_issues import json_files, report
        presets.mkdir(exist_ok=True)
        for path in json_files(bundled_presets):
            if path.name.casefold() != 'postprocess_schema.json':
                try:
                    shutil.copyfile(path, presets / path.name)
                except OSError as exc:
                    report(path, exc)
    if SETTINGS_INI_PATH.exists():
        return
    legacy_root = macos_legacy_suite_root()
    old_ini = legacy_root / "settings.ini" if legacy_root else None
    if old_ini is not None and old_ini.is_file():
        shutil.copy2(old_ini, SETTINGS_INI_PATH)
        from app.settings import migrate_inference_settings
        migrated = QSettings(str(SETTINGS_INI_PATH), QSettings.Format.IniFormat)
        migrate_inference_settings(migrated)
        # Keep old user-selected paths pointing to their ORIGINAL portable root.
        # Bundled helper paths remain symbolic so the .app can be relocated.
        for key in (
            "inference/model_path", "inference/output_dir",
            "paths/default_boutlist", "paths/last_video_dir",
            "paths/last_csv_dir", "paths/last_model_dir",
            "paths/last_save_dir", "paths/last_export_dir",
        ):
            raw = str(migrated.value(key, "") or "").strip()
            if not raw or Path(raw).is_absolute() or raw.startswith(("%", "~", "$")):
                continue
            old_target = legacy_root / raw
            if old_target.exists():
                migrated.setValue(key, str(old_target.resolve()))
        # The old suite kept helpers beside the .app. Preserve genuine
        # user overrides but remap suite-owned tools into the signed bundle.
        for key, relative in (
            ("decoder/ffmpeg_path", "runtime/bin/ffmpeg"),
            ("decoder/ffprobe_path", "runtime/bin/ffprobe"),
            ("export/ffmpeg_path", "runtime/bin/ffmpeg"),
            ("playback/libmpv_path", "runtime/lib/libmpv.2.dylib"),
            ("inference/worker_path", f"{INFERENCE_WORKER_NAME}/{INFERENCE_WORKER_NAME}"),
        ):
            old_value = str(migrated.value(key, "") or "").strip()
            if not old_value:
                migrated.setValue(key, relative)
                continue
            path = Path(old_value)
            if not path.is_absolute() or (legacy_root in path.parents):
                migrated.setValue(key, relative)
        migrated.sync()


def ensure_settings_ini() -> None:
    # Source checkouts keep only platform templates. The compiled release already
    # contains its selected template under the active name ``settings.ini``.
    from app.settings import migrate_annotation_file_settings, migrate_inference_settings, order_settings_ini
    if _session_settings is None:
        _initialize_macos_user_files()
    if not SETTINGS_INI_PATH.exists():
        template = platform_settings_template_path()
        if template.is_file():
            SETTINGS_INI_PATH.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(template, SETTINGS_INI_PATH)
    settings = QSettings(str(SETTINGS_INI_PATH), QSettings.Format.IniFormat)
    migrate_inference_settings(settings)
    migrate_annotation_file_settings(settings)
    if 'classes' not in settings.childGroups():
        template = QSettings(str(platform_settings_template_path()), QSettings.Format.IniFormat)
        for group in ('classes', 'id_groups'):
            template.beginGroup(group)
            for key in template.childKeys():
                settings.setValue(group+'/'+key, template.value(key))
            template.endGroup()
    defaults = {
        "paths/default_boutlist": DEFAULT_BOUTLIST_CONFIG,
        "ui/theme": "system",
        "paths/auto_open_video": "0",
        "paths/relative_paths": "2",
        "review/verify_before_save": "1",
        "paths/last_video_dir": ".",
        "paths/last_csv_dir": DEFAULT_INFERENCE_OUTPUT_CONFIG,
        "paths/last_trk_dir": DEFAULT_INFERENCE_OUTPUT_CONFIG,
        "paths/last_boutlist_dir": ".",
        "paths/last_model_dir": "models",
        "paths/last_save_dir": ".",
        "paths/last_export_dir": ".",
        "inference/output_dir": DEFAULT_INFERENCE_OUTPUT_CONFIG,
        "inference/model_path": DEFAULT_MODEL_CONFIG,
        "inference/worker_path": f"{INFERENCE_WORKER_NAME}/{INFERENCE_WORKER_NAME}" + (".exe" if sys.platform == "win32" else ""),
        "inference/python_executable": "",
        "inference/device": "auto",
        "inference/half": "0",
        "inference/progress_interval": "0.25",
        "inference/partial_interval": "2.0",
        "inference/parallel_jobs": "1",
        "inference/auto_parallel_jobs": "0",
        "inference/output_same_video_folder": "0",
        "inference/batch_wait_s": "0.10",
        "inference/pipeline": "track_batch",
        "inference/show_frame": "1",
        "inference/decode_backend": "ffmpeg",
        "inference/ffmpeg_hwaccel": "none",
        "inference/ffmpeg_video_codec": "auto",
        "inference/motion_max_dim": "480",
        "inference/reid": "0",
        "playback/default_speed": "1",
        "playback/loop": "1",
        "playback/display_timer_ms": "4",
        "playback/scrub_preview_ms": "33",
        "playback/use_ffmpeg_backend": "1",
        "playback/sync_read_fallback": "0",
        "playback/realtime_catchup": "1",
        "playback/frame_policy": "speed",
        "playback/random_seek_catchup_frames": "6",
        "playback/max_frame_step": "1",
        "playback/render_mode": "mpv_gl",
        "playback/libmpv_path": "libmpv-2.dll" if sys.platform == "win32" else "",
        "playback/mpv_gl_step_wait_s": "0.55",
        "playback/mpv_gl_step_retry_count": "1",
        "playback/mpv_gl_seek_tolerance_frames": "0",
        "playback/mpv_gl_step_retry_wait_s": "0.15",
        "playback/mpv_gl_start_warmup_ms": "750",
        "decoder/backend": "ffmpeg",
        "decoder/ffmpeg_path": "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg",
        "decoder/ffprobe_path": "ffprobe.exe" if sys.platform == "win32" else "ffprobe",
        "decoder/hwaccel": "none",
        "decoder/device": "auto",
        "decoder/native_hwaccel": "auto",
        "decoder/native_device": "auto",
        "decoder/render_gpu": "auto",
        "decoder/opengl_mode": "auto",
        "decoder/preview_audio": 0,
        "decoder/volume_percent": 100,
        "color/source": "auto",
        "color/range": "auto",
        "color/hdr": "auto",
        "color/peak": "0",
        "decoder/video_codec": "auto",
        "decoder/ffmpeg_seek": "fast",
        "display/show_ids": "1",
        "display/show_labels": "1",
        "display/show_track_ends": "1",
        "display/id_text_position": "below_left 5 -3",
        "display/label_text_position": "inside_bottom_left 5 -3",
        "display/confidence_text_position": "above_left 0 0",
        "display/ids_while_playing": "1",
        "display/show_confidence": "0",
        "display/confidence_while_playing": "0",
        "display/box_line": "1.0",
        "display/marker_box": "1",
        "display/marker_point": "0",
        "display/point_size": "6.0",
        "display/point_fill": "1",
        "display/point_id_fill": "1",
        "display/point_fill_color": "255,255,0",
        "display/point_fill_alpha": "150",
        "display/id_font_size": "10.0",
        "display/id_font_weight": "500",
        "display/id_outline_width": "0.5",
        "display/id_outline_color": "0,0,0",
        "display/avoid_colors_enabled": "0",
        "display/avoid_colors": "",
        "display/axis_enabled": "0",
        "display/axis_vectors": "0",
        "display/axis_width": "3.0",
        "display/axis_color": "255,255,255",
        "display/axis_alpha": "180",
        "display/axis_outline_width": "1.0",
        "display/axis_tick_len": "8.0",
        "display/axis_tick_min_spacing": "55.0",
        "display/axis_label_font_size": "10.0",
        "display/axis_label_color": "255,255,255",
        "display/axis_label_outline_width": "0.5",
        "display/metric_grid_enabled": "0",
        "display/metric_grid_color": "255,255,255",
        "display/metric_grid_width": "1.5",
        "display/metric_grid_opacity_percent": "80",
        "display/metric_grid_alpha": "204",
        "display/metric_grid_style": "solid",
        "display/metric_grid_size_cm": "5.0",
        "display/metric_grid_outline_width": "0.0",
        "display/trail_before_enabled": "0",
        "display/trail_before_style": "solid",
        "display/trail_before_apply_colors_to_all": "0",
        "display/trail_before_frames": "500",
        "display/trail_before_far_at": "",
        "display/trail_before_all_frames": "0",
        "display/trail_before_simple": "0",
        "display/trail_before_start_color": "255,255,0",
        "display/trail_before_end_color": "140,70,0",
        "display/trail_before_start_alpha": "200",
        "display/trail_before_end_alpha": "100",
        "display/trail_before_start_width": "10.0",
        "display/trail_before_end_width": "2.0",
        "display/trail_before_far_hsv_s": "0",
        "display/trail_before_far_hsv_v": "0",
        "display/trail_before_persistent_ids": "",
        "display/trail_before_all_ids": "0",
        "display/trail_after_enabled": "0",
        "display/trail_after_style": "dot",
        "display/trail_after_apply_colors_to_all": "0",
        "display/trail_after_frames": "500",
        "display/trail_after_far_at": "",
        "display/trail_after_all_frames": "0",
        "display/trail_after_simple": "0",
        "display/trail_after_start_color": "0,255,0",
        "display/trail_after_end_color": "0,255,255",
        "display/trail_after_start_alpha": "200",
        "display/trail_after_end_alpha": "100",
        "display/trail_after_start_width": "10.0",
        "display/trail_after_end_width": "2.0",
        "display/trail_after_far_hsv_s": "0",
        "display/trail_after_far_hsv_v": "0",
        "display/trail_after_persistent_ids": "",
        "display/trail_after_all_ids": "0",
        "display/overlay_render_mode": "cpu",
        "display/overlay_preview_backend": "OpenGL",
        "display/hud_frame": "1",
        "display/hud_time": "0",
        "display/hud_scale": "1",
        "display/hud_counts": "1",
        "display/hud_events": "1",
        "display/hud_camera": "1",
        "display/overlay_packet_workers": "0",
        "display/overlay_packet_prefetch_frames": "12",
        "display/overlay_gpu_text": "1",
        "display/overlay_gpu_geometry": "1",
        "display/overlay_gpu_trail": "1",
        "display/gpu_overlay": "0",
        "display/gpu_allow_tf32": "1",
        "display/gpu_trail_raster": "0",
        "display/gpu_geometry_primitives": "0",
        "display/gpu_canvas_warp": "0",
        "display/trail_alpha_bucket_step": "16",
        "display/trail_color_bucket_step": "16",
        "display/gpu_layer_cache_limit": "32",
        "display/overlay_preview_workers": "1",
        "display/overlay_preview_batch": "1",
        "display/overlay_export_batch": "24",
        "display/overlay_prefetch_frames": "0",
        "display/overlay_export_decode_queue": "2",
        "display/overlay_export_workers": "1",
        "display/overlay_cache_layers": "1",
        "display/compact_save": "0",
        "display/save_target_only": "0",
        "display/idle_layer_cache": "1",
        "display/idle_layer_cache_frames": "4",
        "paths/recovery_dir": "cache/recovery" if macos_bundle() else collapse_portable_path(DEFAULT_RECOVERY_DIR),
        "paths/overlay_cache_dir": "cache/overlay_layers" if macos_bundle() else collapse_portable_path(DEFAULT_LAYER_CACHE_DIR),
        "paths/pts_cache_dir": "cache/pts",
        "recovery/enabled": "1",
        "camera/enabled": "0",
        "camera/show_anchor": "1",
        "camera/show_hud": "1",
        "camera/anchor_count": "1",
        "camera/threshold_px": "1",
        "camera/hud_scale": "3.0",
        "export/encoder": "libx264",
        "export/quality": "26",
        "export/preset": "medium",
        "export/render_workers": str(max(1, min(16, (os.cpu_count() or 4) - 1))),
        "export/ffmpeg_path": "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg",
        "export/container": "mp4",
        "ui/command_panel_height": str(DEFAULT_COMMAND_PANEL_HEIGHT),
        "ui/edit_tab_min_height": "0",
        "ui/button_min_width": "0",
        "ui/window_width": "1660",
        "ui/window_height": "980",
        "ui/right_panel_width": "550",
        "ui/info_panel_height": "240",
        "ui/language": "en",
        "ui/timeline_units": "frame",
    }
    defaults.update({key: str(value) for key, value in PERFORMANCE_DEFAULTS.items()})
    from rendering.hud_renderer import HUD_DEFAULTS
    for name, style in HUD_DEFAULTS.items():
        for field, value in dict(font_size=style['font_size'], position=style['position'],
                                 color='255,255,255', outline_width=2, outline_color='0,0,0').items():
            defaults['display/hud_'+name+'_'+field] = str(value)
    settings.remove("ui/command_panel_max_height")
    settings.remove("display/overlay_export_backend")
    if settings.contains('display/metric_grid_alpha'):
        from core.display_settings import legacy_qt_alpha_to_opacity_percent

        defaults['display/metric_grid_opacity_percent'] = str(
            legacy_qt_alpha_to_opacity_percent(settings.value('display/metric_grid_alpha')))
    for key, value in defaults.items():
        if settings.value(key, None) is None:
            settings.setValue(key, value)
    settings.sync()
    order_settings_ini(SETTINGS_INI_PATH)


def video_file_filter(*, images=False) -> str:
    from core.reviewer_core import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
    patterns = ' '.join('*' + ext for ext in sorted(VIDEO_EXTENSIONS))
    if images:
        patterns += ' ' + ' '.join('*' + ext for ext in sorted(IMAGE_EXTENSIONS))
    from app.i18n import tr
    label = tr('Media files') if images else tr('Video files')
    return label + ' (' + patterns + ');;' + tr('All files (*.*)')


MANUAL_TRACK_EXTENSIONS = {".trk", ".txt", ".tsv"}
