"""Portable per-instance keypoints in original decoded pixels. No model imports."""
import json
import math


def names_for(model):
    net = getattr(model, 'model', model)
    names = getattr(net, 'kpt_names', None) or getattr(model, 'kpt_names', None)
    if isinstance(names, (list, tuple)):
        names = {0: names}
    return {str(k): list(map(str, v)) for k, v in (names or {}).items()}


def make_pose(points, names=(), source='model', edges=None):
    if not names:
        names = [str(i) for i in range(len(points))]
    if len(names) != len(points) or len(set(names)) != len(names):
        raise ValueError('Keypoint names must match the model output.')
    nodes = {}
    for name, p in zip(names, points):
        if len(p) not in (2, 3):
            raise ValueError('Expected xy or xy and score.')
        valid = all(math.isfinite(float(x)) for x in p[:2])
        score = float(p[2]) if len(p) == 3 and math.isfinite(float(p[2])) else None
        nodes[name] = dict(x=float(p[0]) if valid else None, y=float(p[1]) if valid else None,
                           score=score, origin=source, state='visible' if valid else 'missing')
    if edges is None:
        edges = [[a,b] for a,b in [('head','thorax'),('thorax','abdomen')] if a in nodes and b in nodes]
    return dict(nodes=nodes, edges=edges)


def encode(pose):
    return json.dumps(pose, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def decode(value):
    if isinstance(value, str) and value.startswith('{'):
        try:
            pose = json.loads(value)
            if isinstance(pose,dict) and isinstance(pose.get('nodes'),dict) and isinstance(pose.get('edges'),list):
                return pose
        except ValueError:
            pass
    return {}


def point(pose, key, threshold=0.):
    node = pose.get('nodes', {}).get(key, {})
    if node.get('state') != 'visible' or (node.get('score') is not None and node['score'] < threshold):
        return None
    return node['x'], node['y']


def front(pose, threshold=0.):
    a, b = point(pose,'thorax',threshold), point(pose,'head',threshold)
    if a and b and math.dist(a,b) > 1e-6:
        return math.degrees(math.atan2(a[1]-b[1], b[0]-a[0])) % 360
    return None


def apply_pose(df, index, params):
    if 'pose_json' not in params:
        return
    if len(index) != 1:
        raise ValueError('Pose edit requires one instance.')
    pose = decode(params['pose_json'])
    if not pose.get('nodes'):
        raise ValueError('Missing pose.')
    df.loc[index, 'pose_json'] = encode(pose)
    if 'pose_review' in df:
        df.loc[index, 'pose_review'] = 'manual'


def edit_point(row, key, action, x, y, width, height):
    pose = decode(row.get('pose_json'))
    nodes = pose.get('nodes',{})
    if key not in nodes:
        raise ValueError('Unknown keypoint.')
    if action in ('place','move'):
        if not all(type(v) in (int,float) and math.isfinite(v) for v in (x,y)) or not (0<=x<width and 0<=y<height):
            raise ValueError('Choose a point inside the source image.')
    elif x is not None or y is not None:
        raise ValueError('Coordinates only apply to place and move.')
    p = nodes[key]
    box = {}
    if action=='lock':
        p['locked'] = not p.get('locked',False)
    elif action=='swap':
        if any(k not in nodes or nodes[k].get('locked') or nodes[k]['x'] is None for k in ('head','abdomen')):
            raise ValueError('Both head and abdomen must exist and be unlocked.')
        nodes['head'],nodes['abdomen'] = nodes['abdomen'],nodes['head']
        for name in ('head','abdomen'):
            nodes[name].update(origin='manual',score=None)
    elif p.get('locked'):
        raise ValueError('Unlock the point first.')
    elif action=='move':
        if any(x.get('locked') for x in nodes.values()) or p['x'] is None:
            raise ValueError('Invalid keypoint operation.')
        dx,dy = x-p['x'],y-p['y']
        box = dict(x=float(row['x'])+dx,y=float(row['y'])+dy)
        for item in nodes.values():
            if item['x'] is not None:
                item.update(x=item['x']+dx,y=item['y']+dy,origin='manual',score=None)
    else:
        if action=='place':
            p.update(x=x,y=y,state='visible')
        elif action=='remove':
            p.update(x=None,y=None,state='missing')
        elif action=='occlude':
            p.update(state='occluded')
        elif action=='restore' and p['x'] is not None:
            p.update(state='visible')
        else:
            raise ValueError('Invalid keypoint operation.')
        p.update(origin='manual',score=None)
    return dict(box=box,pose_json=encode(pose))
