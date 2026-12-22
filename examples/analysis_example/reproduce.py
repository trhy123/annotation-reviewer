"""Run a reviewed trajectory export from the files beside this script (Python 3.11+)."""
import argparse
from collections import Counter
import csv
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import tempfile
from xml.sax.saxutils import escape

import numpy as np
import pandas as pd

if __package__:
    from .utils.readers import read_sqlite, _metadata_sqlite
    from .utils.preprocessing import link_breaks
else:
    from utils.readers import read_sqlite, _metadata_sqlite
    from utils.preprocessing import link_breaks


OUTPUTS = ('trajectories', 'summary', 'distances', 'paths', 'speeds', 'events')
KEYS = ['class', 'track_id']


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def measure(rows, verified):
    """Steps require consecutive valid frames of the same identity. Never span a gap."""
    unit = rows.coordinate_unit.iloc[0]
    if 'class' not in rows:
        rows['class'] = ''
    rows['class'] = rows['class'].fillna('').astype(str)
    rows = rows.sort_values([*KEYS, 'frame'], kind='stable').reset_index(drop=True)
    duplicate = rows.duplicated([*KEYS, 'frame'], keep=False)
    rows['point_valid'] &= ~duplicate
    if 'analysis_admission' not in rows:
        rows['analysis_admission'] = np.where(rows.point_valid, 'included', 'excluded')
    rows.loc[duplicate, 'analysis_admission'] = 'excluded_duplicate'
    group = rows.groupby(KEYS, sort=False, dropna=False)
    valid = rows.point_valid & group.point_valid.shift(fill_value=False)
    linked = valid & group.frame.diff().eq(1) & ~link_breaks(rows)
    if verified:
        dt = group.analysis_time_s.diff()
        linked &= dt.gt(0) & np.isfinite(dt)
        rows['dt_s'] = dt.where(linked)
    else:
        rows['dt_s'] = np.nan
        rows['analysis_time_s'] = np.nan
    if unit == 'cm_along_ruler':
        distance = group.ruler_s_cm.diff().abs()
    else:
        distance = np.hypot(group.x.diff(), group.y.diff())
    rows['distance'] = distance.where(linked)
    rows['speed'] = rows.distance / rows.dt_s
    return rows


def summary(rows):
    group = rows.groupby(KEYS, sort=False)
    result = group[['distance', 'dt_s']].sum(min_count=1)
    result.columns = ['path_length', 'valid_time_s']
    result['valid_positions'] = group.point_valid.sum()
    result['valid_steps'] = group.distance.count()
    result['mean_speed'] = result.path_length / result.valid_time_s
    result['unit'] = rows.coordinate_unit.iloc[0]
    return result.reset_index()


def pairs(rows, output, check):
    unit = rows.coordinate_unit.iloc[0]
    axes = ['ruler_s_cm'] if unit == 'cm_along_ruler' else ['x', 'y']
    with output.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['frame', 'class_a', 'id_a', 'class_b', 'id_b', 'distance', 'unit'])
        for frame, block in rows[rows.point_valid].groupby('frame'):
            check()
            points = block[KEYS + axes].itertuples(index=False, name=None)
            for a, b in combinations(points, 2):
                writer.writerow([frame, *a[:2], *b[:2], math.dist(a[2:], b[2:]), unit])


def plot(rows, destination, speed=False):
    """Portable SVG. Preserve the aspect ratio of planar coordinates."""
    unit = rows.coordinate_unit.iloc[0]
    one = unit == 'cm_along_ruler'
    x, y = ('frame', 'speed') if speed else (('frame', 'ruler_s_cm') if one else ('x', 'y'))
    u = 'cm' if one else 'px' if unit == 'pixel' else 'cm'
    xlabel = 'Source frame' if x == 'frame' else f'X ({u})'
    ylabel = f'Speed ({u}/s)' if speed else f'Ruler ({u})' if one else f'Y ({u})'
    data = rows.loc[rows.point_valid & rows[y].notna()]
    if data.empty:
        return False
    lo, hi = data[[x, y]].min().to_numpy(float), data[[x, y]].max().to_numpy(float)
    centre = (hi + lo) / 2
    span = np.where(hi > lo, hi - lo, 1.) * 1.06
    size = np.array([700., 430.])
    scale = size / span
    if x != 'frame':
        scale[:] = scale.min()
    else:
        scale[1] *= -1
    origin = np.array([90., 32.]) + size/2
    palette = ['#18629c', '#ae3659', '#007b69', '#934f00', '#674a99', '#486172']
    groups = data.groupby(KEYS, sort=False)
    height = max(550, 80 + groups.ngroups * 22)
    with destination.open('w', encoding='utf-8', newline='\n') as f:
        def put(line):
            print(line, file=f)
        put(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1060 {height}" font-family="sans-serif" font-size="14" fill="#233446">')
        put('<rect width="100%" height="100%" fill="white"/>')
        for frac in np.linspace(-.5, .5, 6):
            a, b = origin + size * frac
            vx, vy = centre + size * frac / scale
            put(f'<path d="M{a} 32v430 M90 {b}h700" stroke="#dde4e9"/>')
            put(f'<text x="{a}" y="485" text-anchor="middle">{vx:.5g}</text>')
            put(f'<text x="81" y="{b+5}" text-anchor="end">{vy:.5g}</text>')
        put(f'<text x="440" y="519" text-anchor="middle">{xlabel}</text>')
        put(f'<text transform="translate(16 246) rotate(-90)" text-anchor="middle">{ylabel}</text>')
        for i, ((kind, tid), group) in enumerate(groups):
            colour = palette[i % len(palette)]
            put(f'<text x="818" y="{53+22*i}" fill="{colour}">{escape(str(kind))} · {escape(str(tid))}</text>')
            xy = (group[[x, y]].to_numpy(float) - centre) * scale + origin
            links = group.distance.notna() & group.frame.diff().eq(1)
            path = ' '.join(f'{"L" if link else "M"}{a:.4f},{b:.4f}'
                            for (a,b), link in zip(xy, links))
            put(f'<path fill="none" stroke="{colour}" stroke-width="1.6" stroke-linejoin="round" d="{path}"/>')
            for a,b in xy[~(links | links.shift(-1, fill_value=False)).to_numpy(bool)]:
                put(f'<circle cx="{a:.4f}" cy="{b:.4f}" r="1.25" fill="{colour}"/>')
        put('</svg>')
    return True


AUDIT_FIELDS = ['frame', 'class', 'track_id', 'x', 'y', 'w', 'h', 'analysis_keep', 'pose_json']


def annotation_key(row):
    f, label, tid, x, y, w, h, keep, *pose = row
    identity = None if pd.isna(tid) else str(tid)
    if identity and identity.endswith('.0') and identity[:-2].lstrip('-').isdigit():
        identity = identity[:-2]
    key = [int(f), '' if pd.isna(label) else str(label), identity]
    key += [None if pd.isna(v) else float(v) or 0.0 for v in (x, y, w, h)]
    key.append(1 if pd.isna(keep) or keep == '' else int(float(keep)))
    if pose and isinstance(pose[0], str) and pose[0]:
        key.append(pose[0])
    return json.dumps(key, allow_nan=False, separators=(',', ':'))


def annotation_counts(frame):
    """Use lossless float representations and keep duplicate annotations."""
    rows = frame.reindex(columns=AUDIT_FIELDS).itertuples(index=False, name=None)
    return Counter(map(annotation_key, rows))


def state_digest(state):
    h = hashlib.sha256()
    for key in sorted(state):
        if state[key]:
            h.update(f'{state[key]}:{key}\n'.encode())
    return h.hexdigest()


def write_boxes(path, state):
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(AUDIT_FIELDS)
        for key in sorted(state.elements()):
            row = json.loads(key)
            writer.writerow(row + ['']*(len(AUDIT_FIELDS)-len(row)))


def write_diff(path, missing, extra, applied):
    # Last recorded change is a lead for investigation, not proof of causation.
    differences = []
    touched = {}
    for side, counts in [('reviewed_only', missing), ('replay_only', extra)]:
        for key, count in sorted(counts.items()):
            row = json.loads(key)
            touched[row[0], row[2]] = None
            differences.append((side, count, row))
    if differences:
        for step, patch in reversed(applied):
            for name in ('remove', 'add'):
                for key in patch[name]:
                    row = json.loads(key)
                    pos = row[0], row[2]
                    if pos in touched and touched[pos] is None:
                        touched[pos] = step, patch['operation']
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['side', 'count', 'last_source_step', 'operation', *AUDIT_FIELDS])
        for side, count, row in differences:
            writer.writerow([side, count, *(touched[row[0], row[2]] or ('', '')), *row, *(['']*(len(AUDIT_FIELDS)-len(row)))])


def apply_delta(state, step):
    """Version 1 of the portable box command. Check the entire precondition first."""
    if not isinstance(step.get('operation'), str) or (step.get('skip') and not isinstance(step['skip'], str)):
        raise ValueError('Invalid replay step.')
    if step.get('skip') or step['operation'] == 'baseline':
        return step.get('skip')
    remove, add = step['remove'], step['add']
    if any(type(n) is not int or n <= 0 for part in (remove, add) for n in part.values()):
        raise ValueError('Invalid box multiplicity.')
    if any(state[key] < n for key, n in remove.items()):
        return 'missing_predecessor'
    state.subtract(remove)
    state.update(add)
    return None


def starting_boxes(audit, config, baseline=None):
    if audit.get('command_format', 'annotation-box-delta/1') != 'annotation-box-delta/1':
        raise ValueError('Unsupported replay commands.')
    state = Counter(audit['start'])
    if baseline is not None:
        frame, _ = _metadata_sqlite(baseline)
        mask = pd.Series(False, index=frame.index)
        for start, end in config['ranges']:
            mask |= frame.frame.between(start, end)
        if config['classes']:
            mask &= frame['class'].isin(config['classes'])
        if config['track_ids']:
            mask &= frame.track_id.astype(str).str.replace(r'^(-?\d+)\.0+$', r'\1', regex=True).isin(config['track_ids'])
        initial = annotation_counts(frame.loc[mask])
        if initial != state or not audit['steps']:
            raise ValueError('The supplied starting annotations do not match the recorded baseline.')
        state = initial
    return state


def replay(root, output, check, checkpoint=None, baseline=None):
    audit = json.loads((root / 'inputs/history.json').read_text(encoding='utf-8'))
    config = json.loads((root / 'analysis_config.json').read_text(encoding='utf-8'))
    state = starting_boxes(audit, config, baseline)
    report = {k: v for k, v in audit.items() if k not in ('start', 'steps')}
    report.update(applied=0, skipped=[], matches_reviewed=None, steps=len(audit['steps']))
    policies = Counter(f"{s['interpolation']}:{s['policy_basis']}" for s in audit['steps'] if 'interpolation' in s)
    if policies:
        report['interpolation_rules'] = dict(policies)
    applied = []
    for index, step in enumerate(audit['steps'], 1):
        check()
        source_step = index + audit.get('prior_history', 0)
        if checkpoint and index == 1 and not source_step <= checkpoint[0] < source_step + len(audit['steps']):
            raise ValueError('Save number is outside the available history.')
        reason = step.get('skip')
        if step['operation'] == 'baseline':
            report['first_save'] = source_step
            if checkpoint and checkpoint[0] == source_step:
                write_boxes(checkpoint[1], state)
            continue
        if not reason:
            reason = apply_delta(state, step)
            if not reason:
                report['applied'] += 1
                applied.append((source_step, step))
        if reason:
            report['skipped'].append(dict(step=index, source_step=source_step, operation=step['operation'], reason=reason))
        if checkpoint and checkpoint[0] == source_step:
            if report['skipped']:
                raise ValueError('Cannot reconstruct a save after a failed change.')
            write_boxes(checkpoint[1], state)
    reasons = Counter(s['reason'] for s in report['skipped'])
    report['skip_reasons'] = dict(reasons)
    report['failed_steps'] = sum(v for k, v in reasons.items() if k not in ('no_change_in_scope', 'outside_scope', 'final_metadata_used'))
    incomplete = any(report.get(key) for key in ('prior_history', 'manual_snapshots', 'camera_snapshots',
                                                'failed_steps', 'journal_gap')) or reasons['final_metadata_used']
    report['coverage'] = 'partial' if incomplete else 'recorded_steps'
    if report.get('update_count_differences') and not incomplete:
        report['coverage'] = 'recorded_steps_with_warnings'
    if audit.get('unavailable'):
        report['coverage'] = 'unavailable'
    if not audit.get('unavailable'):
        expected = annotation_counts(_metadata_sqlite(root / 'inputs/reviewed.sqlite')[0])
        missing, extra = expected-state, state-expected
        report.update(matches_reviewed=not (missing or extra), missing=sum(missing.values()), extra=sum(extra.values()))
        if 'saved_digest' in audit:
            report['matches_saved'] = state_digest(state) == audit['saved_digest']
        write_boxes(output / 'replayed_boxes.csv', state)
        write_diff(output / 'replay_differences.csv', missing, extra, applied)
    (output / 'replay_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8', newline='\n')
    return dict(applied=report['applied'], skipped=len(report['skipped']), coverage=report['coverage'],
                matches_reviewed=report['matches_reviewed'], unavailable=report.get('unavailable'),
                **{key: report[key] for key in ('failed_steps', 'missing', 'extra', 'matches_saved', 'first_save', 'transactions') if key in report})


def run(root, output, check=lambda: None, checkpoint=None, baseline=None):
    config = json.loads((root / 'analysis_config.json').read_text(encoding='utf-8'))
    if checkpoint and config['mode'] != 'saves':
        raise ValueError('--save-step requires a saved changes package.')
    if config['schema'] != 1 or config['mode'] not in ('reviewed', 'history', 'saves'):
        raise ValueError('Unsupported workflow format or replay mode.')
    enabled = set(config['outputs'])
    if not enabled or enabled.difference(OUTPUTS):
        raise ValueError('Check the selected outputs in analysis_config.json.')
    check()
    rate = config.get('confirmed_fps')
    proof = config.get('time_evidence', '').strip()
    if rate is not None and not proof:
        raise ValueError('A confirmed frame rate requires timing evidence.')
    points = read_sqlite(root / 'inputs/reviewed.sqlite', include_extrapolated=config['include_extrapolated'],
                         assume_cfr=rate is not None, fps=rate, time_evidence=proof or None)
    verified = bool(points.attrs['time_available'] and points.attrs['time_verified'])
    meta = points.attrs['metadata']
    contract = meta.get('metric_coordinate_contract') or {}
    rows = measure(points, verified)
    check()
    output.mkdir()
    report = dict(unit=str(rows.coordinate_unit.iloc[0]), rows=len(rows), valid=int(rows.point_valid.sum()),
                  time_verified=verified, time_basis=points.attrs['time_basis'], skipped=[],
                  scale_status=contract.get('scale_status'), camera_solution=contract.get('camera_solution_status'))
    report['admission_counts'] = rows.analysis_admission.value_counts().sort_index().to_dict()
    if 'metric_status' in rows:
        report['metric_status_counts'] = rows.metric_status.fillna('unknown').value_counts().sort_index().to_dict()
    report['camera_origin'] = config.get('camera_origin', 'none')
    report['time_diagnostics'] = meta.get('analysis_timeline', {}).get('time_diagnostics', {})
    report['warnings'] = []
    if not report['valid']:
        report['warnings'].append('no_valid_positions')
    if not verified:
        report['warnings'].append('unverified_experiment_time')
    if report['unit'] == 'pixel' and report['scale_status'] in (None, 'available'):
        report['scale_status'] = 'pixel_only'
    if config['mode'] in ('history', 'saves'):
        report['history'] = replay(root, output, check, checkpoint, baseline)
        if checkpoint and not checkpoint[1].is_file():
            raise ValueError('No save transitions available.')
    elif baseline is not None:
        raise ValueError('Use a package with recorded changes.')
    if 'trajectories' in enabled:
        cols = ['frame', *KEYS, 'x_raw', 'y_raw', 'registered_x_px', 'registered_y_px', 'x', 'y',
                'ruler_s_cm', 'coordinate_unit', 'metric_status', 'camera_frame_status', 'point_valid',
                'analysis_admission', 'analysis_time_s', 'distance', 'dt_s', 'speed']
        rows[[c for c in cols if c in rows]].to_csv(output / 'trajectories.csv', index=False)
    if 'summary' in enabled:
        summary(rows).to_csv(output / 'individual_summary.csv', index=False)
    if 'distances' in enabled:
        pairs(rows, output / 'pairwise_distances.csv', check)
    if 'events' in enabled:
        (output / 'events.json').write_text(json.dumps(meta.get('info_events', []), indent=2, ensure_ascii=False), encoding='utf-8', newline='\n')
    for key in ('paths', 'speeds'):
        check()
        if key in enabled and not plot(rows, output / f'{key}.svg', speed=key == 'speeds'):
            report['skipped'].append(key)
    replay_info = report.get('history', {})
    report['positions'] = ('unavailable' if not report['valid'] else
                           'partial' if report['valid'] < report['rows'] else 'valid')
    report['replay_status'] = ('not_requested' if not replay_info else
                               'unavailable' if replay_info['unavailable'] else
                               'mismatch' if not replay_info['matches_reviewed'] else
                               'partial' if replay_info['coverage'] == 'partial' else
                               'matched_with_warnings' if replay_info['coverage'].endswith('warnings') else 'matched')
    (output / 'quality.json').write_text(json.dumps(report, indent=2), encoding='utf-8', newline='\n')
    return report


def verify(root, output, manifest):
    reference = root / 'reference_results'
    if not manifest['reference']:
        raise ValueError('This package has no reference results.')
    if sorted(p.name for p in output.iterdir()) != sorted(manifest['reference']):
        raise ValueError('Output list differs from reference.')
    for name, expected in manifest['reference'].items():
        a, b = reference / name, output / name
        if digest(a) != expected:
            raise ValueError(f'Reference changed: {name}')
        if digest(b) != expected:
            if a.suffix != '.csv' or name.startswith('replay'):
                raise ValueError(f'Output differs: {name}')
            def table(path):
                return pd.read_csv(path, dtype={'track_id':str,'id_a':str,'id_b':str,'class':str})
            pd.testing.assert_frame_equal(table(a), table(b), check_dtype=False, rtol=1e-9, atol=1e-10)
        print('Reference PASS', name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', action='store_true', help='Compare with the original export.')
    parser.add_argument('--save-step', type=int, help='Also export annotation boxes at this saved transaction.')
    parser.add_argument('--apply-to', type=Path, help='Read a matching baseline SQLite and replay the recorded changes.')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    if args.verify:
        for name, expected in manifest['inputs'].items():
            if digest(root / name) != expected:
                raise ValueError(f'Input changed: {name}')
    with tempfile.TemporaryDirectory(dir=root) as temp:
        out = Path(temp) / 'output'
        checkpoint = None
        if args.save_step is not None:
            checkpoint = (args.save_step, Path(temp) / f'save_{args.save_step}.csv')
        report = run(root, out, checkpoint=checkpoint, baseline=args.apply_to)
        if args.verify:
            verify(root, out, manifest)
            print('Reference verification passed. Replay status is reported separately.')
        if 'history' in report:
            status = report['history']
            print('Replay coverage:', status['coverage'], '| Matches reviewed annotations:', status['matches_reviewed'])
        if checkpoint:
            checkpoint[1].rename(out / checkpoint[1].name)
        result = root / 'results'
        index = 1
        while result.exists():
            index += 1
            result = root / f'results_{index}'
        out.rename(result)
        for warning in report['warnings']:
            print('WARNING:', warning)
        print(result, report)
        if args.verify and not report['valid']:
            raise SystemExit('No positions admitted. Check the exclusions in quality.json.')


if __name__ == '__main__':
    main()
