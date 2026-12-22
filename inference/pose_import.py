"""Convert the project's frame0 exports or single-video SLP to a new Reviewer result."""
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from itertools import groupby

import cv2
import numpy as np
import pandas as pd

from core.annotation_store import ResultStore
from core.pose import make_pose, encode
from inference.raw_inference_cache import RawCacheWriter
from inference import sleap_bridge

NAMES = ('head','thorax','abdomen')


def detection(values, kept):
    x1,y1,x2,y2,score,*points = map(float,values)
    if not (x1 < x2 and y1 < y2 and np.isfinite(values[:5]).all()):
        raise ValueError('Invalid box or confidence.')
    box = [(x1+x2)/2,(y1+y2)/2,x2-x1,y2-y1]
    pose = make_pose(np.asarray(points).reshape(3,3), NAMES)
    return box,score,encode(pose),kept,None,'model'


def parts(first):
    if first.stem != '000000':
        raise ValueError('Select 000000.npz to read the entire sequence.')
    frame = 0
    for path in sorted(first.parent.glob('*.npz'),key=lambda p:int(p.stem)):
        if int(path.stem)!=frame:
            raise ValueError(f'Missing NPZ block at frame0 {frame}.')
        with np.load(path,allow_pickle=False) as data:
            counts,boxes,kept = (data[k] for k in ('counts','boxes','kept'))
        if (counts.ndim!=1 or counts.dtype.kind not in 'iu' or (counts<0).any()
                or boxes.shape!=(int(counts.sum()),14) or kept.shape!=(len(boxes),)):
            raise ValueError(f'Invalid pose data in {path.name}.')
        i = 0
        for n in counts:
            frame += 1
            yield frame,[detection(boxes[j],bool(kept[j])) for j in range(i,i+int(n))]
            i += int(n)


def predictions(path):
    keys = ['x1','y1','x2','y2','conf']+[k+'_'+s for k in NAMES for s in ('x','y','score')]
    with path.open(encoding='utf-8-sig',newline='') as stream:
        for f,rows in groupby(csv.DictReader(stream),key=lambda r:int(r['frame0'])+1):
            yield f,[detection([float(r[k]) for k in keys],True) for r in rows]


def labels(path):
    cmd = [os.environ.get('AR_SLEAP_PYTHON') or sys.executable,'-u','-B',sleap_bridge.__file__,'slp',str(path)]
    with subprocess.Popen(cmd,stdout=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as p:
        try:
            for line in p.stdout:
                lf = json.loads(line)
                if 'error' in lf:
                    raise ValueError(lf['error'])
                rows = []
                for inst in lf['instances']:
                    data = sleap_bridge.payload([inst])
                    if len(data['xywh']):
                        rows.append((data['xywh'][0],inst['score'],data['pose_json'][0],True,inst['track'],inst['origin']))
                yield lf['frame'], rows
            if p.wait():
                raise ValueError('SLP import failed. Check SLEAP Python.')
        finally:
            if p.poll() is None:
                p.terminate()


def import_project(source,video,output,arenas=False):
    source,video,output = map(Path,(source,video,output))
    cap = cv2.VideoCapture(str(video))
    width,height,total = (int(cap.get(prop)) for prop in
                         (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT,cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    if min(width,height,total,fps)<=0:
        raise ValueError('Open a video with known dimensions and frame count.')
    stat = video.stat()
    suffix = source.suffix.lower()
    reader = {'.npz':parts,'.csv':predictions,'.slp':labels}[suffix]
    label = 'instance' if suffix=='.slp' else 'bumblebee'
    meta = dict(video_path=str(video.resolve()),video_name=video.stem,width=width,height=height,
                total_frames=total,fps=fps,source_fps=fps,model_task='pose',class_names={0:label},
                video_fingerprint=dict(size=stat.st_size,mtime_ns=stat.st_mtime_ns),
                pose_import=str(source.resolve()),two_arenas=arenas)
    names, pending = {}, []
    count = 0
    with ResultStore(output,exclusive=True) as store:
        raw = RawCacheWriter(output,meta,commit_frames=500,connection=store.db)
        raw.update_metadata(dict(cache_boundary='imported '+suffix+' candidates'))
        def save(final=False):
            raw.flush()
            values = dict(video=meta['video_path'],state='complete' if final else 'running',
                          has_reviewed=True,pose_import=meta['pose_import'],two_arenas=arenas,
                          pose_track_names=names,model_task='pose')
            if not pending:
                with store.db:
                    store.set_metadata(values)
                    store.raw_source(output)
                return
            store.save(pd.DataFrame(pending),metadata_values=values,replace=False,audit=False,
                       raw_cache=output if final else None,kind='postprocess')
            pending.clear()
        last = 0
        empty = dict(xywh=[],cls=[],conf=[])
        for f,items in reader(source):
            if not last < f <= total:
                raise ValueError('Pose frame numbers must increase and fit the video.')
            if suffix=='.csv':
                for i in range(last+1,f):
                    raw.add_frame(i,empty)
            last = f
            raw.add_frame(f,dict(xywh=[r[0] for r in items],conf=[r[1] for r in items],
                                 cls=[0]*len(items),pose_json=[r[2] for r in items]))
            used = set()
            for idx,(box,score,pose,kept,track,origin) in enumerate(items):
                if not kept:
                    continue
                count += 1
                x,y,w,h = map(float,box)
                tid = 2*count + 2
                if track is not None:
                    tid = names.setdefault(track,2*len(names)+3)
                elif arenas:
                    arena = 1+int(y>=height/2)
                    if arena not in used:
                        tid = arena
                        used.add(arena)
                pending.append(dict(frame=f,track_id=tid,
                    raw_det_index=idx,detected=1,source=origin,
                    confidence=score*100,x=x,y=y,w=w,h=h,pose_json=pose,**{'class':label}))
            if len(pending)>=4000 and items and f<total:
                save()
        if not count or (suffix=='.npz' and last!=total):
            raise ValueError('No usable poses or NPZ sequence length differs from the video.')
        if suffix=='.csv':
            for i in range(last+1,total+1):
                raw.add_frame(i,empty)
        raw.finish()
        save(True)
        raw.close()
    return count
