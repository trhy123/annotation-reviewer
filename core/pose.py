"""Portable per-instance keypoints in original decoded pixels. No model imports."""
import json
import math
from statistics import median


def names_for(model):
    net = getattr(model, 'model', model)
    names = getattr(net, 'kpt_names', None) or getattr(model, 'kpt_names', None)
    if isinstance(names, (list, tuple)):
        names = {0: names}
    if not names:
        shape = getattr(net, 'kpt_shape', None)
        if not shape and isinstance(getattr(model, 'info', None), dict):
            shape = model.info.get('kpt_shape')
        if shape:
            names = {k: range(int(shape[0])) for k in getattr(model, 'names', {0: ''})}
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


def point_geometry(pose, width, height):
    """Only point-only rows and explicitly configured auto boxes follow their nodes."""
    if pose.get('box_source') != 'none' and not pose.get('box_nodes'):
        return {}
    anchors = [v for k in pose.get('box_nodes', ()) if (v := point(pose, k))]
    if len(anchors) >= 2:
        xs, ys = zip(*anchors)
        pad = max(max(xs)-min(xs), max(ys)-min(ys)) * pose['box_padding']
        x0, y0 = max(0, min(xs)-pad), max(0, min(ys)-pad)
        x1, y1 = max(xs)+pad, max(ys)+pad
        if width and height:
            x1, y1 = min(width, x1), min(height, y1)
        if x1>x0 and y1>y0:
            pose['box_source'] = 'derived'
            return dict(x=(x0+x1)/2, y=(y0+y1)/2, w=x1-x0, h=y1-y0)
    pose['box_source'] = 'none'
    coords = [v for k in pose['nodes'] if (v := point(pose, k))]
    if not coords:
        return dict(w=0, h=0)
    x, y = (median(axis) for axis in zip(*coords))
    return dict(x=x, y=y, w=0, h=0)


def validate_profiles(profiles):
    """Ordered model names remain the permanent identifiers in both SQLite layers."""
    if not isinstance(profiles, dict):
        raise ValueError('Invalid pose mapping.')
    for key, mapping in profiles.items():
        names = json.loads(key)
        if not (isinstance(names, list) and names and isinstance(mapping, dict)
                and all(isinstance(mapping.get(k), list) and len(mapping[k]) == len(names)
                        for k in ('roles', 'labels'))):
            raise ValueError('Invalid pose mapping.')
        for values in (names, mapping['roles'], mapping['labels']):
            if any(not isinstance(v, str) or not v.strip() for v in values) or len(set(values)) != len(values):
                raise ValueError('Each keypoint needs a unique role and a unique display name.')
    return profiles


def node_roles(pose, profiles=None):
    names = pose.get('nodes', {})
    mapping = profiles.get(encode(list(names))) if profiles else None
    return dict(zip(mapping['roles'] if mapping else names, names))


def front(pose, threshold=0., axis=('thorax', 'head')):
    a, b = (point(pose, key, threshold) for key in axis)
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
    df.loc[index, 'pose_review'] = 'manual'


def edit_point(row, key, action, x, y, width, height, other_node=None):
    pose = decode(row.get('pose_json'))
    nodes = pose.get('nodes',{})
    if key not in nodes:
        raise ValueError('Unknown keypoint.')
    if other_node is not None and action != 'swap':
        raise ValueError('A second point is only used for a swap.')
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
        if other_node not in nodes or key == other_node:
            raise ValueError('Choose two different points on the same instance.')
        other = nodes[other_node]
        if p.get('locked') or other.get('locked'):
            raise ValueError('Unlock both points before swapping.')
        if p['x'] is None and other['x'] is None:
            raise ValueError('Both points are missing.')
        for field in ('x', 'y', 'state'):
            p[field], other[field] = other[field], p[field]
        for item in (p, other):
            item.update(origin='manual', score=None)
            for field in ('logit','anchors','copied_from'):
                item.pop(field, None)
    elif p.get('locked'):
        raise ValueError('Unlock the point first.')
    elif action=='move':
        if any(x.get('locked') for x in nodes.values()) or p['x'] is None:
            raise ValueError('Invalid keypoint operation.')
        dx,dy = x-p['x'],y-p['y']
        box = dict(x=float(row['x'])+dx,y=float(row['y'])+dy)
        from core.pose_edit import transform
        return dict(box=box,**transform(row,box,'move',width,height))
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
        for field in ('logit','anchors','copied_from'):
            p.pop(field, None)
    if action != 'lock':
        box = point_geometry(pose, width, height)
    return dict(box=box,pose_json=encode(pose))
