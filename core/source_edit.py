"""Transfer reviewed data through validated, order-preserving picture maps."""
from concurrent.futures import CancelledError
from copy import deepcopy
import sqlite3

import numpy as np

from core.annotation_store import COMPACT_COLUMNS, ResultStore, load_annotations
from core.markers import analysis_boundary, analysis_boundary_key, analysis_intervals, default_marker_types
from media.analysis_clock import analysis_window, experiment_seconds, resolve_analysis_timeline, source_video_fingerprint


def _runs(old_frames):
    runs = []
    for dest,old in enumerate(old_frames,1):
        if old is None:
            continue
        if runs and old==runs[-1][1]+1 and dest-old==runs[-1][2]:
            runs[-1][1] = old
        else:
            runs.append([old,old,dest-old])
    return runs


def _camera(camera,mapping,runs):
    from core.camera_geometry import interpolate_camera_points
    camera = deepcopy(camera)
    camera.pop('resolved_motion',None)
    camera.pop('review',None)
    original = {int(k):v for k,v in camera.get('keyframes',{}).items()}
    keys = {str(mapping[f]):v for f,v in original.items() if f in mapping}
    if original and mapping:
        for f in {f for a,b,_ in runs for f in (a,b)}-original.keys():
            values = []
            for i in range(max(map(len,original.values()))):
                samples = sorted((k,v[i]) for k,v in original.items() if len(v)>i and v[i] is not None)
                if samples:
                    times,points = zip(*samples)
                    values.append(interpolate_camera_points([f],times,points,floating=True)[0].tolist())
                else:
                    values.append(None)
            keys[str(mapping[f])] = values
    camera['keyframes'] = keys
    if not keys:
        camera['enabled'] = False
    if 'geometry_reference_frame' in camera:
        camera['geometry_reference_frame'] = mapping.get(camera['geometry_reference_frame'],min(map(int,keys),default=1))
    return camera


def _crop_project(rows,meta,edit,cancel=None):
    """Change the pixel origin. Preserve partially visible targets, including off-image nodes."""
    from core.pose import decode,encode
    x,y,width,height = edit.get('crop',(0,0,0,0))
    visible = edit.get('visible') or [edit['crop']]
    keep = np.zeros(len(rows),dtype=bool)
    for left,top,w,h in visible:
        keep |= ((rows.x+rows.w/2>left)&(rows.x-rows.w/2<left+w)&
                 (rows.y+rows.h/2>top)&(rows.y-rows.h/2<top+h)).to_numpy(dtype=bool)
    for col,offset in (('x',x),('x1',x),('x2',x),('y',y),('y1',y),('y2',y)):
        if col in rows:
            rows[col] -= offset
    if 'pose_json' in rows:
        poses = []
        for i,value in enumerate(rows.pose_json):
            if i % 256 == 0 and cancel and cancel():
                raise CancelledError()
            pose = decode(value)
            if not pose:
                poses.append(value)
                continue
            for p in pose['nodes'].values():
                if p.get('x') is not None and p.get('y') is not None:
                    if not keep[i]:
                        keep[i] = any(l<=p['x']<l+w and t<=p['y']<t+h for l,t,w,h in visible)
                    p['x'] -= x
                    p['y'] -= y
            poses.append(encode(pose))
        rows['pose_json'] = poses
    edit['removed_instances'] = int((~keep).sum())
    rows = rows.loc[keep].copy()
    for name in ('bee','hornet'):
        if name+'_count' in rows:
            rows[name+'_count'] = rows['class'].eq(name).groupby(rows.frame).transform('sum')

    if not edit.get('crop'):
        return rows

    def shift(p):
        return [p[0]-x,p[1]-y] if p is not None else None

    info = meta['info_points']
    for obj in (meta,info):
        for prefix in ('hive','nest'):
            for axis,offset in (('x',x),('y',y)):
                k = f'{prefix}_{axis}_px'
                if obj.get(k) is not None:
                    obj[k] -= offset
    for marker in info['markers'].values():
        if isinstance(marker,dict):
            if 'x' in marker and 'y' in marker:
                marker['x'],marker['y'] = shift([marker['x'],marker['y']])
            if 'points' in marker:
                marker['points'] = list(map(shift,marker['points']))
            if 'direction_px' in marker:
                marker['direction_px'] = shift(marker['direction_px'])
    camera = meta.get('camera_anchor_keyframes',{})
    for f,points in camera.get('keyframes',{}).items():
        camera['keyframes'][f] = list(map(shift,points))
    scale = meta.get('scale_calibration')
    if isinstance(scale,dict):
        if scale.get('type','uniform') not in ('uniform','local_field','ruler_1d','projective_1d'):
            raise ValueError('Crop requires recalibration for this scale model. Export video only.')
        def shift_scale(obj):
            if isinstance(obj,list):
                for item in obj:
                    shift_scale(item)
            elif isinstance(obj,dict):
                for k,v in obj.items():
                    if v is None:
                        continue
                    if k in ('points','raw_click_points','measurement_roi_px'):
                        obj[k] = list(map(shift,v))
                    elif k in ('source_px','origin_px','cross_scale_reference_px'):
                        obj[k] = shift(v)
                    else:
                        shift_scale(v)
        shift_scale(scale)
    roi = meta.get('inference_roi')
    if roi:
        roi['video'].update(width=width,height=height)
        for shape in roi['shapes']:
            if 'points' in shape:
                shape['points'] = list(map(shift,shape['points']))
            else:
                shape['center'] = shift(shape['center'])
    return rows


def migrate_project(project,dest,video,edit,*,cancel=None):
    try:
        rows,src = load_annotations(project,cancelled=cancel)
    except (InterruptedError,sqlite3.OperationalError) as exc:
        if cancel and cancel():
            raise CancelledError() from exc
        raise
    if cancel and cancel():
        raise CancelledError()
    previous = src.get('info_video') or src.get('video_info') or {}
    clock = resolve_analysis_timeline(src)
    expected = clock.get('video_sample_sha256') or (src.get('inference_roi') or {}).get('video',{}).get('video_sample_sha256')
    if not expected:
        path = previous.get('video_path') or src.get('video')
        if not path:
            raise ValueError('No source identity for annotation transfer.')
        expected = source_video_fingerprint(path)
    if expected!=edit['sources'][0]['fingerprint']:
        raise ValueError('Annotations belong to a different source.')
    old = edit['old_frames']
    mapping = {f:i for i,f in enumerate(old,1) if f is not None}
    runs = _runs(old)
    n = len(edit['source_edges_us'])-1
    if clock.get('decoded_picture_count',n)!=n or not rows['frame'].between(1,n).all():
        raise ValueError('Project and source frame domains disagree.')

    def ranges(start,end):
        return [(max(a,start)+d,min(b,end)+d) for a,b,d in runs if a<=end and b>=start]

    def relocate(obj):
        if isinstance(obj,list):
            for item in obj:
                relocate(item)
        if isinstance(obj,dict):
            for key,value in list(obj.items()):
                if key in ('frame','reference_frame','placement_frame','created_frame','last_edited_frame',
                           'hive_reference_frame','capture_frame','source_observation_frame') and type(value) is int:
                    obj[key] = mapping.get(value)
                    if value not in mapping:
                        edit['warnings'].append(f'Reference outside retained ranges: {key} {value}')
                else:
                    relocate(value)

    rows = rows[rows.frame.isin(mapping)].drop(columns=[*COMPACT_COLUMNS,'_review_uid',
        'raw_det_index','source_annotation_path'],errors='ignore').copy()
    rows['frame'] = rows.frame.map(mapping).astype(int)
    for a,b,d in runs:
        rows.loc[rows.frame==a+d,'repair_no_link_before'] = 1
        rows.loc[rows.frame==b+d,'repair_no_link_after'] = 1
    meta = {k:deepcopy(src[k]) for k in ('track_labels','pose_profiles','event_types','postprocess_config',
        'scale_px_per_cm','hive_x_px','hive_y_px','nest_x_px','nest_y_px','bout_id','trial_id') if k in src}
    meta['info_events'] = [dict(e,start=a,end=b) for e in src.get('info_events') or []
                           for a,b in ranges(e['start'],e['end'])]
    for key in ('manual_binding_ignored_ranges','manual_binding_manual_only_ranges'):
        meta[key] = {}
        for name,intervals in (src.get(key) or {}).items():
            kept = [list(span) for a,b in intervals for span in ranges(a,b)]
            if kept:
                meta[key][name] = kept
    info = meta['info_points'] = deepcopy(src.get('info_points') or {})
    info.pop('trk_video_reference',None)
    info['capture_frame'] = src.get('capture_frame') or info.get('capture_frame') or previous.get('capture_frame')
    relocate(info)
    meta['capture_frame'] = info['capture_frame']
    markers = info.setdefault('markers',{})
    types = info.get('marker_types') or default_marker_types()
    bounds = analysis_window(src)
    intervals = analysis_intervals(info,types,bounds.get('analysis_start_frame'),bounds.get('analysis_end_frame'),n)
    intervals = sorted(set(span for a,b in intervals for span in ranges(a,b)))
    for definition in types:
        k = definition['key']
        if definition['kind']=='frame' and type(markers.get(k)) is int:
            if analysis_boundary(k) or markers[k] not in mapping:
                markers.pop(k)
            else:
                markers[k] = mapping[markers[k]]
    info['marker_types'] = [t for t in types if not (analysis_boundary(t['key']) and analysis_boundary(t['key'])[1]>1)]
    for side,index in [('start',0),('end',1)]:
        k = analysis_boundary_key(side,1)
        meta[k] = info[k] = intervals[0][index] if intervals else None
        for j,span in enumerate(intervals[1:],2):
            k = analysis_boundary_key(side,j)
            markers[k] = span[index]
            info['marker_types'].append(dict(key=k,kind='frame',name='',enabled=True,tip='',style={}))
    if not intervals:
        for t in info['marker_types']:
            if analysis_boundary(t['key']):
                t['enabled'] = False
        edit['warnings'].append('No analysis range retained.')
    scale = deepcopy(src.get('scale_calibration') or previous.get('scale_calibration'))
    relocate(scale)
    meta['scale_calibration'] = scale
    if src.get('camera_anchor_keyframes'):
        meta['camera_anchor_keyframes'] = _camera(src['camera_anchor_keyframes'],mapping,runs)
    roi = deepcopy(src.get('inference_roi'))
    if roi:
        roi['video'].update(name=video.name,video_sample_sha256=edit['fingerprint'])
        for shape in roi['shapes']:
            if keys := shape.get('motion'):
                # Preserve segment endpoints, including new boundaries inside a move.
                data = np.array(keys)
                frames = sorted({k[0] for k in keys if k[0] in mapping}|{f for a,b,_ in runs for f in (a,b)})
                shape['motion'] = [[mapping[f],edit['playback_edges_us'][mapping[f]-1]/1e6,
                    *[float(np.interp(f,data[:,0],col)) for col in data.T[2:]]] for f in frames]
        if None in old:
            roi['enabled'] = False
            edit['warnings'].append('Check ROI before applying it to replacement footage.')
        meta['inference_roi'] = roi
    if edit.get('crop') or edit.get('masked'):
        rows = _crop_project(rows,meta,edit,cancel)
    for col,op in [('is_first_frame','min'),('is_last_frame','max')]:
        rows[col] = rows.frame==rows.groupby('track_id').frame.transform(op)
    edges = edit['playback_edges_us']
    w,h = edit['size']
    policy = dict(mode='unknown',source='source_edit')
    if None not in old and clock['experiment_time']['mode']!='unknown':
        clock.update(pts_us=edit['source_edges_us'][:-1],decoded_picture_count=n)
        _,t = experiment_seconds(clock,old)
        if np.isfinite(t).all():
            policy.update(mode='mapped',experiment_us=np.rint((t-t[0])*1e6).astype(int).tolist(),
                          source_offset_us=round(float(t[0])*1e6))
            if clock.get('experiment_verified'):
                policy['evidence'] = 'Inherited source experiment clock and verified picture map'
    if policy['mode']=='unknown':
        edit['warnings'].append('Experiment time requires independent confirmation.')
    timeline = dict(pts_us=edges[:-1],end_us=edges[-1],decoded_picture_count=len(old),
                    width=w,height=h,video_sample_sha256=edit['fingerprint'],
                    timestamp_source='pts',experiment_time=policy)
    video_info = dict(video_path=str(video),video_name=video.stem,total_frames=len(old),
                      width=w,height=h,fps=len(old)*1e6/edges[-1],geometry_timeline=timeline,
                      scale_calibration=scale,scale_px_per_cm=meta.get('scale_px_per_cm'))
    meta.update(video=str(video),info_video=video_info,geometry_timeline=timeline,state='complete',
                has_reviewed=True,source_edit=dict(map_file=video.name+'.frames.json',warnings=edit['warnings']))
    if edit['operation']=='align':
        meta['source_edit'] = dict(operation='align',source=edit['sources'][0],
                                   frame_offset=edit['offset'],warnings=edit['warnings'])
    resolve_analysis_timeline(meta)
    if cancel and cancel():
        raise CancelledError()
    with ResultStore(dest,exclusive=True,finalize=True) as store:
        if cancel:
            store.db.set_progress_handler(lambda:int(cancel()),10000)
        try:
            store.save(rows,metadata_values=meta,kind='source_edit')
        except sqlite3.OperationalError as exc:
            if cancel and cancel():
                raise CancelledError() from exc
            raise
        finally:
            if cancel:
                store.db.set_progress_handler(None,0)
