"""Point tracking uses the normal tracking transaction and original image pixels."""
from copy import deepcopy
from dataclasses import replace
import math
from statistics import median

from core.pose import decode, encode, point
from tracking.tracking_engine import TrackingEngine


def stored_row(buffer, frame):
    if frame in buffer.deleted:
        return {}
    return buffer.rows.get(frame) or buffer.original.get(frame, [{}])[0]


def stored_pose(buffer, frame):
    return decode(stored_row(buffer, frame).get('pose_json'))


def moved_pose(pose, anchor, x, y, width, height):
    old = point(pose, anchor)
    if old is None:
        raise ValueError('Choose a visible reference point.')
    result = deepcopy(pose)
    for node in result['nodes'].values():
        if node.get('locked') or node.get('x') is None:
            continue
        nx, ny = node['x'] + x - old[0], node['y'] + y - old[1]
        if not (0 <= nx < width and 0 <= ny < height):
            raise ValueError('A point would leave the image.')
        node.update(x=nx,y=ny,origin='copied',score=None)
    return result


def apply_points(buffer, frame, pose, origin, width, height, *, box_nodes=(), padding=.25, previous_box=None):
    if len(buffer.original.get(frame, ())) > 1:
        raise ValueError('Resolve duplicate IDs on this frame first.')
    pose = deepcopy(pose)
    old = stored_row(buffer, frame)
    old_source = decode(old.get('pose_json')).get('box_source')
    coords = [p for k in pose['nodes'] if (p := point(pose,k))]
    anchors = [p for k in box_nodes if (p := point(pose,k))]
    box = None
    if old.get('w',0)>0 and old.get('h',0)>0 and (not box_nodes or old_source!='derived'):
        box = {k:old[k] for k in ('x','y','w','h')}
        pose['box_source'] = old_source or 'existing'
    elif previous_box:
        box = previous_box
        pose['box_source'] = 'copied'
    elif len(anchors)>=2:
        xs,ys = zip(*anchors)
        span = max(max(xs)-min(xs), max(ys)-min(ys))
        pad = span * padding
        x0,y0 = max(0,min(xs)-pad),max(0,min(ys)-pad)
        x1,y1 = min(width,max(xs)+pad),min(height,max(ys)+pad)
        if x1>x0 and y1>y0:
            box = dict(x=(x0+x1)/2,y=(y0+y1)/2,w=x1-x0,h=y1-y0)
            pose['box_source'] = 'derived'
    if box is None:
        if not coords:
            raise ValueError('Mark at least one visible point.')
        # The legacy position columns hold the trail anchor. Zero extents mean no box.
        x,y = (median(axis) for axis in zip(*coords))
        box = dict(x=x,y=y,w=0,h=0)
        pose['box_source']='none'
    return buffer.put(frame,box,'pose_'+origin,pose_json=encode(pose),pose_review=origin)


def choose_instance(candidates, previous, radius, *, motion=(0.,0.), previous_box=None, keys=None):
    """Compare whole instances. A close tie pauses tracking instead of mixing animals."""
    ranked=[]
    keys = [k for k in (keys or previous['nodes']) if point(previous,k)]
    dx,dy=motion
    predicted={k:(point(previous,k)[0]+dx,point(previous,k)[1]+dy) for k in keys}
    for item in candidates:
        pose=decode(item.get('pose_json'))
        common=[k for k in keys if point(pose,k,.25)]
        if not common:
            continue
        distances=[math.dist(predicted[k],point(pose,k)) for k in common]
        if median(distances)>radius:
            continue
        lengths=[abs(math.dist(point(previous,a),point(previous,b))-math.dist(point(pose,a),point(pose,b)))
                 for a,b in previous['edges'] if a in common and b in common]
        residual=median(distances)+.25*(median(lengths) if lengths else 0)
        cost=residual/max(radius,1)+.3*(1-len(common)/len(keys))-.1*item['assist_confidence']
        scores=[pose['nodes'][k].get('score') for k in common]
        cost-=.08*sum(min(1,s) if s is not None else .5 for s in scores)/len(scores)
        if previous_box and previous_box['w']>0 and previous_box['h']>0:
            a,b=previous_box,item
            iw=max(0,min(a['w'],b['w'],(a['w']+b['w'])/2-abs(a['x']+dx-b['x'])))
            ih=max(0,min(a['h'],b['h'],(a['h']+b['h'])/2-abs(a['y']+dy-b['y'])))
            cost-=.15*iw*ih/(a['w']*a['h']+b['w']*b['h']-iw*ih)
        ranked.append((cost,item))
    ranked.sort(key=lambda pair:pair[0])
    if not ranked or len(ranked)>1 and ranked[1][0]-ranked[0][0]<.07:
        return None
    return ranked[0][1]


def template_step(engines, image, frame, settings, pose, keys, size, linked, *, seed=False, executor=None):
    """Worker-side independent searches or a common-motion prediction with local searches."""
    settings=replace(settings,mark_offset=(0.,0.),search_offset=(0.,0.),fixed_center=None)
    active=deepcopy(engines)
    results={}
    shifts=[]
    if linked and not seed:
        for key,engine in active.items():
            xy=point(pose,key)
            if xy:
                cx,cy=engine.search_center(frame,None)
                shifts.append((cx-xy[0],cy-xy[1]))
    delta=tuple(map(median,zip(*shifts))) if shifts else None
    for key in keys:
        xy=point(pose,key)
        if seed:
            if xy:
                box=dict(x=xy[0],y=xy[1],w=size[0]+size[0]%2,h=size[1]+size[1]%2)
                if key in active:
                    active[key].add_template(image,frame,box)
                else:
                    active[key]=TrackingEngine(image,frame,box,settings)
            continue
        if key not in active:
            continue
        cursor=(xy[0]+delta[0], xy[1]+delta[1]) if delta and xy else None
        engine=active[key]
        engine.settings=replace(settings,search_mode='Cursor' if cursor else 'Predict')
        box,match,_=engine.step(image,frame,cursor,executor)
        if box and 0<=box['x']<image.shape[1] and 0<=box['y']<image.shape[0]:
            results[key]=dict(x=box['x'],y=box['y'],score=None,origin='template',state='visible',
                              template_score=float(match.best_score),template_margin=float(match.margin))
    return active,results
