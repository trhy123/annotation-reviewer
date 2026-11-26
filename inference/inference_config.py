"""Per-instance inference postprocessing presets (no shared mutable defaults)."""
from inference.postprocess.pipeline import validate_pipeline
import copy
import json
import math
from pathlib import Path
import sys

from app.paths import application_data_root, bundled_resources_root, is_packaged, macos_bundle


RESOURCE_DIR = Path(__file__).resolve().parent.parent

def _key(value):
    return str(value).strip().casefold().replace('-', '_').replace('/', '_').replace(' ', '_')


def _bundled_presets_directory() -> Path:
    """Immutable schema/default presets, available before QApplication exists."""
    if macos_bundle() is not None:
        return bundled_resources_root() / "presets_inference"
    if not is_packaged():
        return RESOURCE_DIR / "presets_inference"
    candidates = [bundled_resources_root() / "presets_inference"]
    if getattr(sys, "_MEIPASS", None):
        candidates.append(Path(sys._MEIPASS) / "presets_inference")
    return next((path for path in candidates if path.is_dir()), candidates[0])


def presets_directory() -> Path:
    """Use external editable presets when present, otherwise bundled defaults.

    This function is called during imports, before app.config has initialized
    the writable Application Support directory. Never require user-data setup
    simply to import the inference configuration.
    """
    bundle = macos_bundle()
    if bundle is not None:
        user_presets = application_data_root() / "presets_inference"
        if user_presets.is_dir() and any(
            p.name != "postprocess_schema.json" for p in user_presets.glob("*.json")
        ):
            return user_presets
    return _bundled_presets_directory()


def _schema_path() -> Path:
    # Postprocessing schema ships with this program version. User-editable
    # presets may be stored outside .app, but must not override the schema.
    return _bundled_presets_directory() / "postprocess_schema.json"


# Keys present in the original schema distinguish complete snapshots from patches.
_schema = json.loads(_schema_path().read_text(encoding="utf-8"))
LEGACY_KEYS = {
    "modules": tuple(key for key in _schema["modules"] if key not in {
        "dual_confidence", "gap_recovery", "position_hold", "gap_interpolation", "preserve_observed_boxes",
        "conservative_assignment", "overlap_id_reuse", "clear_raw_aliases",
        "guard_missing_owners", "guard_raw_continuation", "guard_gap_assignment",
        "retain_unconfirmed_observations", "fixed_postprocess_nms", "low_conf_geometry_fallback"}),
    "parameters": tuple(key for key in _schema["parameters"] if key not in {
        "LOW_CONF_MAX_SECONDS", "ASSIGNMENT_AMBIGUITY_MARGIN", "ADJACENT_RESIDUAL_FACTOR", "LOW_DET_CONF_THRESHOLD"}),
}


def _preset_files():
    # Older portable installs may still carry custom presets under the old name.
    names = {}
    for directory in (presets_directory(), application_data_root() / "presets_detection"):
        for path in directory.glob("*.json"):
            if path.name != "postprocess_schema.json":
                names.setdefault(path.name.casefold(), path)
    return sorted(names.values())


def list_presets():
    result = []
    for path in _preset_files():
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        result.append((value["preset"], value["preset"], path, value))
    return sorted(result, key=lambda entry: (not bool(entry[3].get('default')), entry[0].casefold()))


def preset_tip(preset, key):
    """Read preset-owned help; missing, blank or unreadable help has no fallback."""
    try:
        paths = _preset_files()
    except OSError:
        return '--'
    for path in paths:
        try:
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            aliases = value.get('aliases', [])
            names = [value.get('preset', ''), *(aliases if isinstance(aliases, list) else [])]
            if _key(preset) not in {_key(name) for name in names}:
                continue
            tips = value.get('tips', {})
            text = tips.get(key) if isinstance(tips, dict) else None
            return text.strip() if isinstance(text, str) and text.strip() else '--'
        except (OSError, UnicodeError, ValueError, AttributeError):
            continue
    return '--'

def default_preset():
    presets = list_presets()
    selected = next((entry for entry in presets if entry[3].get("default")), None)
    if selected is None:
        selected = next(iter(presets), None)
    if selected is None:
        raise ValueError("No postprocessing presets found.")
    return selected[1]


def load_config(preset=None, overrides=None):
    """Validate complete historical snapshots independently of installed presets."""
    schema = json.loads(_schema_path().read_text(encoding="utf-8"))
    if overrides is not None and not isinstance(overrides, dict):
        raise ValueError("Config overrides must be a dict")
    for group in ("modules", "parameters"):
        if overrides is not None and not isinstance(overrides.get(group, {}), dict):
            raise ValueError(f"{group} must be a dict")
    name = str(preset or (overrides or {}).get("preset") or default_preset())
    match = next((entry for entry in list_presets()
                  if _key(name) in {_key(entry[1]), _key(entry[0]), *map(_key, entry[3].get("aliases", []))}), None)
    if match:
        name = match[1]
    complete = (isinstance(overrides, dict) and
                all(set(schema[group]) - set(overrides.get(group, {})) <=
                    (set(schema[group]) - set(LEGACY_KEYS[group])) for group in ("modules", "parameters")))
    if match is None and not complete:
        raise ValueError(f"Unknown inference preset: {preset}")
    config = copy.deepcopy(schema)
    config["preset"] = name
    # A saved snapshot must not inherit new same-name preset behavior.
    if not complete:
        config['confidence_policy'] = match[3].get('confidence_policy', 'legacy')
        config['pipeline'] = copy.deepcopy(match[3].get('pipeline', schema['pipeline']))
        for group in ("modules", "parameters"):
            config[group].update(match[3].get(group, {}))
    if overrides is not None:
        if not isinstance(overrides, dict):
            raise ValueError("Config overrides must be a dict")
        config['pipeline'] = copy.deepcopy(overrides.get('pipeline', config['pipeline']))
        unknown = set(overrides) - (set(config) | {'display_name', 'aliases', 'default', 'tips'})
        if unknown:
            raise ValueError(f"Unknown config fields: {sorted(unknown)}")
        if overrides.get("version", 1) != 1:
            raise ValueError("Unsupported inference config version")
        config['confidence_policy'] = overrides.get('confidence_policy', config['confidence_policy'])
        if config['confidence_policy'] not in ('legacy', 'dual_stream_v1'):
            raise ValueError('Unsupported confidence policy')
        if "preset" in overrides and _key(overrides['preset']) != _key(name) and not (match and _key(overrides['preset']) in {_key(match[0]), *map(_key, match[3].get('aliases', []))}):
            raise ValueError("Override preset does not match selected preset")
        for group in ("modules", "parameters"):
            values = overrides.get(group, {})
            if not isinstance(values, dict):
                raise ValueError(f"{group} must be a dict")
            unknown = set(values) - set(config[group])
            if unknown:
                raise ValueError(f"Unknown {group}: {sorted(unknown)}")
            for key, value in values.items():
                default = config[group][key]
                if isinstance(default, bool):
                    valid = isinstance(value, bool)
                elif isinstance(default, list):
                    valid = isinstance(value, (list, tuple)) and len(value) == len(default) and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)
                else:
                    valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                    integer_parameter = key.endswith(("_FRAMES", "_HITS", "_COUNT", "_BINS", "_SUPPORT"))
                    if integer_parameter:
                        valid = valid and int(value) == value
                    if default >= 0:
                        valid = valid and value >= 0
                if not valid:
                    raise ValueError(f"Invalid {group}.{key}: {value!r}")
                config[group][key] = list(value) if isinstance(value, tuple) else copy.deepcopy(value)
    if not 0 <= config['parameters']['LOW_DET_CONF_THRESHOLD'] <= config['parameters']['MAIN_DET_CONF_THRESHOLD'] <= 1:
        raise ValueError("Detection confidence thresholds must satisfy 0 <= low <= main <= 1")
    if config["parameters"]["STATIC_HISTORY_MIN_HITS"] < 2:
        raise ValueError("STATIC_HISTORY_MIN_HITS must be at least 2")
    if config["parameters"]["STATIC_RELINK_SIZE_RATIO"] < 1:
        raise ValueError("STATIC_RELINK_SIZE_RATIO must be at least 1")
    config['pipeline'] = validate_pipeline(config['pipeline'])
    return config
