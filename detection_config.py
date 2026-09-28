"""Per-instance detection postprocessing presets (no shared mutable defaults)."""
import copy
import json
import math
from pathlib import Path


def _preset_name(preset):
    name = str(preset).strip().lower().replace('-', '_').replace('/', '_').replace(' ', '_')
    if name == "revised":
        name = "bee_hornet_revised"
    if name == "default":
        name = "Default"
    return name


def load_config(preset="Default", overrides=None):
    """Return a fresh JSON dict; overrides merge modules/parameters by key."""
    name = _preset_name(preset)
    if name not in ("Default", "bee_hornet_revised", "precision_first"):
        raise ValueError(f"Unknown detection preset: {preset}")
    with (Path(__file__).parent / "presets" / f"{name}.json").open(encoding="utf-8") as stream:
        config = json.load(stream)
    # Older sidecars remain valid; these defaults reproduce their old behavior.
    for key, value in {
        'gap_recovery': True, 'position_hold': True, 'gap_interpolation': True,
        'preserve_observed_boxes': False, 'conservative_assignment': False,
        'overlap_id_reuse': True,
    }.items():
        config['modules'].setdefault(key, value)
    config['parameters'].setdefault('ASSIGNMENT_AMBIGUITY_MARGIN', 0.20)
    config['parameters'].setdefault('ADJACENT_RESIDUAL_FACTOR', 1.0)
    if overrides is not None:
        if not isinstance(overrides, dict):
            raise ValueError("Config overrides must be a dict")
        unknown = set(overrides) - set(config)
        if unknown:
            raise ValueError(f"Unknown config fields: {sorted(unknown)}")
        if overrides.get("version", 1) != 1:
            raise ValueError("Unsupported detection config version")
        if "preset" in overrides and _preset_name(overrides['preset']) != name:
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
    if config["parameters"]["STATIC_HISTORY_MIN_HITS"] < 2:
        raise ValueError("STATIC_HISTORY_MIN_HITS must be at least 2")
    if config["parameters"]["STATIC_RELINK_SIZE_RATIO"] < 1:
        raise ValueError("STATIC_RELINK_SIZE_RATIO must be at least 1")
    return config
