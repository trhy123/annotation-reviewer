"""Sparse similarity transforms around each ROI's original centre. Frames are 1-based."""
from bisect import bisect_right
import math
import numpy as np

from core.inference_roi import outline, scaled_shape


def shape_at(shape, frame):
    keys = shape.get('motion')
    if not keys:
        return shape
    j = bisect_right(keys,frame,key=lambda k:k[0])
    a,b = keys[max(0,j-1)],keys[min(j,len(keys)-1)]
    u = (frame-a[0])/max(1,b[0]-a[0]) if a!=b else 0.
    tx,ty,angle,scale = [x+(y-x)*u for x,y in zip(a[2:],b[2:])]
    result = scaled_shape(shape, scale*100)
    if 'points' in shape:
        pts = np.array(shape['points'])
        rad = math.radians(angle)
        c,s = math.cos(rad), math.sin(rad)
        result['points'] = ((pts-pts.mean(0)) @ [[c,s],[-s,c]]*scale+pts.mean(0)+[tx,ty]).tolist()
    else:
        result['center'] = [shape['center'][0]+tx,shape['center'][1]+ty]
        if shape['type'] not in ('circle','ring'):
            result['angle'] = shape.get('angle',0)+angle
            if abs(angle)>.01 and shape['type']=='rectangle':
                result['type']='rotated_rectangle'
    return result


def _motion(first, last, shape, ratio):
    import cv2
    border = np.zeros_like(first)
    pts = outline(shape)*ratio
    cv2.polylines(border,[np.rint(pts).astype('int32')],True,255,11)
    if not cv2.countNonZero(cv2.bitwise_and(cv2.absdiff(first,last),border)):
        return np.zeros(2),0.,1.
    corners = cv2.goodFeaturesToTrack(first,100,.006,4,mask=border)
    if corners is None or len(corners)<5:
        return None
    target,ok,_ = cv2.calcOpticalFlowPyrLK(first,last,corners,None,winSize=(21,21),maxLevel=3)
    back,ok2,_ = cv2.calcOpticalFlowPyrLK(last,first,target,None,winSize=(21,21),maxLevel=3)
    valid = ((ok & ok2).ravel()>0)&(np.linalg.norm((back-corners)[:,0],axis=1)<1.5)
    if valid.sum()<5:
        return None
    mat,inliers = cv2.estimateAffinePartial2D(corners[valid],target[valid],ransacReprojThreshold=2.)
    if mat is None or inliers.sum()<max(4,.5*valid.sum()):
        return None
    ds = math.hypot(*mat[:,0])
    if not .65<ds<1.55:
        return None
    center = pts.mean(0)
    d = mat[:,:2]@center + mat[:,2] - center
    return d/ratio,math.degrees(math.atan2(mat[1,0],mat[0,0])),ds


def sample_frames(n, pts=None):
    """Include both ends and the three nearest quarter points."""
    if n <= 5:
        return list(range(1,n+1))
    if pts is None:
        return np.rint(np.linspace(1,n,5)).astype(int).tolist()
    frames = [1]
    for i,t in enumerate(np.linspace(pts[0],pts[-1],5)[1:-1],1):
        j = bisect_right(pts,t)
        nearest = j+1 if j<n and t-pts[j-1]>pts[j]-t else j
        frames.append(min(n-4+i,max(frames[-1]+1,nearest)))
    return frames+[n]


def follow(path, shapes, interval=0., *, cancel=None):
    import cv2
    from pathlib import Path
    from media.video_pts_index import sidecar_index_path, _source_signature
    import json
    cap = cv2.VideoCapture(str(path))
    try:
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        if n<2 or fps<=0 or (interval!=0 and not .1<=interval<=600):
            raise ValueError('Invalid motion sampling interval.')
        ratio = min(1.,640/max(cap.get(3),cap.get(4)))
        pts = None
        sidecar = sidecar_index_path(path)
        if sidecar.is_file():
            info = json.loads(sidecar.read_text(encoding='utf-8'))
            if info.get('signature')==_source_signature(Path(path),0) and len(info['pts'])==n:
                pts = info['pts']
        def read(f):
            if cancel and cancel():
                from concurrent.futures import CancelledError
                raise CancelledError()
            cap.set(cv2.CAP_PROP_POS_FRAMES,f-1)
            ok,img = cap.read()
            if not ok:
                raise ValueError('Cannot read video frames.')
            return cv2.cvtColor(cv2.resize(img,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2GRAY)
        def seconds(f):
            return pts[f-1] if pts else (f-1)/fps
        for shape in shapes:
            shape['motion'] = [[1,seconds(1),0.,0.,0.,1.]]
        def refine(a,b,left,right):
            estimates = [_motion(left,right,shape_at(s,a),ratio) for s in shapes]
            if b-a>1 and any(e is None or np.linalg.norm(e[0])*ratio>5 or
                             abs(e[1])>3 or abs(e[2]-1)>.03 for e in estimates):
                mid = (a+b)//2
                middle = read(mid)
                refine(a,mid,left,middle)
                refine(mid,b,middle,right)
                return
            for shape,estimate in zip(shapes,estimates):
                keys = shape['motion']
                _,_,x,y,r,z = keys[-1]
                if estimate is None:
                    raise ValueError('Cannot follow ROI boundary at frame ' + str(b))
                d,dr,dz = estimate
                if np.linalg.norm(d)*ratio<.25 and abs(dr)<.1 and abs(dz-1)<.002:
                    d,dr,dz = (0.,0.),0.,1.
                key = [b,seconds(b),float(x+d[0]),float(y+d[1]),r+dr,z*dz]
                if not .01<=key[-1]<=5:
                    raise ValueError('Unstable ROI scale.')
                # Preserve timing at nonuniform intervals without copying the full PTS index.
                if pts and key[2:]!=keys[-1][2:] and seconds(b)>seconds(a):
                    for i in range(a+1,b):
                        u = (seconds(i)-seconds(a))/(seconds(b)-seconds(a))
                        if abs(u*(b-a)-(i-a))>.002:
                            keys.append([i,seconds(i),*[v+(w-v)*u for v,w in zip((x,y,r,z),key[2:])]])
                keys.append(key)
        samples = iter(sample_frames(n,pts)[1:]) if not interval else None
        a,left = 1,read(1)
        while a<n:
            if samples is not None:
                step = next(samples)
            else:
                step = bisect_right(pts,seconds(a)+interval) if pts else a+round(fps*interval)
            b = min(n,max(a+1,step))
            right = read(b)
            refine(a,b,left,right)
            a,left = b,right
    finally:
        cap.release()
