"""Bidirectional checks on the finalized observed rows, before endpoint marking."""
from collections import defaultdict
import math

from core.pose import decode, encode, front, node_roles, point


def delta(a,b):
    return abs((a-b+180)%360-180) if a is not None and b is not None else math.inf


def pose_group(region, track, x, y, pose, height=None, center=None, frame=None):
    # Jobs started before inclusion counts were recorded keep their original grouping.
    if getattr(region, 'include_count', 0) and x is not None:
        group = region.moving_group(frame,(x,y),pose) if region.dynamic else region.group((x,y),pose)
        if group:
            return ('roi',group)
    elif height:
        return ('half',(center[1] if center else y)>=height/2)
    return ('track',track)


def finalize_poses(engine, frames):
    cfg, flags = engine.parameters, engine.modules
    groups = defaultdict(lambda: defaultdict(list))
    screened = flags['pose_checks']
    threshold = cfg['POSE_MIN_SCORE']
    for f, frame in frames.items():
        region = engine.region.at(f) if engine.region else None
        rows = frame['data']
        if region:
            rows[:] = [r for r in rows if region.group((r['x'],r['y']), r.get('pose_json'))]
        for row in rows:
            if not row.get('detected') or not row.get('pose_json'):
                continue
            pose = decode(row['pose_json'])
            if not pose:
                continue
            if screened and any(point(pose,k,threshold) is None for k in pose['nodes']):
                row['pose_review'] = ('missing_point' if any(point(pose,k) is None for k in pose['nodes'])
                                      else 'low_score')
            roles = node_roles(pose, getattr(engine, 'pose_profiles', None))
            if not {'head','thorax'} <= roles.keys():
                continue
            axis = (roles['thorax'], roles['head'])
            center, head = (point(pose, k, threshold) for k in axis)
            length = math.dist(center,head) if center and head else 0.
            theta = front(pose, threshold, axis)
            if screened and center and head and length < cfg['POSE_MIN_FRONT_PX']:
                row['pose_review'] = 'short_axis'
            key = pose_group(region if flags['pose_two_arenas'] else None, row['track_id'],
                             row.get('x'),row['y'],row['pose_json'],
                             engine.pose_height if flags['pose_two_arenas'] else None,center)
            groups[row['class'],key,axis][f].append((row,pose,center,length,theta))

    for (_, _, axis), candidates in groups.items():
        unique = {f:v[0] for f,v in candidates.items() if len(v)==1}
        for f, options in candidates.items():
            if len(options)==1:
                continue
            if screened:
                for item in options:
                    # A competing instance can itself have weak or missing keypoints.
                    previous = item[0].get('pose_review')
                    item[0]['pose_review'] = ('multiple,'+previous if previous in ('missing_point','low_score','short_axis')
                                              else 'multiple')
            if not flags['pose_reselect']:
                continue
            sides = [next((unique[k] for j in range(1,6) if (k:=f+j*step) in unique),None)
                     for step in (-1,1)]
            if any(not x or not x[2] or x[3]<cfg['POSE_MIN_FRONT_PX'] for x in sides):
                continue
            if any(not item[2] for item in options):
                continue
            winners = []
            for other in sides:
                def cost(item):
                    dist = math.dist(item[2],other[2])/other[3]
                    shape = abs(item[3]/other[3]-1)
                    turn = min(1,delta(item[4],other[4])/90)
                    return dist + .25*shape + .25*turn - .2*item[0]['confidence']/100
                order = sorted(options,key=cost)
                if cost(order[0])<1 and cost(order[1])-cost(order[0])>.25:
                    winners.append(order[0])
            if len(winners)==2 and winners[0] is winners[1]:
                winner = winners[0][0]
                winner['pose_review'] = (winner['pose_review'].replace('multiple','reselected',1)
                                         if screened else 'reselected')
                for item in options:
                    if item is not winners[0]:
                        frames[f]['data'].remove(item[0])

        for f, a in unique.items():
            b = unique.get(f+1)
            if screened and b and a[4] is not None and b[4] is not None and delta(a[4],b[4])>cfg['POSE_TURN_DEG']:
                for item in (a,b):
                    item[0].setdefault('pose_review','turn')
        if not flags['pose_interpolation']:
            continue
        fps = float(engine.current_fps or 0)
        if not math.isfinite(fps) or fps <= 0:
            continue
        # Partial observations can sit inside a gap. Never fill across competing identities.
        times = sorted(f for f,item in unique.items()
                       if all(point(item[1],k,threshold) for k in item[1]['nodes']))
        for start,end in zip(times,times[1:]):
            if end <= start+1 or (end-start-1)*1000/fps > cfg['POSE_GAP_MS'] + 1e-6:
                continue
            anchors = [unique.get(i) for i in (start-1,start,end,end+1)]
            if any(not a or a[4] is None or a[3]<cfg['POSE_MIN_FRONT_PX']
                   or not all(point(a[1],k,threshold) for k in a[1]['nodes']) for a in anchors):
                continue
            outer,a,b,last = anchors
            if any(a[0]['track_id']!=x[0]['track_id'] for x in anchors):
                continue
            if min(a[0]['confidence'],b[0]['confidence']) < cfg['POSE_ENDPOINT_CONF']*100:
                continue
            if min(a[3],b[3]) < cfg['POSE_LENGTH_RATIO']*max(a[3],b[3]):
                continue
            if math.dist(a[2],b[2]) > cfg['POSE_GAP_MOVE']*math.sqrt(a[3]*b[3]):
                continue
            if delta(a[4],b[4])>cfg['POSE_GAP_ANGLE'] or max(delta(outer[4],a[4]),delta(b[4],last[4]))>cfg['POSE_NEIGHBOR_ANGLE']:
                continue
            names = a[1]['nodes'].keys()
            if names!=b[1]['nodes'].keys() or not all(point(p,k,threshold) for k in names for p in (a[1],b[1])):
                continue
            pending = []
            for i in range(start+1,end):
                if i not in frames or (i in candidates and i not in unique):
                    break
                w = (i-start)/(end-start)
                def mix(x,y):
                    return x*(1-w)+y*w
                pts = {k:dict(x=mix(point(a[1],k)[0],point(b[1],k)[0]),
                              y=mix(point(a[1],k)[1],point(b[1],k)[1]),
                              score=None,origin='interpolated',state='visible') for k in names}
                l,r = a[0],b[0]
                if i in unique:
                    observed,partial = unique[i][:2]
                    if observed['track_id']!=l['track_id'] or names!=partial['nodes'].keys():
                        break
                    missing = [k for k in names if not point(partial,k,threshold)]
                    if any(partial['nodes'][k].get('locked') or partial['nodes'][k]['origin']=='manual'
                           for k in missing):
                        break
                    nodes = dict(partial['nodes'])
                    nodes.update({k:pts[k] for k in missing})
                    filled = dict(partial,nodes=nodes,anchors=[start,end])
                    if math.dist(*(point(filled,k) for k in axis))<cfg['POSE_MIN_FRONT_PX']:
                        break
                    if max(delta(front(filled, axis=axis),v[4]) for v in (a,b))>cfg['POSE_GAP_ANGLE']:
                        break
                    pose = encode(filled)
                    if engine.region and not engine.region.at(i).group((observed['x'],observed['y']),pose):
                        break
                    pending.append(dict(observed,pose_json=pose,pose_review='interpolated'))
                    continue
                pose = encode(dict(nodes=pts,edges=a[1]['edges'],anchors=[start,end]))
                x,y,bw,bh = [mix(l[k],r[k]) for k in ('x','y','w','h')]
                if engine.region and not engine.region.at(i).group((x,y),pose):
                    break
                if any(row['track_id']==l['track_id'] and row['detected'] for row in frames[i]['data']):
                    break
                row = engine._build_track_item(l['video'],l['scale'],i,l['track_id'],-1,0,0.,bw*bh,
                                               l['class'],'interp','interpolated',x,y,bw,bh)
                row.update(pose_json=pose,pose_review='interpolated')
                pending.append(row)
            else:
                for row in pending:
                    rows = frames[row['frame']]['data']
                    rows[:] = [r for r in rows if r['track_id']!=row['track_id']]
                    rows.append(row)
