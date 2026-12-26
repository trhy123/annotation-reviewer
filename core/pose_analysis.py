"""Pose measurements using the same saved geometry and time as box trajectories."""
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote
import json
import math

import numpy as np
import pandas as pd

from core.annotation_geometry import registered_annotation_rows, geometry_fingerprint
from core.markers import analysis_intervals
from core.pose_layout import default_links, labels, layout_key, read_links
from core.trajectory_analysis import assign_segments, calculate_kinematics, hard_break_mask
from media.analysis_clock import analysis_window, experiment_seconds


_ID = ('sample_id', 'instance')
_INFO = ('frame', 'track_id', 'class', 'time_s', 'analysis_time_s', 'time_verified', 'analysis_keep', 'pose_review')
_LINKS = ('repair_no_link_before', 'repair_no_link_after', 'repair_segment_id', 'analysis_duplicate_flag')


def read_pose_layouts(path):
    """Read only the Qt INI skeleton and direction overrides, without loading Qt."""
    layouts = {}
    section = ''
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        if line.startswith('['):
            section = line.strip()
        if section == '[pose_display]' and line.startswith('links\\'):
            encoded, _, value = line.partition('=')
            key = 'pose_display/' + unquote(encoded.replace('\\', '/'))
            links = read_links(key, json.loads(value) if value.startswith('"') else value)
            if links is None:
                raise ValueError(f'Invalid pose layout: {key}')
            layouts[key] = links
    return layouts


def pose_points(rows, *, metadata=None, layouts=None, min_score=0., include_interpolated=True,
                include_extrapolated=False):
    """Expand one sample. Keep observations and analysis eligibility separate.

    Use the reader's metadata or supply the saved metadata alongside raw rows.
    Layout overrides accept the same keys and (edges, arrow) values as Reviewer.
    """
    if not 0 <= min_score <= 1:
        raise ValueError("min_score must be between 0 and 1")
    meta = rows.attrs.get('metadata', {}) if metadata is None else metadata
    profiles = meta.get('pose_profiles') or {}
    if layouts is None:
        layouts = meta.get('pose_layouts') or (meta.get('display_styles') or {}).get('global') or {}
    if 'sample_id' in rows and rows.sample_id.nunique(dropna=False) > 1:
        raise ValueError('Expand each video separately with pose_samples to preserve its calibration.')

    @lru_cache(maxsize=128)
    def skeleton(names, edges):
        pose = dict(nodes=dict.fromkeys(names), edges=edges)
        key = layout_key(pose, profiles)
        custom = layouts.get(key)
        if isinstance(custom, str):
            custom = read_links(key, custom)
        if isinstance(custom, dict):
            custom = custom['edges'], custom['arrow']
        links, arrow = custom or default_links(pose, profiles)
        return (labels(pose, profiles, 'roles'), labels(pose, profiles),
                tuple(map(tuple, links)), tuple(arrow))

    def records():
        for i, value in enumerate(rows.get('pose_json', ())):
            if not isinstance(value, dict):
                if pd.isna(value) or not value:
                    continue
                value = json.loads(value)
            if not value:
                continue
            nodes = value['nodes']
            roles, display, edges, arrow = skeleton(tuple(nodes), tuple(map(tuple, value.get('edges', ()))))
            for name, node in nodes.items():
                x, y, score = node.get('x'), node.get('y'), node.get('score')
                state, origin = node.get('state'), node.get('origin')
                valid = (state == 'visible' and x is not None and y is not None
                         and math.isfinite(x) and math.isfinite(y)
                         and (score is None or score >= min_score)
                         and (include_interpolated or origin != 'interpolated'))
                yield (i, name, x, y, score, state, origin, bool(node.get('locked')), valid,
                       roles[name], display[name], edges, arrow)

    columns = ['instance', 'name', 'x_px', 'y_px', 'score', 'state', 'origin', 'locked', 'valid',
               'role', 'label', 'edges', 'arrow']
    points = pd.DataFrame.from_records(records(), columns=columns)
    offsets = [k for k in ('camera_motion_dx', 'camera_motion_dy') if k in rows]
    fields = [k for k in ('sample_id', *_INFO, *_LINKS, *offsets) if k in rows]
    points = points.join(rows[fields].reset_index(drop=True), on='instance')
    if 'sample_id' not in points and 'sample_id' in meta:
        points['sample_id'] = meta['sample_id']
    if points.empty:
        return points.assign(point_valid=False, in_analysis_range=False, registered_x_px=np.nan,
                             registered_y_px=np.nan, registered_x_cm=np.nan, registered_y_cm=np.nan,
                             registered_ruler_s_cm=np.nan, coordinate_dimension='', analysis_time_s=np.nan)

    if 'frame' not in points:
        raise ValueError('Keypoint registration requires frame numbers.')
    if 'metric_contract_id' in rows and not meta:
        raise ValueError('Provide the original metadata for registered rows.')
    info = meta.get('info_points') or {}
    bounds = analysis_window(meta)
    ranges = analysis_intervals(info, info.get('marker_types'), bounds.get('analysis_start_frame'),
                                bounds.get('analysis_end_frame'), info.get('capture_frame') or np.inf)
    frames = pd.to_numeric(points.frame, errors='coerce')
    within = pd.Series(not ranges, index=points.index)
    for start, end in ranges:
        within |= frames.between(start, end)
    projection = points[['frame', 'x_px', 'y_px', *offsets]].rename(columns={'x_px':'x','y_px':'y'})
    values, contract = registered_annotation_rows(projection, meta)
    contract['position'] = 'projected_source_keypoint'
    contract.pop('id')
    contract['id'] = values['metric_contract_id'] = geometry_fingerprint(contract)
    for key in ('registered_x_px', 'registered_y_px', 'registered_x_cm', 'registered_y_cm',
                'registered_ruler_s_cm', 'metric_status', 'camera_frame_status', 'metric_contract_id',
                'coordinate_dimension', 'coordinate_unit'):
        points[key] = values[key]
    clock = contract['timeline']
    supplied_clock = meta.get('analysis_timeline') or clock
    points['time_verified'] = rows.attrs.get('time_verified', supplied_clock.get('experiment_verified', False))
    if 'analysis_time_s' not in points:
        if 'time_s' in points and not clock['rate_verified'] and clock['experiment_time']['mode'] == 'original':
            points['analysis_time_s'] = points.time_s
        elif clock['experiment_available'] and (clock['rate_verified'] or clock['experiment_time']['mode'] == 'mapped'):
            points['analysis_time_s'] = experiment_seconds(clock, frames.to_numpy(float))[1]
        else:
            points['analysis_time_s'] = np.nan
    elif supplied_clock.get('timestamp_source') == 'fps_derived' and rows.attrs.get('time_basis') == 'fps_derived':
        points['analysis_time_s'] = np.nan
    points['point_valid'] = points.valid & within
    if not include_extrapolated:
        points.loc[points.metric_status.eq('extrapolated'), 'point_valid'] = False
    points['point_valid'] &= ~hard_break_mask(points)
    if contract['scale_status'] != 'available':
        points['point_valid'] = False
    points['in_analysis_range'] = within
    # Avoid copying the full per-frame solution into each pandas slice.
    points.attrs['pose_coordinate_contract'] = {k: contract[k] for k in
        ('id', 'axes', 'unit', 'position', 'scale_status', 'camera_solution_status', 'coordinate_dimension')}
    points.attrs['pose_coordinate_contract']['time_verified'] = bool(points.time_verified.iloc[0])
    return points


def pose_samples(samples, **options):
    """Expand each sample with its own metadata before concatenating by sample ID."""
    tables, contracts = [], {}
    for key, rows in samples.items():
        points = pose_points(rows, **options)
        points['sample_id'] = key
        contracts[key] = points.attrs.pop('pose_coordinate_contract', None)
        tables.append(points)
    if not tables:
        raise ValueError('Provide at least one sample.')
    result = pd.concat(tables, ignore_index=True)
    result.attrs['pose_coordinate_contracts'] = contracts
    return result


def _coordinates(points, space):
    if space == 'source':
        return ['x_px', 'y_px'], 'px'
    if space == 'registered':
        return ['registered_x_px', 'registered_y_px'], 'px'
    if space == 'metric' and (points.empty or points.coordinate_dimension.eq('2d').all()):
        return ['registered_x_cm', 'registered_y_cm'], 'cm'
    raise ValueError('Use source, registered, or metric (requires a saved 2D scale for every sample).')


def _vertices(points, names, space):
    columns, unit = _coordinates(points, space)
    identity = [k for k in _ID if k in points]
    keys = identity + [k for k in _INFO if k in points]
    out = points[keys].drop_duplicates(identity).set_index(identity)
    coords = []
    for name in names:
        part = points.loc[points.name.eq(name) & points.point_valid, identity + columns]
        coords.append(part.set_index(identity).reindex(out.index).to_numpy(dtype=float, na_value=np.nan))
    return out.reset_index(), coords, unit


def pose_axis(points, start=None, end=None, *, space='source', min_length=0.):
    """Measure a named vector or the saved arrow. Pixel angles are CCW from right.
    Metric angles follow the saved coordinate axes, as in the geometry contract.
    """
    if start is None and end is None:
        return _links(points, 'arrow', space, min_length)
    if not start or not end or start == end or min_length < 0:
        raise ValueError("Choose two different point names and a nonnegative minimum length.")
    out, (a, b), unit = _vertices(points, (start, end), space)
    out['start_name'], out['end_name'] = start, end
    out[['start_x_'+unit, 'start_y_'+unit]] = a
    out[['end_x_'+unit, 'end_y_'+unit]] = b
    dx, dy = (b-a).T
    length = np.hypot(dx, dy)
    out['length_'+unit] = length
    out['reliable'] = np.isfinite(length) & (length > 1e-6) & (length >= min_length)
    out['angle_deg'] = np.where(out.reliable, np.degrees(np.arctan2(-dy if unit == 'px' else dy, dx)) % 360, np.nan)
    return out


def _links(points, field, space, min_length):
    tables = []
    for links, group in points.groupby(field, sort=False):
        for a,b in ([links] if field == 'arrow' and links else links):
            tables.append(pose_axis(group, a, b, space=space, min_length=min_length))
    if not tables:
        return pose_axis(points.iloc[:0], 'start', 'end', space=space)
    return pd.concat(tables, ignore_index=True)


def pose_bones(points, *, space='source', min_length=0.):
    """One vector per declared edge, including edges with unavailable endpoints."""
    return _links(points, 'edges', space, min_length)


def pose_angle(points, first, vertex, last, *, space='source'):
    """Unsigned joint angle at vertex, in degrees. Undefined for a collapsed arm."""
    if len({first, vertex, last}) < 3:
        raise ValueError('Choose three different keypoint names.')
    out, (a,b,c), _ = _vertices(points, (first, vertex, last), space)
    u, v = a-b, c-b
    length = np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1)
    cosine = np.divide((u*v).sum(axis=1), length, out=np.full(len(out),np.nan), where=length > 1e-12)
    out['angle_deg'] = np.degrees(np.arccos(np.clip(cosine, -1, 1)))
    out['reliable'] = np.isfinite(out.angle_deg)
    return out


def pose_quality(points):
    """Keep visibility, usable measurements and completeness distinct."""
    identity = [k for k in _ID if k in points]
    keys = identity + [k for k in _INFO if k in points]
    out = points[keys].drop_duplicates(identity)
    flags = points[identity].assign(usable=points.point_valid, missing=points.state.eq('missing'),
                                    occluded=points.state.eq('occluded'), interpolated=points.origin.eq('interpolated'),
                                    score=pd.to_numeric(points.score, errors='coerce'))
    counts = flags.groupby(identity, sort=False, dropna=False).agg(
        nodes=('usable','size'), usable=('usable','sum'), complete=('usable','all'),
        missing=('missing','sum'), occluded=('occluded','sum'), interpolated=('interpolated','sum'),
        min_score=('score','min'))
    return out.join(counts, on=identity).reset_index(drop=True)


def pose_trajectory(points, name, *, space='registered', max_gap_s=.1, by_role=False):
    """Use box trajectory segmentation and kinematics on one node per ID and frame."""
    if 'track_id' not in points:
        raise ValueError('Tracking a point requires track_id.')
    if not math.isfinite(max_gap_s) or max_gap_s < 0:
        raise ValueError('max_gap_s must be finite and nonnegative.')
    key = 'role' if by_role else 'name'
    out = points.loc[points[key].eq(name)].copy().reset_index(drop=True)
    if space == 'ruler':
        if not out.coordinate_dimension.eq('1d').all():
            raise ValueError('Along-ruler trajectories require a saved 1D scale.')
        out['x'], out['y'] = out.registered_ruler_s_cm, 0.
        unit = 'cm_along_ruler'
    else:
        columns, unit = _coordinates(out, space)
        out[['x','y']] = out[columns].to_numpy(dtype=float, na_value=np.nan)
    out.loc[~out.point_valid, ['x','y']] = np.nan
    out['coordinate_unit'] = unit
    out = calculate_kinematics(assign_segments(out, max_gap_s=max_gap_s))
    return out.drop(columns='y').rename(columns={'x':'ruler_s_cm'}) if space == 'ruler' else out
