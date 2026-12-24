"""Source-pixel geometry shared by box, pose, trajectory and A/B edits."""
from copy import deepcopy
from bisect import bisect_left
import math

from core.pose import decode, encode, point, point_geometry


def empty_node():
    return dict(x=None, y=None, score=None, state='missing', origin='unset')


def blank(pose):
    return dict(nodes={k: empty_node() for k in pose['nodes']}, edges=deepcopy(pose['edges']))


def manual(node, x, y):
    node.update(x=float(x), y=float(y), score=None, origin='manual')
    for key in ('logit', 'anchors', 'copied_from'):
        node.pop(key, None)


def transform(row, box, mode, width=0, height=0):
    """Only an explicit scale operation stretches a skeleton."""
    pose = decode(row.get('pose_json'))
    if not pose or mode == 'box':
        return {}
    if mode not in ('move', 'scale', 'auto'):
        raise ValueError('Invalid pose geometry mode.')
    if mode == 'auto' and not {'x','y'}.intersection(box):
        return {}
    x, y = (float(box.get(k, row[k])) for k in ('x','y'))
    sx = sy = 1.
    if mode == 'scale':
        if min(row['w'], row['h']) <= 0:
            raise ValueError('Cannot scale a zero-size box.')
        sx = box.get('w', row['w']) / row['w']
        sy = box.get('h', row['h']) / row['h']
    if (x,y,sx,sy) == (row['x'],row['y'],1.,1.):
        return {}
    for node in pose['nodes'].values():
        if node['x'] is None:
            continue
        if node.get('locked'):
            raise ValueError('Unlock the points or choose Box only.')
        px = x + (node['x'] - row['x']) * sx
        py = y + (node['y'] - row['y']) * sy
        inside(px, py, width, height)
        manual(node, px, py)
    return dict(pose_json=encode(pose), pose_review='manual')


def clamp_drag(x, y, width, height):
    """Snap a dragged point to an edge without quantizing in-frame observations."""
    return (x if 0 <= x < width else max(0, min(width-1, x)),
            y if 0 <= y < height else max(0, min(height-1, y)))


def inside(x, y, width, height):
    if not math.isfinite(x+y) or (width and not 0 <= x < width) or (height and not 0 <= y < height):
        raise ValueError('Keep the keypoints inside the source image.')


def can_fill(node, replace=False):
    if node.get('locked'):
        return False
    return replace or (node['x'] is None and node.get('origin') != 'manual'
                       and node.get('state') != 'occluded')


def copy_points(source, target, *, replace=False, keys=None, reference=None, width=0, height=0):
    src = decode(source['pose_json'])
    dst = decode(target.get('pose_json')) or blank(src)
    if set(src['nodes']) != set(dst['nodes']):
        raise ValueError('The point sets do not match.')
    a, b = point(src, reference), point(dst, reference)
    if not a or not b:
        a, b = (source['x'], source['y']), (target['x'],target['y'])
    count = 0
    for k in (keys if keys is not None else dst['nodes']):
        node = dst['nodes'][k]
        xy = point(src, k)
        if xy and can_fill(node, replace):
            x,y = xy[0]+b[0]-a[0], xy[1]+b[1]-a[1]
            inside(x, y, width, height)
            manual(node, x, y)
            node.update(state='visible', copied_from=int(source['frame']))
            count += 1
    if not count:
        raise ValueError('No eligible points to copy.')
    return encode(dst)


def interpolate_nodes(rows, ranges, keys=None, replace=False, *, action='fill', endpoints=(), template=None):
    """Plan independent bounded gaps. Existing observations split each series."""
    samples = {}
    for row in rows:
        f = int(row['frame'])
        if f in samples:
            raise ValueError('Resolve duplicate IDs before interpolating.')
        samples[f] = decode(row.get('pose_json'))
    poses = {f:p for f,p in samples.items() if p}
    template = next(iter(poses.values()),template)
    if not template:
        return {}
    names = template['nodes']
    if any(set(p['nodes']) != set(names) for p in poses.values()) or (keys and not set(keys) <= set(names)):
        raise ValueError('The point sets do not match.')
    if keys == []:
        raise ValueError('Select at least one keypoint.')
    # Endpoint edits belong to this interpolation only. Never write them into
    # observations or silently reattach a temporary coordinate to a live point.
    fixed = set()
    for anchor in endpoints:
        f = int(anchor['frame'])
        if f not in poses:
            poses[f] = blank(template)
        pose = poses[f]
        for name, node in anchor['nodes'].items():
            if name not in names:
                raise ValueError('The point sets do not match.')
            if pose['nodes'][name].get('locked'):
                raise ValueError('Unlock the point first.')
            pose['nodes'][name] = node
            fixed.add((f,name))
    updates = {}
    for name in (keys or names):
        valid = sorted(f for f,p in poses.items() if point(p,name))
        for lo, hi in ranges:
            if hi < lo:
                continue
            observed = ([f for f in valid if not lo <= f <= hi or poses[f]['nodes'][name].get('locked')]
                        if replace else valid)
            for f in range(lo,hi+1):
                existing = samples.get(f)
                if existing and not can_fill(existing['nodes'][name],replace):
                    continue
                if action == 'remove':
                    if not existing:
                        continue
                    new = dict(empty_node(), origin='manual')
                else:
                    i = bisect_left(observed,f)
                    if i == 0 or i == len(observed):
                        continue
                    a,b = observed[i-1:i+1]
                    if a == f or b == f:
                        continue
                    pa,pb = point(poses[a], name),point(poses[b], name)
                    t = (f-a)/(b-a)
                    x,y = (u+(v-u)*t for u,v in zip(pa,pb))
                    new = dict(x=x,y=y,state='visible',origin='interpolated',score=None)
                    if (a,name) not in fixed and (b,name) not in fixed:
                        new['anchors'] = [a,b]
                if f not in updates:
                    updates[f] = deepcopy(existing) if existing else blank(template)
                updates[f]['nodes'][name] = new
    return {f:encode(p) for f,p in updates.items()}


def update_interpolated_nodes(frame, pose, anchors):
    changed = False
    for k,n in pose.get('nodes',{}).items():
        if n.get('origin') != 'interpolated' or n.get('locked') or not n.get('anchors'):
            continue
        a,b = n['anchors']
        if not a < frame < b or a not in anchors or b not in anchors:
            continue
        left, right = point(anchors[a],k),point(anchors[b],k)
        if left and right:
            n['x'],n['y'] = (u+(v-u)*(frame-a)/(b-a) for u,v in zip(left,right))
            changed = True
    return changed


def curve_inputs(rows, start, end, reference, scope, fill, ranges):
    """Keep unmodified source boxes alongside the reference path."""
    originals = dict(rows)
    added = set()
    if fill:
        for lo,hi in ranges or [(start,end)]:
            frames = sorted(f for f in rows if lo<=f<=hi)
            if len(frames)<2:
                continue
            gaps = [(a+1,b-1) for a,b in zip(frames,frames[1:]) if b>a+1]
            if scope=='box':
                values = {}
            else:
                keys = [reference] if scope=='point' else None
                values = interpolate_nodes([rows[f] for f in frames],[(frames[0]+1,frames[-1]-1)],keys)
                for f in values.keys() & rows.keys():
                    originals[f] = dict(rows[f],pose_json=values[f],pose_review='interpolated')
                    added.add(f)
            for lo,hi in gaps:
                left,right = rows[lo-1],rows[hi+1]
                for f in range(lo,hi+1):
                    if scope=='point':
                        continue
                    t = (f-lo+1)/(hi-lo+2)
                    box = {k:(1-t)*left[k]+t*right[k] for k in ('x','y','w','h')}
                    originals[f] = dict(box,frame=f,pose_json=values.get(f,''),pose_review='interpolated',
                                        **{'class':left['class']})
                    added.add(f)
    path = {}
    for f,row in originals.items():
        if not start<=f<=end:
            continue
        if reference is None:
            path[f] = row
        else:
            p = point(decode(row.get('pose_json')),reference)
            if p:
                path[f] = dict(row,x=p[0],y=p[1])
    return path,originals,added.intersection(path)


def curve_result(row, xy, reference, scope, width, height):
    pose = decode(row.get('pose_json'))
    x,y = map(float,xy)
    box = {k:float(row[k]) for k in ('x','y','w','h')}
    if scope=='point':
        if not point(pose,reference) or pose['nodes'][reference].get('locked'):
            return None
        inside(x,y,width,height)
        if (x,y)==point(pose,reference):
            return box
        manual(pose['nodes'][reference], x,y)
        box.update(point_geometry(pose,width,height))
        return dict(box,pose_json=encode(pose),pose_review='manual')
    if reference:
        a,b = point(pose,reference)
        x,y = x-a+box['x'],y-b+box['y']
    if scope=='whole' and pose and any(n.get('locked') for n in pose['nodes'].values()):
        return None
    box.update(x=x,y=y)
    if scope=='whole' and pose:
        box.update(transform(row,box,'move',width,height))
    return box


def curve_preview_row(preview, frame, width, height):
    if frame not in preview.source_rows or frame not in preview.index:
        return None
    xy = preview.positions()[frame]
    if preview.camera_motion is not None:
        xy = preview.camera_motion.from_reference([frame],[xy])[0]
    original = preview.source_rows[frame]
    return dict(original,**(curve_result(original,xy,preview.reference,preview.pose_scope,width,height) or {}))
