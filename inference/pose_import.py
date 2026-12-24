"""Convert the project's frame0 exports or single-video SLP to a new Reviewer result."""
import csv
import json
from pathlib import Path
from itertools import chain, groupby

import cv2
import numpy as np
import pandas as pd

from core.annotation_store import ResultStore
from core.pose import make_pose, encode
from inference.raw_inference_cache import RawCacheWriter
from inference import sleap_bridge

NAMES = ('head','thorax','abdomen')
BOX_KEYS = ['x1','y1','x2','y2','conf']


def csv_layout(fields):
    names = list(dict.fromkeys(k.rsplit('_',1)[0] for k in fields if k.endswith(('_x','_y','_score'))))
    keys = BOX_KEYS + [k+'_'+s for k in names for s in ('x','y','score')]
    missing = {'frame0', *keys} - set(fields)
    if missing or not names or not all(names):
        raise ValueError('Missing Pose CSV columns: '+(', '.join(sorted(missing)) or '<name>_x, <name>_y, <name>_score'))
    if len(fields)!=len(set(fields)):
        raise ValueError('Duplicate Pose CSV column.')
    return names,keys


def source_format(path):
    """Guess the reader only. The dialog lets the user override this choice."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in ('.slp', '.npz', '.boris'):
        return suffix[1:]
    if suffix in ('.csv', '.txt', '.tsv') and path.is_file():
        try:
            with path.open(encoding='utf-8-sig', errors='replace') as stream:
                header = stream.readline(65536)
            csv_layout(next(csv.reader([header]), []))
            return 'csv'
        except (OSError, csv.Error, ValueError):
            pass
    return 'tracker'


def detection(values, kept, names=NAMES):
    x1,y1,x2,y2,score,*points = map(float,values)
    if not (x1 < x2 and y1 < y2 and np.isfinite(values[:5]).all()):
        raise ValueError('Invalid box or confidence.')
    box = [(x1+x2)/2,(y1+y2)/2,x2-x1,y2-y1]
    pose = make_pose(np.asarray(points).reshape(len(names),3), names)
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


def predictions(path, *, pose_names=None):
    with path.open(encoding='utf-8-sig',newline='') as stream:
        reader = csv.DictReader(stream)
        names,keys = csv_layout(reader.fieldnames or ())
        if pose_names is not None:
            pose_names['0'] = names
        for f,rows in groupby(reader,key=lambda r:int(r['frame0'])+1):
            yield f,[detection([float(r[k]) if r[k] or k in BOX_KEYS else float('nan') for k in keys],True,names) for r in rows]


def labels(path, *, pose_names=None):
    """Read single-video SLP tables directly. Never load embedded Python objects or source videos."""
    import h5py
    with h5py.File(path, 'r') as file:
        meta = json.loads(file['metadata'].attrs['json'])
        if len(file.get('videos_json', meta.get('videos', ()))) != 1:
            raise ValueError('Select an SLP with exactly one source video.')
        shift = .5 if float(file['metadata'].attrs.get('format_id', 1.0)) < 1.1 else 0.
        tracks = [json.loads(t)[1] for t in file.get('tracks_json', ())]
        nodes = [n['name'] for n in meta['nodes']]
        skeletons = []
        for skeleton in meta['skeletons']:
            names = [nodes[n['id']] for n in skeleton['nodes']]
            # Symmetry links have no edge insertion index.
            edges = [[nodes[edge['source']], nodes[edge['target']]] for edge in skeleton['links']
                     if 'edge_insert_idx' in edge]
            skeletons.append((names, edges))
        if pose_names is not None:
            pose_names.update({str(i): names for i, (names, _) in enumerate(skeletons)})
        frames = file['frames'][:]
        instances = file['instances'][:]
        points = {key: file[key][:] for key in ('points', 'pred_points') if key in file}
    for frame in frames[np.argsort(frames['frame_idx'])]:
        rows = []
        for inst in instances[frame['instance_id_start']:frame['instance_id_end']]:
            predicted = bool(inst['instance_type'])
            names, edges = skeletons[inst['skeleton']]
            pts = points['pred_points' if predicted else 'points'][inst['point_id_start']:inst['point_id_end']]
            coords = np.column_stack((pts['x'], pts['y'])).astype(float) - shift
            if predicted:
                coords = np.column_stack((coords, pts['score']))
            track = tracks[inst['track']] if inst['track'] >= 0 else None
            score = float(inst['score']) if predicted else 1.
            origin = 'sleap' if predicted else 'manual'
            data = sleap_bridge.payload([dict(points=coords, names=names, edges=edges,
                                              score=score, origin=origin, track=track, visible=pts['visible'])])
            if len(data['xywh']):
                rows.append((data['xywh'][0], score, data['pose_json'][0], True, track, origin))
        yield int(frame['frame_idx']) + 1, rows


def import_project(source,video,output,arenas=False,*,format_hint=None):
    source,video,output = map(Path,(source,video,output))
    cap = cv2.VideoCapture(str(video))
    width,height,total = (int(cap.get(prop)) for prop in
                         (cv2.CAP_PROP_FRAME_WIDTH,cv2.CAP_PROP_FRAME_HEIGHT,cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    if min(width,height,total,fps)<=0:
        raise ValueError('Open a video with known dimensions and frame count.')
    stat = video.stat()
    suffix = '.'+format_hint if format_hint else source.suffix.lower()
    if suffix not in ('.slp', '.npz', '.csv'):
        raise ValueError('Expected SLP, NPZ or Pose CSV.')
    pose_names = {} if suffix == '.slp' else {'0': list(NAMES)}
    frames = parts(source) if suffix == '.npz' else {'.slp':labels,'.csv':predictions}[suffix](source,pose_names=pose_names)
    # Parse the format before reserving the destination, so a wrong choice can be retried.
    first = next(frames, None)
    if first is None:
        raise ValueError('No pose frames in this file.')
    label = 'instance' if suffix=='.slp' or tuple(pose_names['0'])!=NAMES else 'bumblebee'
    meta = dict(video_path=str(video.resolve()),video_name=video.stem,width=width,height=height,
                total_frames=total,fps=fps,source_fps=fps,model_task='pose',class_names={0:label},
                video_fingerprint=dict(size=stat.st_size,mtime_ns=stat.st_mtime_ns),
                pose_import=str(source.resolve()),two_arenas=arenas,pose_names=pose_names)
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
        for f,items in chain((first,), frames):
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
        store.db.execute("CREATE INDEX IF NOT EXISTS pose_frames ON reviewed_detections(frame)")
        raw.close()
    return count
