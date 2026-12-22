"""SLEAP-NN subprocess. The selected Python environment owns its torch and SLEAP."""
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np


def stages(checkpoint):
    path = Path(checkpoint).resolve()
    folder = path.parent
    if path.name != 'best.ckpt' or not (folder/'training_config.yaml').is_file():
        raise ValueError('Choose best.ckpt next to its SLEAP training_config.yaml.')
    pair = [folder.parent/k for k in ('centroid','centered_instance')]
    if folder in pair and all((p/'best.ckpt').is_file() and (p/'training_config.yaml').is_file() for p in pair):
        return pair
    return [folder]


class SleapModel:
    task = 'pose'
    predictor = None
    names = {0:'instance'}

    def __init__(self, path):
        self.paths = stages(path)
        self.pipe = None

    def predict(self, frames, *, device='cpu', batch=1, conf=.2, **kwargs):
        from inference.inference_engine import _ResultProxy
        if self.pipe is None:
            command = [os.environ.get('AR_SLEAP_PYTHON') or sys.executable,'-u','-B',__file__,
                       'infer',str(device),str(conf),*map(str,self.paths)]
            self.pipe = subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if isinstance(frames,np.ndarray):
            frames = [frames]
        for j in range(0,len(frames),4):
            arr = np.stack(frames[j:j+4])
            try:
                self.pipe.stdin.write(json.dumps(arr.shape).encode('ascii') + b'\n')
                self.pipe.stdin.write(memoryview(arr).cast('B'))
                self.pipe.stdin.flush()
            except BrokenPipeError:
                # A model loading error may already be waiting on stdout.
                pass
            line = self.pipe.stdout.readline()
            if not line:
                raise RuntimeError('SLEAP inference failed. Check SLEAP Python, model directories and device.')
            result = json.loads(line)
            if 'error' in result:
                raise ValueError(result['error'])
            if len(result)!=len(arr):
                raise ValueError('SLEAP returned a different frame count.')
            for instances in result:
                yield _ResultProxy(payload(instances))

    def close(self):
        if self.pipe:
            try:
                self.pipe.stdin.close()
            except BrokenPipeError:
                pass
            try:
                self.pipe.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.pipe.kill()
                self.pipe.wait()
            self.pipe.stdout.close()
            self.pipe = None


def payload(instances):
    from core.pose import make_pose, encode
    boxes, scores, poses = [], [], []
    for inst in instances:
        pts = np.asarray(inst['points'],dtype=float)
        good = pts[np.isfinite(pts[:,:2]).all(axis=1),:2]
        if not len(good):
            continue
        lo,hi = good.min(axis=0),good.max(axis=0)
        boxes.append([*((hi+lo)/2),*np.maximum((hi-lo)*1.25,8.)])
        scores.append(inst['score'])
        pose = make_pose(pts,inst['names'],inst.get('origin','sleap'),inst['edges'])
        pose.update(box_source='derived',centroid=inst.get('centroid'),instance_score=inst['score'])
        if inst.get('track') is not None:
            pose['track'] = inst['track']
        poses.append(encode(pose))
    return dict(xywh=np.asarray(boxes,dtype=np.float32).reshape(-1,4),id=None,
                cls=np.zeros(len(boxes),np.float32),conf=np.asarray(scores,np.float32),pose_json=poses)


def clean(arr):
    return np.where(np.isfinite(arr),arr.astype(object),None).tolist()


def serve(send):
    from sleap_nn.inference.predictor import Predictor
    import torch
    torch.set_num_threads(2)
    device = sys.argv[2]
    if device.isdigit():
        device = 'cuda:'+device
    model = Predictor.from_model_paths(sys.argv[4:],device=device,batch_size=4,peak_threshold=float(sys.argv[3]))
    sk = model.skeleton
    for header in sys.stdin.buffer:
        shape = json.loads(header)
        batch = np.frombuffer(sys.stdin.buffer.read(int(np.prod(shape))),np.uint8).reshape(shape)
        x = torch.from_numpy(batch[...,::-1].copy()).permute(0,3,1,2).contiguous()
        with torch.inference_mode():
            pred = model.layer.predict(x)
        def array(t):
            return t.detach().float().cpu().numpy()
        centers = getattr(pred,'pred_centroids',None)
        if pred.pred_keypoints is None and centers is not None:
            pts = array(centers)[:,:,None,:]
            scores = array(pred.pred_centroid_values)[:,:,None]
            names,edges = ['centroid'],[]
        else:
            pts = array(pred.pred_keypoints)
            scores = array(pred.pred_peak_values)
            if pts.ndim==3:
                pts,scores = pts[:,None],scores[:,None]
            names,edges = sk.node_names,sk.edge_names
        if centers is not None:
            centers = array(centers)
            confidence = array(pred.pred_centroid_values)
        else:
            confidence = np.nanmean(scores,axis=-1)
        result = []
        for i in range(len(batch)):
            instances = []
            for k,xy in enumerate(pts[i]):
                if not np.isfinite(xy).all(axis=-1).any() or not np.isfinite(confidence[i,k]):
                    continue
                instances.append(dict(points=clean(np.column_stack((xy,scores[i,k]))),
                    names=names,edges=edges,score=float(confidence[i,k]),
                    centroid=clean(centers[i,k]) if centers is not None else None))
            result.append(instances)
        send(result)


def slp(send):
    import sleap_io as sio
    labels = sio.load_slp(sys.argv[2],open_videos=False)
    if len(labels.videos)!=1:
        raise ValueError('Select an SLP with exactly one source video.')
    for lf in sorted(labels,key=lambda lf:lf.frame_idx):
        insts = []
        for inst in lf.instances:
            sk = inst.skeleton
            predicted = isinstance(inst,sio.PredictedInstance)
            pts = inst.numpy(scores=True) if predicted else inst.numpy()
            insts.append(dict(names=sk.node_names,edges=sk.edge_names,points=clean(pts),
                score=float(getattr(inst,'score',1.)),origin='sleap' if predicted else 'manual',
                track=inst.track.name if inst.track is not None else None))
        send(dict(frame=int(lf.frame_idx)+1,instances=insts))


if __name__=='__main__':
    protocol = sys.stdout.buffer
    sys.stdout = sys.stderr
    def send(data):
        protocol.write(json.dumps(data,allow_nan=False).encode('utf8')+b'\n')
        protocol.flush()
    try:
        (slp if sys.argv[1]=='slp' else serve)(send)
    except Exception as exc:
        send(dict(error=str(exc)))
        raise
