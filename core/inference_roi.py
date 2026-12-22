"""Shared static source-pixel ROI for automatic tracking and inference."""
import json
import math
from pathlib import Path

import numpy as np

from core.pose import decode, node_roles, point


def load_roi(path, video, *, automatic=False):
    """Resolve one video, never a same-name fallback for a fingerprinted manifest."""
    from media.analysis_clock import source_video_fingerprint
    path, video = Path(path), Path(video)
    digest = source_video_fingerprint(video)
    if path.suffix.lower() == '.sqlite':
        from core.annotation_store import metadata
        value = metadata(path).get('inference_roi')
    else:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        if isinstance(value, dict) and value.get('schema') == 'annotation-reviewer.roi-batch':
            if value.get('version') != 1 or not isinstance(value.get('jobs'), list):
                raise ValueError('Invalid ROI manifest.')
            matches = [job for job in value['jobs'] if isinstance(job, dict)
                       and job.get('video_sample_sha256') == digest]
            if len(matches) != 1:
                raise ValueError('Expected exactly one ROI entry for this video fingerprint.')
            value = matches[0]['roi']
            if isinstance(value, str):
                value = json.loads((path.parent / value).read_text(encoding='utf-8-sig'))
            automatic = False  # The manifest already identifies this exact video.
    if (not isinstance(value, dict) or value.get('schema') != 'annotation-reviewer.roi'
            or value.get('version') != 1 or not isinstance(value.get('video'), dict)
            or not isinstance(value.get('shapes'), list)
            or any(not isinstance(s, dict) or s.get('op') not in ('include','exclude') for s in value['shapes'])):
        raise ValueError('Invalid ROI file.')
    expected = value['video'].get('video_sample_sha256')
    if (automatic or expected is not None) and expected != digest:
        raise ValueError('ROI video fingerprint mismatch.')
    value['video']['video_sample_sha256'] = digest
    return value


def fit_arenas(path):
    """Seven samples and a median background, calibrated for two stacked 9:16 arenas."""
    import cv2
    cap = cv2.VideoCapture(str(path))
    views = []
    try:
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width,height = (int(cap.get(k)) for k in (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT))
        if n<7 or width*16!=height*9:
            raise ValueError('Dual arenas require a 9:16 video with at least seven frames.')
        for fraction in (.08,.21,.34,.45,.62,.78,.91):
            cap.set(cv2.CAP_PROP_POS_FRAMES,int(n*fraction))
            ok,image = cap.read()
            if ok:
                view = cv2.resize(image,(360,640),interpolation=cv2.INTER_AREA)
                views.append(cv2.cvtColor(view,cv2.COLOR_BGR2GRAY))
    finally:
        cap.release()
    if len(views)<4:
        raise ValueError('Insufficient frames for circle fitting.')
    fits = []
    for image in [np.median(views,axis=0).astype('uint8'),*views]:
        pair = []
        for offset in (0,320):
            roi = cv2.GaussianBlur(image[offset:offset+320],(7,7),1.5)
            c = cv2.HoughCircles(roi,cv2.HOUGH_GRADIENT,1,50,param1=60,param2=25,minRadius=135,maxRadius=173)
            if c is not None:
                x,y,r = map(round,c[0,0])
                if 110<x<255 and 95<y<225:
                    pair.append((x,y+offset,round(.9*r)))
        if len(pair)==2:
            fits.append(pair)
    if len(fits)>=4:
        centers = np.median(fits,axis=0).astype(int)
        votes = np.linalg.norm(np.asarray(fits)[:,:,:2]-centers[:,:2],axis=2)<16
        if (votes.sum(axis=0)>=4).all():
            return [dict(type='circle',op='include',center=[x,y],radius=r)
                    for x,y,r in (centers*(width/360)).tolist()]
    raise ValueError('Unstable arena fit. Check the rim or draw manually.')


def input_mask(config):
    if config and config.get('enabled') and config.get('apply',{}).get('input')=='mask':
        return [{k:v for k,v in shape.items() if k not in ('id', 'name', 'locked', 'enabled', 'origin')}
                for shape in config['shapes'] if shape.get('enabled', True)]
    return None


def outline(s):
    import cv2
    if not isinstance(s,dict):
        raise ValueError('Expected a shape object.')
    kind = s['type']
    if kind in ('polygon','freehand'):
        pts = np.asarray(s['points'], dtype=float)
    elif kind in ('circle','ellipse','ring'):
        a = np.arange(180)*math.pi/90
        radii = s['radii'] if kind == 'ellipse' else [s['radius']]*2
        if min(radii) <= 0 or kind == 'ring' and not 0 < s['inner_radius'] < s['radius']:
            raise ValueError('Invalid ROI radius.')
        ang = math.radians(float(s.get('angle',0)))
        cs,sn = math.cos(ang),math.sin(ang)
        pts = (np.stack([np.cos(a),np.sin(a)],1)*radii) @ [[cs,sn],[-sn,cs]] + s['center']
    elif kind in ('rectangle','rotated_rectangle'):
        if min(s['size']) <= 0:
            raise ValueError('Invalid rectangle.')
        if len(s['center'])!=2 or len(s['size'])!=2:
            raise ValueError('Invalid rectangle dimensions.')
        pts = cv2.boxPoints((tuple(map(float,s['center'])),tuple(map(float,s['size'])),float(s.get('angle',0))))
    else:
        raise ValueError('Unknown ROI shape.')
    if pts.ndim!=2 or pts.shape[1]!=2 or len(pts)<3 or not np.isfinite(pts).all() or np.abs(pts).max()>1e7:
        raise ValueError('Invalid ROI vertices.')
    return pts


class Region:
    def __init__(self, config, width, height, profiles=None):
        import cv2
        if not isinstance(config,dict) or config.get('schema') != 'annotation-reviewer.roi' or config.get('version') != 1:
            raise ValueError('Unsupported ROI format.')
        video = config['video']
        if (width,height) != (video['width'],video['height']):
            raise ValueError('ROI dimensions do not match this video.')
        self.width, self.height = int(width), int(height)
        self.profiles = profiles
        self.labels = np.zeros((self.height,self.width),np.int32)
        opts = config.get('apply',{})
        if not isinstance(opts,dict) or opts.get('input','original') not in ('mask','original'):
            raise ValueError('Invalid ROI options.')
        self.anchor = opts.get('filter','candidate_center')
        self.maximum = int(opts.get('max_per_include') or 0)
        self.mask_input = opts.get('input') == 'mask'
        if self.maximum < 0 or self.anchor not in ('candidate_center','thorax','keypoint'):
            raise ValueError('Invalid ROI filter.')
        self.keypoint = 'thorax' if self.anchor == 'thorax' else None
        if self.anchor == 'keypoint':
            self.keypoint = opts.get('keypoint')
            if not isinstance(self.keypoint, str) or not self.keypoint.strip():
                raise ValueError('Invalid ROI filter.')
        pos = 0
        excluded = np.zeros(self.labels.shape,bool)
        for shape in config['shapes']:
            if not isinstance(shape,dict):
                raise ValueError('Expected a shape object.')
            if not shape.get('enabled',True):
                continue
            pts = outline(shape)
            mask = np.zeros(self.labels.shape,np.uint8)
            if shape['type'] in ('circle','ring'):
                cx,cy = shape['center']
                y,x = np.ogrid[:self.height,:self.width]
                d = (x-cx)**2 + (y-cy)**2
                mask[d<=shape['radius']**2] = 1
                if shape['type']=='ring':
                    mask[d<shape['inner_radius']**2] = 0
            else:
                cv2.fillPoly(mask,[np.rint(pts).astype(np.int32)],1)
            if shape['op']=='exclude':
                excluded |= mask.astype(bool)
            elif shape['op']=='include':
                pos += 1
                self.labels[(self.labels==0)&(mask!=0)] = pos
            else:
                raise ValueError('Invalid ROI operation.')
        if not pos:
            self.labels.fill(1)
            self.maximum = 0
        self.labels[excluded] = 0
        self.allowed = self.labels != 0

    def anchor_point(self, pose):
        if self.keypoint and pose:
            observation = decode(pose)
            key = node_roles(observation, self.profiles).get(self.keypoint)
            return point(observation, key, .5)
        return None

    def group(self, box, pose=None):
        x,y = self.anchor_point(pose) or box[:2]
        if not (0<=x<self.width and 0<=y<self.height):
            return 0
        return int(self.labels[min(self.height-1,int(y+.5)),min(self.width-1,int(x+.5))])

    def select(self, boxes, poses):
        return np.array([self.group(b,poses[i] if poses is not None else None)>0
                         for i,b in enumerate(boxes)], dtype=bool)

    def limit(self, detections, poses):
        if not self.maximum:
            return detections
        counts, result = {}, []
        for det in detections:
            g = self.group(det['box'], poses.get(det['det_index']))
            if counts.get(g,0)<self.maximum:
                result.append(det)
                counts[g] = counts.get(g,0)+1
        return result

    def masked(self, frame, *, left=0, top=0):
        import cv2
        h, w = frame.shape[:2]
        mask = self.allowed[top:top+h, left:left+w].view(np.uint8)
        return cv2.bitwise_and(frame, frame, mask=mask)
