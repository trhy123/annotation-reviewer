"""Column predicates and trajectory measurements; no GUI or mutable session state."""
from dataclasses import dataclass, field
import csv
import json
import math
import numpy as np
import pandas as pd
from core.scale_calibration import pixels_to_metric


MOTION_FIELDS = {
    '@speed': 'Speed', '@acceleration': 'Acceleration magnitude',
    '@tangential_acceleration': 'Tangential acceleration', '@ax': 'Acceleration X',
    '@ay': 'Acceleration Y', '@direction': 'Local direction (deg)',
    '@overall_direction': 'Segment direction (deg)', '@displacement': 'Segment displacement',
    '@path_length': 'Segment path length', '@tortuosity': 'Segment tortuosity',
    '@turning_angle': 'Turning angle (deg)', '@curvature': 'Curvature',
    '@segment_mean_speed': 'Segment mean speed',
}
STAT_FIELDS = {'@frames': 'Frames', '@interpolated_frames': 'Interpolated frames',
               '@interpolation_percent': 'Interpolation %', '@max_speed': 'Maximum speed',
               '@median_speed': 'Median speed'}
OPERATORS = ('equals', 'not equals', 'contains', 'not contains', 'starts with', 'ends with',
             'in', 'not in', '>', '>=', '<', '<=', 'between', 'outside',
             'is missing', 'is not missing', 'is true', 'is false')


def interpolation_mask(frame):
    result = pd.Series(False, index=frame.index)
    for column in ('interpolated', 'is_interpolated', 'manual_input_interpolated'):
        if column in frame:
            result |= pd.to_numeric(frame[column], errors='coerce').fillna(0).ne(0)
            result |= frame[column].fillna('').astype(str).str.strip().str.lower().isin(['true','yes','on'])
    for column in ('source', 'state', 'position_source'):
        if column in frame:
            values = frame[column].dropna().unique()
            matching = [value for value in values if 'interp' in str(value).lower()]
            result |= frame[column].isin(matching)
    if 'position_source' in frame:
        result |= frame['position_source'].eq('curve_fill').fillna(False)
    return result


def manual_filter_uid(name, frame, order):
    return 'manual:' + json.dumps([str(name), None if pd.isna(frame) else int(frame),
                                  None if pd.isna(order) else int(order)], ensure_ascii=False)


def filter_records(automatic, manual=None):
    """Build a detached query view, retaining every actual source column."""
    batches = []
    if automatic is not None and not automatic.empty:
        data = automatic.copy()
        data['_filter_uid'] = data['_review_uid'].astype(str)
        data['_filter_identity'] = 'ID ' + data['track_id'].map(lambda value: str(int(value)) if pd.notna(value) and float(value).is_integer() else str(value))
        data['@record_type'] = 'annotation'
        batches.append(data)
    if manual is not None and not manual.empty:
        data = manual.copy()
        data['frame'] = pd.to_numeric(data['manual_frame_aligned'], errors='coerce')
        for field in ('x','y'):
            if field not in data:
                data[field] = pd.to_numeric(data.get(field+'_px'), errors='coerce')
        data['_filter_uid'] = [manual_filter_uid(row.get('manual_track_name',''), row.get('manual_frame_aligned'),
                              row.get('point_order')) for row in data.to_dict('records')]
        data['_filter_identity'] = 'Manual ' + data['manual_track_name'].astype(str)
        data['@record_type'] = 'manual'
        batches.append(data)
    if not batches:
        return pd.DataFrame(columns=['_filter_uid','_filter_identity','frame','x','y','@record_type'])
    return pd.concat(batches, ignore_index=True, sort=False)


def motion_metrics(records, *, fps, window=1, include_interpolated=True, unit='px',
                   calibration=None, matrices=None, kept_only=False):
    """Measure contiguous runs; gaps, duplicate times and stationary direction stay undefined."""
    result = pd.DataFrame(np.nan, index=records.index, columns=list(MOTION_FIELDS))
    if records.empty:
        return result
    xy = records[['x','y']].apply(pd.to_numeric, errors='coerce').to_numpy(float, copy=True)
    frames = pd.to_numeric(records['frame'], errors='coerce').to_numpy(float)
    if matrices is not None:
        for frame in np.unique(frames[np.isfinite(frames)]):
            matrix = matrices.get(int(frame))
            indexes = np.flatnonzero(frames == frame)
            if matrix is None:
                xy[indexes] = np.nan
                continue
            mapped = np.column_stack((xy[indexes], np.ones(len(indexes)))) @ np.asarray(matrix).T
            denominator = mapped[:,2]
            valid = np.abs(denominator) > 1e-12
            xy[indexes] = np.nan
            xy[indexes[valid]] = mapped[valid,:2]/denominator[valid,None]
    if unit == 'cm':
        if calibration is None:
            raise ValueError('A valid Scale calibration is required for cm measurements.')
        xy = pixels_to_metric(calibration, xy)
    valid = np.isfinite(frames) & np.isfinite(xy).all(axis=1)
    if not include_interpolated:
        valid &= ~interpolation_mask(records).to_numpy()
    if kept_only and 'analysis_keep' in records:
        valid &= pd.to_numeric(records['analysis_keep'],errors='coerce').fillna(1).ne(0).to_numpy()
    window = max(1,int(window))
    fps = float(fps)
    for _, group in records.groupby('_filter_identity', sort=False):
        indexes = group.index.to_numpy()
        good = indexes[valid[indexes]]
        good = good[np.argsort(frames[good], kind='stable')]
        if len(good) == 0:
            continue
        duplicated = pd.Series(frames[good]).duplicated(keep=False).to_numpy()
        good = good[~duplicated]
        if len(good) == 0:
            continue
        # Manual sampling may have a regular cadence larger than one video frame.
        diffs = np.diff(frames[good])
        cadence = 1.
        if str(group['@record_type'].iloc[0]) == 'manual' and len(diffs):
            cadence = max(1., float(np.median(diffs)))
        cuts = np.flatnonzero(np.diff(frames[good]) > cadence*1.75) + 1
        for run in np.split(good, cuts):
            if len(run) < 2:
                continue
            p = xy[run].copy()
            if window > 1:
                p = pd.DataFrame(p,index=pd.to_timedelta(frames[run],unit='s')).rolling(
                    pd.Timedelta(seconds=window),center=True,min_periods=1).mean().to_numpy()
            t = frames[run]/fps if math.isfinite(fps) and fps > 0 else frames[run]
            edge_order = 2 if len(run) >= 3 else 1
            velocity = np.gradient(p, t, axis=0, edge_order=edge_order)
            speed = np.linalg.norm(velocity, axis=1)
            acceleration = np.gradient(velocity, t, axis=0, edge_order=edge_order)
            direction = np.degrees(np.arctan2(-velocity[:,1],velocity[:,0])) % 360
            direction[speed <= 1e-9] = np.nan
            curvature = np.full(len(run),np.nan)
            moving = speed > 1e-9
            curvature[moving] = np.abs(velocity[moving,0]*acceleration[moving,1]-velocity[moving,1]*acceleration[moving,0])/speed[moving]**3
            steps = np.diff(p,axis=0)
            lengths = np.linalg.norm(steps,axis=1)
            distance = float(np.linalg.norm(p[-1]-p[0]))
            length = float(lengths.sum())
            overall = float(np.degrees(np.arctan2(-(p[-1,1]-p[0,1]),p[-1,0]-p[0,0])) % 360) if distance > 1e-9 else np.nan
            turns = np.full(len(run),np.nan)
            if len(run)>2:
                incoming,outgoing = steps[:-1],steps[1:]
                cross = incoming[:,0]*outgoing[:,1]-incoming[:,1]*outgoing[:,0]
                dot = np.sum(incoming*outgoing,axis=1)
                angles = np.abs(np.degrees(np.arctan2(cross,dot)))
                angles[(lengths[:-1]<=1e-9)|(lengths[1:]<=1e-9)] = np.nan
                turns[1:-1] = angles
            values = {'@speed':speed, '@acceleration':np.linalg.norm(acceleration,axis=1),
                      '@ax':acceleration[:,0], '@ay':-acceleration[:,1],
                      '@tangential_acceleration':np.gradient(speed,t,edge_order=edge_order), '@direction':direction,
                      '@overall_direction':overall, '@displacement':distance, '@path_length':length,
                      '@tortuosity':length/distance if distance>1e-9 else np.nan,
                      '@turning_angle':turns, '@curvature':curvature,
                      '@segment_mean_speed':length/(t[-1]-t[0])}
            if len(run) < 3:
                for key in ('@acceleration','@ax','@ay','@tangential_acceleration','@curvature'):
                    values[key] = np.nan
            if not math.isfinite(fps) or fps <= 0:
                for key in ('@speed','@acceleration','@ax','@ay','@tangential_acceleration','@segment_mean_speed'):
                    values[key] = np.nan
            for field,value in values.items():
                result.loc[run,field] = value
    return result


def normalized_rules(group):
    conditions = []
    for item in group.get('conditions', []):
        if not item.get('enabled', True):
            continue
        if 'conditions' in item:
            item = normalized_rules(item)
            if not item['conditions']:
                continue
        elif item.get('operator', 'equals') not in ('is missing', 'is not missing', 'is true', 'is false'):
            values = (item.get('value'),item.get('value2')) if item.get('operator') in ('between','outside') else (item.get('value'),)
            if all(value is None or not str(value).strip() for value in values):
                continue
        conditions.append(item)
    return dict(mode=group.get('mode', 'all'), conditions=conditions)


def rule_fields(group):
    result = set()
    for item in normalized_rules(group)['conditions']:
        if not item.get('enabled',True):
            continue
        if 'conditions' in item:
            result.update(rule_fields(item))
        elif item.get('field'):
            result.add(item['field'])
    return result


def condition_mask(frame, condition):
    field,op = condition['field'],condition.get('operator','equals')
    if field not in frame:
        raise ValueError('Field is unavailable: '+str(field))
    if op not in OPERATORS:
        raise ValueError('Unsupported operator: '+str(op))
    series = frame[field]
    text = series.fillna('').astype(str)
    missing = series.isna() | text.str.strip().str.lower().isin(['','nan','none','null','<na>'])
    value = condition.get('value','')
    if op in ('is missing','is not missing'):
        return missing if op == 'is missing' else ~missing
    if op in ('is true','is false'):
        choices = ['true','yes','on','1','1.0'] if op == 'is true' else ['false','no','off','0','0.0']
        return ~missing & text.str.strip().str.lower().isin(choices)
    if op in ('contains','not contains','starts with','ends with'):
        found = (text.str.contains(str(value),regex=False) if 'contains' in op else
                 text.str.startswith(str(value)) if op == 'starts with' else text.str.endswith(str(value)))
        return ~missing & (~found if op == 'not contains' else found)
    numeric = pd.api.types.is_numeric_dtype(series) or op in ('>','>=','<','<=','between','outside')
    values = value if isinstance(value,list) else next(csv.reader([str(value)])) if op in ('in','not in') else [value]
    if numeric:
        try:
            values = [float(v) for v in values]
            if not all(math.isfinite(v) for v in values):
                raise ValueError
        except (ValueError,TypeError):
            raise ValueError(f'{field}: a numeric value is required.') from None
        tested = pd.to_numeric(series,errors='coerce')
    else:
        values = [str(v).strip() for v in values]
        tested = text
    if op in ('equals','not equals','in','not in'):
        found = tested.isin(values)
        return ~missing & (~found if op in ('not equals','not in') else found)
    if op in ('between','outside'):
        try:
            second = float(condition.get('value2',''))
            if not math.isfinite(second):
                raise ValueError
        except (ValueError,TypeError):
            raise ValueError(f'{field}: two numeric bounds are required.') from None
        first = values[0]
        if field in ('@direction','@overall_direction') and first > second:
            found = tested.ge(first) | tested.le(second)
        else:
            found = tested.between(min(first,second),max(first,second))
        return tested.notna() & (~found if op == 'outside' else found)
    return {'>':tested.gt,'>=':tested.ge,'<':tested.lt,'<=':tested.le}[op](values[0]) & tested.notna()


def evaluate_rules(frame, group):
    masks = []
    for item in normalized_rules(group)['conditions']:
        if item.get('enabled',True):
            masks.append(evaluate_rules(frame,item) if 'conditions' in item else condition_mask(frame,item))
    if not masks:
        return pd.Series(True,index=frame.index)
    result = masks[0].copy()
    for mask in masks[1:]:
        result = result | mask if group.get('mode','all') == 'any' else result & mask
    return result


@dataclass
class FilterResult:
    records: pd.DataFrame
    summary: pd.DataFrame
    total: int
    automatic_uids: frozenset = field(init=False,repr=False)
    manual_uids: frozenset = field(init=False,repr=False)
    automatic_metrics: pd.DataFrame = field(init=False,repr=False)

    def __post_init__(self):
        automatic = self.records[self.records['@record_type'].eq('annotation')]
        manual = self.records[self.records['@record_type'].eq('manual')]
        self.automatic_uids = frozenset(automatic['_filter_uid'])
        self.manual_uids = frozenset(manual['_filter_uid'])
        columns = [column for column in MOTION_FIELDS if column in automatic]
        self.automatic_metrics = automatic.set_index('_filter_uid')[columns]
        # Build the immutable lookup in the query thread, not on the first video frame.
        self.automatic_metrics.index.get_indexer(self.automatic_metrics.index[:1])


def apply_filter(records, query, *, fps, calibration=None, matrices=None, metrics=None):
    data = records.copy().reset_index(drop=True)
    fields = rule_fields(query.get('rows',{})) | rule_fields(query.get('ids',{}))
    if fields & (set(MOTION_FIELDS)|{'@max_speed','@median_speed'}):
        metrics = metrics if metrics is not None else motion_metrics(data, fps=fps, window=query.get('window',1),
            include_interpolated=query.get('include_interpolated',True), unit=query.get('unit','px'),
            calibration=calibration, matrices=matrices,kept_only=query.get('kept_only',False))
        data[list(MOTION_FIELDS)] = metrics
    source = query.get('source','Both')
    if source != 'Both':
        data = data[data['@record_type'].eq('annotation' if source == 'Annotations' else 'manual')]
    if query.get('identities') is not None:
        data = data[data['_filter_identity'].isin(query['identities'])]
    if query.get('frame') is not None:
        data = data[pd.to_numeric(data['frame'],errors='coerce').eq(query['frame'])]
    if query.get('kept_only',False) and 'analysis_keep' in data:
        data = data[pd.to_numeric(data['analysis_keep'],errors='coerce').fillna(1).ne(0)]
    total = len(data)
    matched = data[evaluate_rules(data,query.get('rows',{}))].copy()
    stats = []
    interp = interpolation_mask(matched)
    for identity,group in matched.groupby('_filter_identity',sort=False):
        frames = pd.to_numeric(group['frame'],errors='coerce')
        count = int(frames.nunique())
        interpolated = int(frames[interp.loc[group.index]].nunique())
        speeds = group.get('@speed',pd.Series(dtype=float))
        stats.append({'_filter_identity':identity,'@frames':count,'@interpolated_frames':interpolated,
                      '@interpolation_percent':100*interpolated/count if count else 0,
                      '@max_speed':speeds.max(),'@median_speed':speeds.median()})
    summary = pd.DataFrame(stats,columns=['_filter_identity',*STAT_FIELDS])
    summary = summary[evaluate_rules(summary,query.get('ids',{}))]
    matched = matched[matched['_filter_identity'].isin(summary['_filter_identity'])]
    return FilterResult(matched,summary,total)
