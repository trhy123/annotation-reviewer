"""Canonical bout metadata to CSV-column mapping (independent of Qt)."""
import json
from ast import literal_eval
from pathlib import Path

from app.constants import OBSOLETE_REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_KEYS

POINT_METADATA_COLUMNS = (REVIEWER_METADATA_COLUMN, OBSOLETE_REVIEWER_METADATA_COLUMN)
ANNOTATION_FILE_COLUMNS = ('annotation_file', 'detection_file', 'detection_csv')


def annotation_file_value(row, columns=ANNOTATION_FILE_COLUMNS):
    """Read equivalent path fields from a legacy row or queue entry."""
    values = list(dict.fromkeys(str(row.get(column) or '').strip() for column in columns))
    values = [value for value in values if value]
    if len(values) > 1:
        raise ValueError('Conflicting annotation file column values.')
    return values[0] if values else ''


def annotation_file_columns(columns, mapping=None):
    if mapping is not None and mapping.get('annotation_file', 'annotation_file') != 'annotation_file':
        return ()
    other_columns = {value for key, value in (mapping or {}).items() if key != 'annotation_file'}
    return tuple(column for column in ANNOTATION_FILE_COLUMNS if column in columns and column not in other_columns)


def canonical_annotation_columns(table, columns):
    if not columns:
        return table
    primary, *aliases = columns
    result = table.drop(columns=aliases).rename(columns={primary: 'annotation_file'})
    if aliases:
        value = table[primary]
        for alias in aliases:
            current, alternate = value.str.strip(), table[alias].str.strip()
            if (current.ne('') & alternate.ne('') & current.ne(alternate)).any():
                raise ValueError('Conflicting annotation file column values.')
            value = value.mask(current.eq(''), table[alias])
        result['annotation_file'] = value
    return result


def annotation_candidates(table, annotation_path, boutlist_path):
    """Prefer resolved identity and keep the name fallback for unresolved legacy names."""
    if 'annotation_file' not in table:
        return table, False
    from app.config import resolve_boutlist_path

    requested = Path(annotation_path).resolve()
    names = table['annotation_file'].fillna('').astype(str).str.strip()
    resolved = names.map(lambda value: resolve_boutlist_path(value, boutlist_path))
    exact = resolved.eq(requested)
    if exact.any():
        return table.loc[exact], True
    legacy = names.map(lambda value: not value or Path(value).name == value)
    exists = resolved.map(lambda path: path is not None and path.exists())
    return table.loc[legacy & ~exists], False

MATCH_ALIGNMENT_FIELDS = (
    'trk_capture_frame', 'trk_video_reference', 'trk_align_first_frame', 'trk_align_last_frame',
    'trk_reverse', 'trk_fps', 'frame_offset', 'x_offset', 'y_offset',
)

BOUTLIST_FIELDS = (
    'bout_id', 'trial_id', 'phase', 'victim_id_at_capture',
    'captor_id_at_capture', 'resolution_width', 'resolution_height', 'video_width',
    'video_height', 'fps', 'analysis_start_frame', 'analysis_end_frame',
    'capture_frame', 'nest_x_px', 'nest_y_px', 'hive_reference_frame',
    'scale_px_per_cm', 'scale_calibration', 'annotation_file', 'origin_video_file',
    'camera_motion', 'camera_anchor_keyframes', 'trk_file', 'manual_track_file',
    'trk_capture_frame', 'trk_video_reference', 'frame_offset', 'x_offset', 'y_offset',
    'trk_align_first_frame', 'trk_align_last_frame', 'trk_reverse', 'trk_fps',
    'review_notes', 'info_points', 'info_events',
)


# Initial mapping follows the supplied tethered bout list. Unlisted items are opt-in.
_DEFAULT_COLUMNS = set('trial_id phase origin_video_file annotation_file fps analysis_start_frame analysis_end_frame capture_frame nest_x_px nest_y_px scale_px_per_cm scale_calibration camera_motion'.split())
DEFAULT_MAPPING = {key: key if key in _DEFAULT_COLUMNS else '' for key in BOUTLIST_FIELDS}
JSON_FIELDS = {'scale_calibration', 'info_points', 'info_events', 'camera_anchor_keyframes'}


def validate_mapping(values):
    mapping = {key: str(values.get(key, DEFAULT_MAPPING.get(key, ''))).strip() for key in dict.fromkeys((*BOUTLIST_FIELDS,*values))}
    used = {}
    for key, column in mapping.items():
        if not column:
            continue
        if column in used:
            raise ValueError(f'Column {column!r} is assigned to both {used[column]} and {key}.')
        if '\n' in column or '\r' in column:
            raise ValueError('Column names must fit on one line.')
        used[column] = key
    return mapping


def mapping_from_catalog(sync_fields, verification):
    enabled={row['key'] for row in sync_fields if row['enabled']}
    if any(row['key'] in enabled and row['enabled'] and row['sync'] for row in verification):
        raise ValueError('A field cannot be enabled in both sync fields and review fields.')
    values=dict.fromkeys(BOUTLIST_FIELDS,'')
    values.update({row['key']:row['column'] if row['enabled'] else '' for row in sync_fields})
    values.update({row['key']:row['column'] if row['enabled'] and row['sync'] else '' for row in verification})
    return validate_mapping(values)


def canonical_columns(table, mapping):
    """Build a canonical view without modifying the source CSV or its cell spelling."""
    mapping = validate_mapping(mapping)
    table = canonical_annotation_columns(table, annotation_file_columns(table, mapping))
    names = {column: key for key, column in mapping.items() if column and column in table}
    known = (*mapping, *ANNOTATION_FILE_COLUMNS)
    hidden = [key for key in dict.fromkeys(known) if key in table and key not in names]
    result = table.drop(columns=hidden).rename(columns=names).copy()
    identifiers = [key for key in ('bout_id', 'trial_id') if key in result]
    if len(identifiers) > 1:
        values = result[identifiers].apply(lambda column: column.str.strip())
        first = values.replace('', None).bfill(axis=1).iloc[:, 0]
        if values.apply(lambda column: column.ne('') & column.ne(first)).any(axis=None):
            raise ValueError('Conflicting bout_id and trial_id values in boutlist.')
    result.attrs.update(table.attrs)
    return result


def mapped_updates(updates, mapping):
    mapping = validate_mapping(mapping)
    return {mapping.get(key, key): value for key, value in updates.items()
            if mapping.get(key, key)}


def verification_field_names(definitions):
    if not isinstance(definitions, (list, tuple)):
        return set()
    return {
        name for row in definitions if isinstance(row, dict)
        for name in (row.get('key'), row.get('column')) if isinstance(name, str) and name
    } - set(BOUTLIST_FIELDS) - set(REVIEWER_METADATA_KEYS)


def point_values(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def annotation_metadata_with_points(metadata):
    """Use the annotation's embedded marker values over legacy top-level copies."""
    points = (point_values(metadata.get(REVIEWER_METADATA_COLUMN))
              or point_values(metadata.get(OBSOLETE_REVIEWER_METADATA_COLUMN)) or {})
    result = {**metadata, **points}
    for axis in ('x', 'y'):
        if f'hive_{axis}_px' in result:
            result[f'nest_{axis}_px'] = result[f'hive_{axis}_px']
    return result


def nonstandard_point_fields(metadata):
    return {
        name for column in POINT_METADATA_COLUMNS
        for name in (point_values(metadata.get(column)) or {})
    } - set(REVIEWER_METADATA_KEYS) - set(BOUTLIST_FIELDS)


def standard_points(values):
    return {key: value for key, value in values.items() if key in REVIEWER_METADATA_KEYS}


def annotation_metadata_without_verification(metadata, fields):
    """Keep verification answers in the Boutlist, including for old result files."""
    omitted = fields | nonstandard_point_fields(metadata) | {'verify_types'}
    result = {key: value for key, value in metadata.items() if key not in omitted}
    for column in POINT_METADATA_COLUMNS:
        points = point_values(result.get(column))
        if points is not None:
            result[column] = standard_points(points)
    return result


def point_command_without_verification(params):
    values = params.get('values')
    if not isinstance(values, dict):
        return params
    points = standard_points(values)
    if len(points) == len(values):
        return params
    return {**params, 'values': points} if points else None


def is_verification_log_entry(entry, fields):
    if entry.get('op') != 'set_info_points':
        return False
    details = str(entry.get('details', ''))
    _, marker, values_text = details.partition('values=')
    if marker and values_text.startswith('{'):
        try:
            values = literal_eval(values_text[:values_text.rfind('}') + 1])
        except (ValueError, SyntaxError, RecursionError):
            pass
        else:
            if isinstance(values, dict):
                return any(key not in REVIEWER_METADATA_KEYS for key in values)
    return any(f"'{key}':" in details or f'"{key}":' in details for key in fields)
