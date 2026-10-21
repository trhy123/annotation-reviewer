"""Canonical bout metadata to CSV-column mapping (independent of Qt)."""
BOUTLIST_FIELDS = (
    'bout_id', 'trial_id', 'phase', 'origin_video_file', 'detection_file',
    'manual_track_file', 'trk_file', 'analysis_start_frame', 'analysis_end_frame',
    'capture_frame', 'nest_x_px', 'nest_y_px', 'scale_px_per_cm', 'scale_calibration',
    'victim_id_at_capture', 'captor_id_at_capture',
    'review_notes', 'info_points', 'info_events', 'camera_motion', 'camera_anchor_keyframes', 'trk_capture_frame', 'trk_align_first_frame',
    'trk_align_last_frame', 'trk_reverse', 'trk_fps', 'frame_offset', 'x_offset',
    'y_offset', 'fps', 'resolution_width', 'resolution_height', 'video_width', 'video_height',
)


# Initial mapping follows the supplied tethered bout list. Unlisted items are opt-in.
_DEFAULT_COLUMNS = set('trial_id phase origin_video_file detection_file fps analysis_start_frame analysis_end_frame capture_frame nest_x_px nest_y_px scale_px_per_cm scale_calibration camera_motion'.split())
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


def canonical_columns(table, mapping):
    """Build a canonical view without modifying the source CSV or its cell spelling."""
    mapping = validate_mapping(mapping)
    names = {column: key for key, column in mapping.items() if column and column in table}
    result = table.drop(columns=[key for key in mapping if key in table and key not in names]).rename(columns=names).copy()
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


def filter_boutlist_review_metadata(metadata,mapping):
    """Do not import disabled/unmapped review values indirectly through Points JSON."""
    if mapping is None:
        return metadata
    import json
    result=dict(metadata)
    points=result.get('info_points')
    if isinstance(points,str):
        try:
            points=json.loads(points)
        except ValueError:
            points=None
    if isinstance(points,dict):
        points=dict(points)
    for key in set(mapping)-set(BOUTLIST_FIELDS):
        if not mapping[key] or key not in result:
            result.pop(key,None)
            if isinstance(points,dict):points.pop(key,None)
        elif isinstance(points,dict) and result[key] not in (None,''):
            points[key]=result[key]
    if isinstance(points,dict):result['info_points']=points
    return result
