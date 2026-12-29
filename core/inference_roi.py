"""Shared source-pixel ROI for automatic tracking and inference."""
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
    """Compatibility for --batch-roi fit without an explicit search recipe."""
    return find_shapes(path,'circle',2,scale_percent=90)


def find_shapes(path, kind, count, inner=65, scale_percent=100, *, samples=5, sensitivity=50,
                unit='percent', minimum=0, maximum=0, min_short=0, max_short=0,
                priority='fit', references=(), candidates=False, motion=False, interval=0., cancel=None):
    """Rank distinct outlines by their size before applying the final scale."""
    import cv2
    if (not 1 <= samples <= 31 or not 0 <= sensitivity <= 100 or count < 1 or
            unit not in ('percent','px') or priority not in ('fit','large','small','nearest') or
            min(minimum, maximum, min_short, max_short) < 0 or
            (maximum and minimum > maximum) or (max_short and min_short > max_short)):
        raise ValueError('Invalid ROI options.')
    from media.still import IMAGE_EXTENSIONS, ImageCapture
    cap = ImageCapture(path) if Path(path).suffix.lower() in IMAGE_EXTENSIONS else cv2.VideoCapture(str(path))
    if motion:
        samples = 1
    views = []
    try:
        n = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        for frame in np.unique(np.linspace(0, n-1, min(samples, n), dtype=int)):
            if cancel and cancel():
                from concurrent.futures import CancelledError
                raise CancelledError()
            if frame:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame))
            ok, image = cap.read()
            if ok:
                height, width = image.shape[:2]
                scale = min(1., 800 / max(width, height))
                view = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                views.append(cv2.cvtColor(view, cv2.COLOR_BGR2GRAY))
    finally:
        cap.release()
    if not views:
        raise ValueError('Cannot read video frames.')
    image = cv2.GaussianBlur(np.median(views, axis=0).astype('uint8'), (5,5), 1.2)
    side = min(image.shape)
    factor = min(width,height)/100 if unit == 'percent' else 1
    lo, hi = minimum*factor, maximum*factor
    threshold = 1.5 - sensitivity/100
    ranked = []
    edge = cv2.Canny(image,40*threshold,80*threshold)
    gx,gy = (cv2.Sobel(image,cv2.CV_32F,i,1-i) for i in (1,0))

    def coverage(shape):
        # Uniform arc-length samples avoid overweighting densely traced corners.
        pts = outline(dict(type=kind, **shape))*scale
        segments = np.roll(pts,-1,axis=0)-pts
        lengths = np.linalg.norm(segments,axis=1)
        ends = lengths.cumsum()
        if ends[-1] < 3:
            return 0.
        distances = (np.arange(180)+.5)*(ends[-1]/180)
        idx = np.searchsorted(ends,distances,side='right')
        tangent = segments[idx]/lengths[idx,None]
        centers = pts[idx]+(distances-ends[idx]+lengths[idx])[:,None]*tangent
        normal = tangent[:,::-1]*[1,-1]
        xx,yy = np.rint(centers+np.arange(-3,4)[:,None,None]*normal).astype(int).transpose(2,0,1)
        inside = (xx>=0)&(yy>=0)&(xx<image.shape[1])&(yy<image.shape[0])
        if inside[3].mean()<.75:
            return 0.
        ix = (yy.clip(0,image.shape[0]-1),xx.clip(0,image.shape[1]-1))
        dx,dy = gx[ix],gy[ix]
        aligned = abs(dx*normal[:,0]+dy*normal[:,1])>.90*np.hypot(dx,dy)
        return (inside & (edge[ix]>0) & aligned).any(axis=0).mean()

    def add(shape, center, axes, area, error):
        if cancel and cancel():
            from concurrent.futures import CancelledError
            raise CancelledError()
        short, long = sorted(axes)
        if long < lo or (hi and long > hi):
            return
        if kind not in ('circle','ring') and (short < min_short*factor or (max_short and short > max_short*factor)):
            return
        support = coverage(shape)
        if support < .67 - .003*sensitivity:
            return
        score = error-support
        if priority == 'large':
            score = -area
        elif priority == 'small':
            score = area
        elif priority == 'nearest' and references:
            score = min(math.dist((center[0]/width,center[1]/height),r) for r in references)
        ranked.append((score, center, short, shape))

    if kind in ('circle', 'ring'):
        rmin = max(2, int(lo*scale/2)) if lo else max(4, side//25)
        rmax = math.ceil(hi*scale/2) if hi else side//2
        circles = None
        if rmax >= rmin:
            circles = cv2.HoughCircles(image, cv2.HOUGH_GRADIENT, 1, max(6, side*.06),
                                       param1=80*threshold, param2=28*threshold, minRadius=rmin, maxRadius=rmax)
        for rank,(x,y,r) in enumerate([] if circles is None else circles[0]):
            x,y,r = float(x/scale),float(y/scale),float(r/scale)
            shape = dict(center=[x,y], radius=r)
            if kind == 'ring':
                shape['inner_radius'] = r*inner/100
            add(shape, (x,y), (2*r,2*r), math.pi*r*r, .005*rank)
    else:
        contours, _ = cv2.findContours(edge, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True):
            area = cv2.contourArea(c)
            if area < image.size*.001:
                break
            x,y,w,h = cv2.boundingRect(c)
            center = (x+w/2,y+h/2)
            if kind in ('rectangle','rotated_rectangle','ellipse'):
                if kind == 'ellipse':
                    if len(c)<5:
                        continue
                    mid, sizes, angle = cv2.fitEllipse(c)
                    expected = math.pi*sizes[0]*sizes[1]/4
                    shape = dict(radii=[v/(2*scale) for v in sizes])
                else:
                    mid, sizes, angle = cv2.minAreaRect(c) if kind=='rotated_rectangle' else (center,(w,h),0)
                    expected = sizes[0]*sizes[1]
                    shape = dict(size=[v/scale for v in sizes])
                if not expected or abs(area-expected) > expected*.12:
                    continue
                shape.update(center=[v/scale for v in mid],angle=angle)
            else:
                pts = cv2.approxPolyDP(c, .01*cv2.arcLength(c,True) if kind=='polygon' else 1., True)
                if len(pts)<3:
                    continue
                shape = dict(points=(pts.reshape(-1,2)/scale).tolist())
                mid, sizes = center, (w,h)
                expected = cv2.contourArea(pts) or area
            add(shape, (mid[0]/scale, mid[1]/scale), [v/scale for v in sizes], area/scale**2, abs(area/expected-1))
    found, centers = [], []
    for _, center, short, shape in sorted(ranked, key=lambda entry:entry[0]):
        if any(math.dist(center, p) < (.375*max(short, size) if 'radius' in shape else .15*short)
               for p,size in centers):
            continue
        centers.append((center,short))
        found.append(shape)
        if len(found) >= count + (24 if candidates else 0):
            break
    if len(found) < count:
        raise ValueError('Not enough distinct shapes found. Check the count or draw manually.')
    found = [dict(type=kind,op='include',**shape) for shape in found]
    if motion and n>1 and not candidates:
        from core.roi_motion import follow
        follow(path, found, interval, cancel=cancel)
    return [scaled_shape(shape,scale_percent) for shape in found]


def scaled_shape(shape, percent):
    import cv2
    if not 1 <= percent <= 500:
        raise ValueError('Invalid ROI options.')
    result = dict(shape)
    factor = percent/100
    if 'points' in shape:
        points = np.asarray(shape['points'])
        m = cv2.moments(points.astype(np.float32))
        center = ([m['m10']/m['m00'],m['m01']/m['m00']] if m['m00'] else points.mean(axis=0))
        result['points'] = (center+(points-center)*factor).tolist()
    else:
        for key in ('radius','inner_radius','radii','size'):
            if key in shape:
                result[key] = (np.asarray(shape[key])*factor).tolist()
    return result


def input_mask(config):
    if config and config.get('enabled') and config.get('apply',{}).get('input')=='mask':
        return [dict(mask=config['apply'].get('mask',{}))] + [{k:v for k,v in shape.items() if k not in ('id', 'name', 'locked', 'enabled', 'origin')}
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
        self.dynamic = None
        self.labels = np.zeros((self.height,self.width),np.int32)
        opts = config.get('apply',{})
        if not isinstance(opts,dict) or opts.get('input','original') not in ('mask','original'):
            raise ValueError('Invalid ROI options.')
        self.anchor = opts.get('filter','candidate_center')
        self.maximum = int(opts.get('max_per_include') or 0)
        self.total = int(opts.get('max_total') or 0)
        self.mask_input = opts.get('input') == 'mask'
        mask = opts.get('mask',{})
        self.fill = mask.get('fill','black')
        self.feather = int(mask.get('feather',0))
        if self.fill not in ('black','gray','mean') or not 0 <= self.feather <= 256:
            raise ValueError('Invalid ROI options.')
        if min(self.maximum,self.total)<0 or self.anchor not in ('candidate_center','thorax','keypoint','fit_box'):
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
            if keys := shape.get('motion'):
                values = np.asarray(keys, dtype=float)
                if (values.ndim!=2 or values.shape[1]!=6 or not np.isfinite(values).all()
                        or np.any(values[:,0]<1) or np.any(values[:,0]%1)
                        or np.any(np.diff(values[:,0])<=0) or np.any(np.diff(values[:,1])<0)
                        or np.any((values[:,5]<.01)|(values[:,5]>5))):
                    raise ValueError('Invalid ROI motion keyframes.')
                self.dynamic = config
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
        self.include_count = pos
        if not pos:
            self.labels.fill(1)
            self.maximum = 0
        self.labels[excluded] = 0
        self.allowed = self.labels != 0

        if self.anchor == 'fit_box':
            self.outside = cv2.integral((~self.allowed).view(np.uint8))

    def at(self, frame):
        if not self.dynamic:
            return self
        from core.roi_motion import shape_at
        shapes = [shape_at(s,frame) for s in self.dynamic['shapes']]
        return Region(dict(self.dynamic,shapes=[{k:v for k,v in s.items() if k!='motion'} for s in shapes]),
                      self.width,self.height,self.profiles)

    def constrain(self, row):
        """Shrink a centered automatic box to fit the ROI, including holes. Leave points alone."""
        if self.anchor != 'fit_box' or not row.get('w') or not row.get('h'):
            return
        x,y,w,h = (row[k] for k in ('x','y','w','h'))
        if not self.group((x,y)):
            return
        integral = self.outside
        def inside(scale):
            dx,dy = w*scale/2,h*scale/2
            left,top = max(0,int(x-dx+.5)),max(0,int(y-dy+.5))
            right,bottom = min(self.width,int(x+dx+.5)+1),min(self.height,int(y+dy+.5)+1)
            return integral[bottom,right]-integral[bottom,left] == integral[top,right]-integral[top,left]
        if not inside(1.):
            low, high = 0., 1.
            for _ in range(16):
                mid = (low+high)/2
                if inside(mid):
                    low = mid
                else:
                    high = mid
            w,h = w*low,h*low
        elif x-w/2>=0 and y-h/2>=0 and x+w/2<=self.width and y+h/2<=self.height:
            return
        left,top = max(0.,x-w/2),max(0.,y-h/2)
        right,bottom = min(self.width,x+w/2),min(self.height,y+h/2)
        x,y,w,h = (left+right)/2,(top+bottom)/2,right-left,bottom-top
        row.update(x=x,y=y,w=w,h=h)
        if 'area' in row:
            row['area'] = w*h
        if 'x1' in row:
            row.update(x1=x-w/2, x2=x+w/2, y1=y-h/2, y2=y+h/2)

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

    def moving_group(self, frame, box, pose):
        """Query one observation without rasterizing a full frame per point."""
        import cv2
        from core.roi_motion import shape_at
        x,y = self.anchor_point(pose) or box[:2]
        if not (0<=x<self.width and 0<=y<self.height):
            return 0
        xy = (min(self.width-1,int(x+.5)),min(self.height-1,int(y+.5)))
        group = number = 0
        for s in self.dynamic['shapes']:
            if not s.get('enabled',True):
                continue
            s = shape_at(s,frame)
            if s['type'] in ('circle','ring'):
                radius = math.dist(s['center'],xy)
                inside = s.get('inner_radius',0)<=radius<=s['radius']
            else:
                inside = cv2.pointPolygonTest(np.rint(outline(s)).astype('int32'),xy,False)>=0
            if s['op']=='include':
                number += 1
                if inside and not group:
                    group = number
            elif inside:
                return 0
        return group

    def select(self, boxes, poses):
        return np.array([self.group(b,poses[i] if poses is not None else None)>0
                         for i,b in enumerate(boxes)], dtype=bool)

    def limit(self, detections, poses):
        if self.total:
            # NMS yields candidates in confidence order. Reserve one per region first.
            first,extra,seen = [],[],set()
            for i,det in enumerate(detections):
                g = self.group(det['box'],poses.get(det['det_index']))
                (extra if g in seen else first).append(i)
                seen.add(g)
            return [detections[i] for i in sorted((first+extra)[:self.total])]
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
        if self.fill=='black' and not self.feather:
            return cv2.bitwise_and(frame,frame,mask=mask)
        color,alpha = self.mask_layer(frame,mask)
        if alpha is not None:
            return np.rint(frame*(1-alpha)+color*alpha).astype(frame.dtype)
        out = frame.copy()
        out[mask==0] = color
        return out

    def mask_layer(self,frame,mask):
        import cv2
        color = 114 if self.fill=='gray' else 0
        if self.fill=='mean':
            rim = mask-cv2.erode(mask,np.ones((17,17),np.uint8))
            color = np.asarray(cv2.mean(frame,mask=rim if rim.any() else mask)[:3],np.float32)
        if self.feather:
            # Feather only outside the ROI, retaining the full target image.
            alpha = np.minimum(1.,cv2.distanceTransform(1-mask,cv2.DIST_L2,3)/self.feather)[...,None]
            return color,alpha
        return color,None
