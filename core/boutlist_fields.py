"""Canonical bout metadata to CSV-column mapping (independent of Qt)."""
BOUTLIST_FIELDS = (
    'bout_id', 'trial_id', 'phase', 'origin_video_file', 'detection_file',
    'manual_track_file', 'trk_file', 'analysis_start_frame', 'analysis_end_frame',
    'capture_frame', 'nest_x_px', 'nest_y_px', 'scale_px_per_cm',
    'victim_id_at_capture', 'captor_id_at_capture', 'left_censored',
    'verified_capture_pair', 'verified_exposed_bees', 'verified_other_hornets',
    'review_notes', 'camera_motion', 'trk_capture_frame', 'trk_align_first_frame',
    'trk_align_last_frame', 'trk_reverse', 'trk_fps', 'frame_offset', 'x_offset',
    'y_offset', 'fps', 'resolution_width', 'resolution_height', 'video_width', 'video_height',
)


def validate_mapping(values):
    mapping = {key: str(values.get(key, key)).strip() for key in BOUTLIST_FIELDS}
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
    source = table.copy()
    result = table.drop(columns=[key for key in BOUTLIST_FIELDS if key in table], errors='ignore').copy()
    # A legacy full calibration in the bout list is not a source of calibration geometry.
    result = result.drop(columns=['scale_calibration'], errors='ignore')
    for key, column in mapping.items():
        if column and column in source:
            result[key] = source[column]
    result.attrs.update(table.attrs)
    return result


def mapped_updates(updates, mapping):
    mapping = validate_mapping(mapping)
    return {mapping.get(key, key): value for key, value in updates.items()
            if key != 'scale_calibration' and mapping.get(key, key)}
