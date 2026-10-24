"""Read-only proposals for reconnecting fragments and correcting result identities."""
import bisect
import math

import numpy as np
import pandas as pd
from core.reviewer_core import bool_keep_mask, contiguous_ranges


def _rows(df):
    rows = df.copy()
    rows = rows[bool_keep_mask(rows)]
    if '_review_keep' in rows:
        rows = rows[rows['_review_keep'].fillna(False).astype(bool)]
    for name in ('frame', 'track_id', 'x', 'y', 'w', 'h'):
        rows[name] = pd.to_numeric(rows[name], errors='coerce')
    rows = rows.dropna(subset=['frame', 'track_id', 'x', 'y', 'w', 'h'])
    rows = rows[np.isfinite(rows[['frame','track_id','x','y','w','h']]).all(axis=1)]
    return rows.sort_values(['track_id','frame'], kind='stable')


def merge_fragment_candidates(df, seed, *, direction, max_gap=5,
                              distance=.4, overlap=5, cancelled=lambda: False):
    if direction not in ('forward','backward'):
        raise ValueError('Choose Forward or Backward before searching.')
    start_frame = int(seed['frame'])
    root_id = int(seed['track_id'])
    rows = _rows(df)
    segments = []
    continuation = []
    for tid, group in rows.groupby('track_id', sort=False):
        for _, part in group.groupby(group['frame'].diff().gt(1).cumsum(), sort=False):
            if int(tid)==root_id and part['frame'].iloc[0]<=start_frame<=part['frame'].iloc[-1]:
                continuation.append(len(segments))
                part = part[part['frame'].ge(start_frame) if direction=='forward' else part['frame'].le(start_frame)]
            first, last = part.iloc[0], part.iloc[-1]
            segments.append(dict(id=int(tid), start=int(first['frame']), end=int(last['frame']),
                first=np.array([first['x'],first['y']]), last=np.array([last['x'],last['y']]),
                first_diagonal=math.hypot(first['w'],first['h']), last_diagonal=math.hypot(last['w'],last['h']),
                cls=str(first.get('class','')).strip().lower()))
    xy=np.array([float(seed['x']),float(seed['y'])])
    segments.append(dict(id=root_id,start=start_frame,end=start_frame,first=xy,last=xy,
                         first_diagonal=math.hypot(seed['w'],seed['h']), last_diagonal=math.hypot(seed['w'],seed['h']),
                         cls=str(seed.get('class','')).strip().lower()))
    by_start = sorted(range(len(segments)), key=lambda i:segments[i]['start'])
    by_end = sorted(range(len(segments)), key=lambda i:segments[i]['end'])
    starts = [segments[i]['start'] for i in by_start]
    ends = [segments[i]['end'] for i in by_end]
    index = len(segments)-1
    seen = {index}
    found = []
    while True:
        if cancelled():
            raise InterruptedError('Candidate search cancelled.')
        origin = segments[index]
        before = direction == 'backward'
        neighbors = (by_end[bisect.bisect_left(ends,origin['start']-max_gap-1):bisect.bisect_right(ends,origin['start']+overlap)]
                     if before else by_start[bisect.bisect_left(starts,origin['end']-overlap):bisect.bisect_right(starts,origin['end']+max_gap+1)])
        choices = []
        for neighbor in neighbors:
            if neighbor in seen or neighbor in continuation:continue
            candidate = segments[neighbor]
            if candidate['cls'] != origin['cls']:
                continue
            if (candidate['start'] >= origin['start'] if before else candidate['end'] <= origin['end']):
                continue
            if (candidate['start'] > start_frame if before else candidate['end'] < start_frame):
                continue
            gap = origin['start']-candidate['end']-1 if before else candidate['start']-origin['end']-1
            if gap < -overlap or gap > max_gap:
                continue
            delta = origin['first']-candidate['last'] if before else origin['last']-candidate['first']
            separation = float(np.linalg.norm(delta))
            diagonal = ((origin['first_diagonal']+candidate['last_diagonal']) if before
                        else (origin['last_diagonal']+candidate['first_diagonal']))/2
            normalized = separation/max(diagonal,1e-9)
            if normalized > distance:
                continue
            score = normalized/max(distance,1e-9)+max(gap,0)/max(max_gap,1)
            record = dict(id=candidate['id'],start=candidate['start'],end=candidate['end'],
                gap=gap,distance=normalized,from_id=origin['id'],score=score,branch=False)
            choices.append((neighbor,record))
        # A later fragment reachable through an earlier one is a continuation,
        # not a competing branch at this junction.
        immediate=[]
        for neighbor,record in choices:
            candidate=segments[neighbor]
            preceded=False
            for earlier,_ in choices:
                previous=segments[earlier]
                gap=previous['start']-candidate['end']-1 if before else candidate['start']-previous['end']-1
                if not 0<=gap<=max_gap:continue
                delta=previous['first']-candidate['last'] if before else previous['last']-candidate['first']
                diagonal=((previous['first_diagonal']+candidate['last_diagonal']) if before
                          else (previous['last_diagonal']+candidate['first_diagonal']))/2
                if np.linalg.norm(delta)<=distance*max(diagonal,1e-9):preceded=True;break
            if not preceded:immediate.append((neighbor,record))
        choices=immediate
        if not choices:
            # Follow the measured remainder of the selected segment before looking
            # for its successor; never jump to a disconnected occurrence of its ID.
            remaining = next((i for i in continuation if i not in seen),None)
            if remaining is None:break
            index=remaining;seen.add(index);continuation=[];continue
        choices.sort(key=lambda pair:(pair[1]['score'],pair[1]['start'],pair[1]['id']))
        if len(choices)>1:
            for _,record in choices:record['branch']=True
            found.extend(record for _,record in choices)
            break
        index,record=choices[0];seen.add(index);continuation=[]
        if record['id']!=root_id:found.append(record)
    return found


def reference_fragment_candidates(df, seed, *, direction, ranges=None, continuous=False):
    root=int(seed['track_id']);frame=int(seed['frame'])
    rows=_rows(df[df['track_id'].eq(root)])
    if continuous:
        bounds=next(((a,b) for a,b in contiguous_ranges(rows['frame']) if a<=frame<=b),None)
        if bounds is None:return []
        rows=rows[rows['frame'].between(*bounds)]
    if ranges is not None:
        keep=np.zeros(len(rows),dtype=bool)
        for a,b in ranges:keep|=rows['frame'].between(a,b).to_numpy()
        rows=rows[keep]
    rows=rows[rows['frame'].ge(frame) if direction=='forward' else rows['frame'].le(frame)]
    return [dict(id=root,start=a,end=b,gap=0,distance=0.,iou=1.,from_id=root,score=0.,
                 branch=False,duplicate=not continuous,reference=True) for a,b in contiguous_ranges(rows['frame'])]


def duplicate_box_candidates(df, seed, *, ranges, distance=.4, min_iou=.3, offset=(0.,0.),
                             area=None, direction=None, same_class=True, cancelled=lambda:False):
    """Compare observed boxes at the same frame; never infer or delete detections."""
    frames=pd.to_numeric(df['frame'],errors='coerce')
    mask=np.zeros(len(df),dtype=bool)
    for start,end in ranges:mask|=frames.between(start,end).to_numpy()
    if direction is not None:
        mask &= (frames.ge(seed['frame']) if direction=='forward' else frames.le(seed['frame'])).to_numpy()
    rows=_rows(df.loc[mask])
    rows=rows[rows['w'].gt(0)&rows['h'].gt(0)]
    rows['_class']=rows.get('class',pd.Series('',index=rows.index)).astype(str).str.strip().str.casefold()
    root=int(seed['track_id'])
    reference=rows[rows['track_id'].eq(root)][['frame','_class','x','y','w','h']]
    others=rows[rows['track_id'].ne(root)]
    matched=[]
    for start in range(0,len(others),50000):
        if cancelled():raise InterruptedError('Duplicate search cancelled.')
        pairs=others.iloc[start:start+50000].merge(reference,on=['frame','_class'] if same_class else ['frame'],suffixes=('','_ref'))
        if pairs.empty:continue
        dx=(pairs['x']-pairs['x_ref']-offset[0]).abs();dy=(pairs['y']-pairs['y_ref']-offset[1]).abs()
        reference_diagonal=np.hypot(pairs['w_ref'],pairs['h_ref'])
        diagonal=reference_diagonal if area is not None else (np.hypot(pairs['w'],pairs['h'])+reference_diagonal)/2
        separation=np.hypot(dx,dy)/diagonal
        width=(np.minimum(pairs['x']+pairs['w']/2,pairs['x_ref']+pairs['w_ref']/2)
               -np.maximum(pairs['x']-pairs['w']/2,pairs['x_ref']-pairs['w_ref']/2)).clip(lower=0)
        height=(np.minimum(pairs['y']+pairs['h']/2,pairs['y_ref']+pairs['h_ref']/2)
                -np.maximum(pairs['y']-pairs['h']/2,pairs['y_ref']-pairs['h_ref']/2)).clip(lower=0)
        intersection=width*height
        iou=intersection/(pairs['w']*pairs['h']+pairs['w_ref']*pairs['h_ref']-intersection)
        keep=(dx.le(reference_diagonal*area[0]/2)&dy.le(reference_diagonal*area[1]/2)
              if area is not None else separation.le(distance))
        if min_iou is not None:keep &= iou.ge(min_iou)
        part=pairs.loc[keep,['track_id','frame']].copy()
        part['distance']=separation[keep];part['iou']=iou[keep]
        matched.append(part)
    if cancelled():raise InterruptedError('Duplicate search cancelled.')
    if not matched:return []
    hits=pd.concat(matched,ignore_index=True).sort_values('distance',kind='stable').drop_duplicates(['track_id','frame'])
    found=[]
    for tid,group in hits.groupby('track_id',sort=False):
        group=group.sort_values('frame',kind='stable')
        for _,part in group.groupby(group['frame'].diff().gt(1).cumsum(),sort=False):
            average=float(part['distance'].mean());iou=float(part['iou'].mean())
            found.append(dict(id=int(tid),start=int(part['frame'].iloc[0]),end=int(part['frame'].iloc[-1]),
                gap=0,distance=average,iou=iou,from_id=root,score=average+1-iou,branch=False,duplicate=True))
    return sorted(found,key=lambda item:(item['start'],item['end'],item['score'],item['id']))


def merge_overlap_intervals(frames_by_id):
    """Disjoint intervals with a constant set of overlapping original IDs."""
    events = {}
    for tid,frames in frames_by_id.items():
        for a,b in contiguous_ranges(frames):
            events.setdefault(a,[]).append((tid,True))
            events.setdefault(b+1,[]).append((tid,False))
    active = set()
    previous = None
    intervals = []
    for frame in sorted(events):
        if previous is not None and len(active)>1:
            intervals.append((previous,frame-1,tuple(sorted(active))))
        for tid,enter in events[frame]:
            if enter:active.add(tid)
            else:active.discard(tid)
        previous = frame
    return intervals


def position_identity_plan(df, ids, anchors, ranges, cancelled=lambda: False):
    """Require bidirectional identity agreement; anchors never interpolate positions."""
    from scipy.optimize import linear_sum_assignment
    ids = tuple(sorted(set(int(value) for value in ids)))
    anchors = sorted(set(int(frame) for frame in anchors))
    if len(ids) < 2 or len(anchors) < 2:
        raise ValueError('Position needs at least two IDs and two different anchor frames.')
    rows = _rows(df[df['track_id'].isin(ids)])
    rows = rows[rows['frame'].between(anchors[0],anchors[-1])]
    frames = {int(frame):part.to_dict('records') for frame,part in rows.groupby('frame',sort=False)}
    n = len(ids)
    for frame in anchors:
        part = frames.get(frame,[])
        if len(part) != n or {int(r['track_id']) for r in part} != set(ids):
            raise ValueError(f'Anchor frame {frame} must contain exactly one box for each selected ID.')
    updates, changed, uncertain = {}, set(), {}
    preview = {}

    def ordered(frame):
        return sorted(frames[frame],key=lambda r:ids.index(int(r['track_id'])))

    def walk(start, end):
        direction = 1 if end > start else -1
        initial = ordered(start)
        previous = np.array([[r['x'],r['y']] for r in initial],float)
        shape = previous-previous.mean(axis=0)
        velocity = np.zeros_like(previous)
        scale = max(1.,float(np.median([math.hypot(r['w'],r['h']) for r in initial])))
        result = {}
        last_frame = start
        for frame in range(start+direction,end,direction):
            if cancelled():
                raise InterruptedError('Position preview cancelled.')
            part = frames.get(frame,[])
            if len(part) != n or len({int(r['track_id']) for r in part}) != n:
                result[frame] = (None,'Missing or duplicate target boxes')
                velocity[:] = 0
                continue
            xy = np.array([[r['x'],r['y']] for r in part],float)
            dt = abs(frame-last_frame)
            prediction = previous+velocity*min(dt,3)
            centered = xy-xy.mean(axis=0)
            cost = (np.sum((prediction[:,None,:]-xy[None,:,:])**2,axis=2)
                    +.25*np.sum((shape[:,None,:]-centered[None,:,:])**2,axis=2))/scale**2
            ri,ci = linear_sum_assignment(cost)
            mapped = xy[ci]
            pairs = np.linalg.norm(xy[:,None,:]-xy[None,:,:],axis=2)
            np.fill_diagonal(pairs,np.inf)
            reason = 'Targets nearly coincide or cross' if pairs.min() < scale*.3 else ''
            for i in range(n):
                for j in range(i+1,n):
                    relative = previous[i]-previous[j]
                    motion = (mapped[i]-previous[i])-(mapped[j]-previous[j])
                    t = float(np.clip(-np.dot(relative,motion)/max(np.dot(motion,motion),1e-9),0,1))
                    if np.linalg.norm(relative+t*motion) < scale*.3:
                        reason = reason or 'Target paths cross between frames'
            selected = cost[ri,ci]
            competitors = cost.copy();competitors[ri,ci] = np.inf
            if np.any(competitors.min(axis=1)-selected < .12):
                reason = reason or 'Assignment is ambiguous'
            if np.max(np.linalg.norm(mapped-prediction,axis=1)) > scale*3:
                reason = reason or 'Motion is discontinuous'
            result[frame] = ({str(part[int(col)]['_review_uid']):ids[int(row)] for row,col in zip(ri,ci)},reason)
            velocity = .5*velocity+.5*(mapped-previous)/max(dt,1)
            previous = mapped
            shape = .8*shape+.2*(mapped-mapped.mean(axis=0))
            last_frame = frame
        return result

    for start,end in zip(anchors,anchors[1:]):
        left = np.array([[r['x'],r['y']] for r in ordered(start)],float)
        right = np.array([[r['x'],r['y']] for r in ordered(end)],float)
        contradictory = any(np.dot(left[j]-left[i],right[j]-right[i]) < -.1*np.linalg.norm(left[j]-left[i])*np.linalg.norm(right[j]-right[i])
                            for i in range(n) for j in range(i+1,n))
        forward,backward = ({},{}) if contradictory else (walk(start,end),walk(end,start))
        for frame in range(start+1,end):
            if not any(a <= frame <= b for a,b in ranges):
                continue
            if contradictory:
                reason = 'Anchor geometry reverses or conflicts; add an intermediate anchor'
                mapping = None
            else:
                mapping,reason = forward.get(frame,(None,'Missing target boxes'))
                reverse,why = backward.get(frame,(None,'Missing target boxes'))
                reason = reason or why
                if mapping is None or reverse is None or mapping != reverse:
                    reason = reason or 'Forward and backward identity assignments disagree'
            part = frames.get(frame,[])
            if reason:
                uncertain[frame] = reason
                preview[frame] = [dict(r,_identity_status='Uncertain') for r in part]
                continue
            changes = {str(r['_review_uid']):mapping[str(r['_review_uid'])] for r in part
                       if int(r['track_id']) != mapping[str(r['_review_uid'])]}
            if changes:
                updates.update(changes);changed.add(frame)
                preview[frame] = [dict(r,_identity_status='Changed',_identity_result=mapping[str(r['_review_uid'])]) for r in part]
    return dict(updates=updates,changed_frames=sorted(changed),uncertain=uncertain,preview=preview)
