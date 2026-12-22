"""Model adapters used by the inference worker and local tracking requests."""
import ast
import json
from pathlib import Path

import numpy as np


def keypoint_data(result):
    if getattr(result, 'keypoints', None) is not None:
        return result.keypoints.data.cpu().numpy()
    return getattr(result, 'keypoint_data', None)


def result_poses(result, names, points=None):
    from core.pose import encode, make_pose
    if getattr(result, 'pose_json', None) is not None:
        return result.pose_json
    if points is None:
        points = keypoint_data(result)
    if points is None:
        return None
    classes = result.boxes.cls.cpu().numpy()
    if len(points) != len(classes):
        raise ValueError('Mismatched pose and box counts.')
    return [encode(make_pose(p, names.get(str(int(cls))))) for p,cls in zip(points,classes)]


def load_model(path, yolo):
    ext = Path(path).suffix.lower()
    if ext in ('.ckpt', '.arpose'):
        from inference.sleap_bridge import SleapModel
        return SleapModel(path)
    if ext == '.pth':
        return TorchvisionModel(path)
    if ext in ('.onnx', '.engine', '.torchscript'):
        return UltralyticsExport(path, yolo)
    if ext != '.pt':
        raise ValueError('Choose a supported detection or pose checkpoint or export.')
    model = yolo(path)
    if model.task not in ('pose', 'detect'):
        raise ValueError('Only detection and pose outputs are supported.')
    return model


def export_metadata(path):
    """Read the embedded task, input shape and keypoint order rather than guessing from a filename."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == '.onnx':
        import onnx
        network = onnx.load(str(path), load_external_data=False)
        info = {p.key: p.value for p in network.metadata_props}
        for key in ('imgsz', 'names', 'kpt_names', 'kpt_shape', 'args', 'end2end', 'batch'):
            if key in info:
                info[key] = ast.literal_eval(info[key])
    elif ext == '.engine':
        with path.open('rb') as stream:
            length = int.from_bytes(stream.read(4), 'little')
            if not 0 < length <= 4 * 1024 * 1024:
                raise ValueError('A TensorRT engine with an Ultralytics metadata header is required.')
            info = json.loads(stream.read(length))
    else:
        import torch
        extra = {'config.txt': ''}
        torch.jit.load(str(path), _extra_files=extra, map_location='cpu')
        info = json.loads(extra['config.txt'] or '{}')
    if (info.get('task') not in ('pose', 'detect') or not info.get('names') or not info.get('imgsz')
            or info['task'] == 'pose' and not info.get('kpt_shape')):
        raise ValueError('Expected an Ultralytics detection or pose export with embedded model metadata.')
    return info


class UltralyticsExport:
    def __init__(self, path, yolo):
        self.info = info = export_metadata(path)
        self.task = info['task']
        self.names = {int(i): str(name) for i, name in info['names'].items()}
        self.kpt_names = info.get('kpt_names')
        self.dynamic = bool(info.get('args', {}).get('dynamic'))
        self.max_batch = int(info.get('batch', 1))
        self.ext = Path(path).suffix.lower()
        self.backend = yolo(str(path), task=self.task)

    def predict(self, frames, *, batch=1, device='cpu', **kwargs):
        if self.ext == '.engine':
            if str(device) == 'cpu':
                raise ValueError('TensorRT engines require a compatible NVIDIA GPU.')
            import tensorrt  # noqa: F401 - prevent automatic installation by the backend
        if self.ext == '.onnx':
            import onnxruntime
            if (str(device).startswith('cuda') or str(device).isdigit()) and (
                    'CUDAExecutionProvider' not in onnxruntime.get_available_providers()):
                raise ValueError('ONNX Runtime has no CUDA provider. Choose CPU or a native GPU checkpoint.')
        source = [frames] if isinstance(frames, np.ndarray) else list(frames)
        n = len(source)
        if not self.dynamic:
            source += [source[-1]] * (self.max_batch - n)
            kwargs.update(imgsz=self.info['imgsz'], rect=False)
        kwargs['half'] = bool(self.info.get('args', {}).get('half', False))
        return self.backend.predict(source, device=device, batch=len(source), **kwargs)[:n]


class TorchvisionModel:
    """Torchvision R-CNN inference from named state dictionaries, without fetching backbone weights."""
    max_batch = 4

    def __init__(self, path):
        import torch
        from torchvision.models import detection
        obj = torch.load(path, map_location='cpu', weights_only=True)
        if not isinstance(obj, dict):
            raise ValueError('Expected a Torchvision R-CNN state dictionary.')
        state = obj.get('state_dict', obj.get('model_state_dict', obj))
        if not isinstance(state, dict):
            raise ValueError('Expected a Torchvision R-CNN state dictionary.')
        if state and all(k.startswith('module.') for k in state):
            state = {k[7:]: v for k, v in state.items()}
        cls = state.get('roi_heads.box_predictor.cls_score.weight')
        kpt = state.get('roi_heads.keypoint_predictor.kps_score_lowres.bias')
        if cls is None or 'roi_heads.mask_predictor.mask_fcn_logits.weight' in state:
            raise ValueError('Expected a Faster R-CNN or Keypoint R-CNN .pth checkpoint.')
        self.task = 'pose' if kpt is not None else 'detect'
        if kpt is not None:
            default = 'keypointrcnn_resnet50_fpn'
        elif 'backbone.body.0.0.weight' in state:
            default = 'fasterrcnn_mobilenet_v3_large_fpn'
        elif 'roi_heads.box_head.0.0.weight' in state:
            default = 'fasterrcnn_resnet50_fpn_v2'
        else:
            default = 'fasterrcnn_resnet50_fpn'
        self.arch = obj.get('arch', default)
        if self.arch not in ('fasterrcnn_resnet50_fpn', 'fasterrcnn_resnet50_fpn_v2',
                             'fasterrcnn_mobilenet_v3_large_fpn', 'fasterrcnn_mobilenet_v3_large_320_fpn',
                             'keypointrcnn_resnet50_fpn'):
            raise ValueError('Unsupported Torchvision R-CNN architecture.')
        opts = dict(weights=None, weights_backbone=None, num_classes=len(cls))
        self.kpt_names = obj.get('kpt_names')
        if isinstance(self.kpt_names, (list, tuple)):
            self.kpt_names = {i: self.kpt_names for i in range(1, len(cls))}
        if kpt is not None:
            self.kpt_shape = [len(kpt), 2]
            opts['num_keypoints'] = len(kpt)
            if len(kpt) == 17 and self.kpt_names is None and len(cls) == 2:
                self.kpt_names = {1: detection.KeypointRCNN_ResNet50_FPN_Weights.DEFAULT.meta['keypoint_names']}
        self.net = getattr(detection, self.arch)(**opts)
        self.net.load_state_dict(state, strict=True)
        self.net.eval()
        labels = obj.get('names', {})
        if isinstance(labels, (tuple, list)):
            labels = dict(enumerate(labels))
        if not labels and len(cls) == 91:
            labels = dict(enumerate(detection.FasterRCNN_ResNet50_FPN_Weights.DEFAULT.meta['categories']))
        if not labels and len(cls) == 2 and kpt is not None and len(kpt) == 17:
            labels = {1: 'person'}
        self.names = {i: str(labels.get(i, labels.get(str(i), f'class_{i}'))) for i in range(1, len(cls))}

    def predict(self, frames, *, device='cpu', conf=.25, iou=.7, max_det=300, imgsz=800, classes=None, **kwargs):
        import torch
        from inference.inference_engine import _ResultProxy
        from core.pose import encode, make_pose, names_for
        if str(device).isdigit():
            device = 'cuda:' + str(device)
        if isinstance(frames, np.ndarray):
            frames = [frames]
        self.net.to(device)
        self.net.transform.min_size = (int(imgsz),)
        self.net.transform.max_size = int(imgsz)
        heads = self.net.roi_heads
        heads.score_thresh, heads.nms_thresh = float(conf), float(iou)
        heads.detections_per_img = int(max_det)
        with torch.inference_mode():
            inputs = [torch.from_numpy(im[..., ::-1].copy()).permute(2, 0, 1).to(device).float()/255 for im in frames]
            predictions = self.net(inputs)
        names = names_for(self)
        for output in predictions:
            labels = output['labels'].cpu().numpy()
            keep = np.isin(labels, classes) if classes is not None else np.ones(len(labels), bool)
            xyxy = output['boxes'].cpu().numpy()[keep]
            wh = xyxy[:, 2:] - xyxy[:, :2]
            data = dict(xywh=np.column_stack((xyxy[:, :2] + wh/2, wh)), cls=labels[keep],
                        conf=output['scores'].cpu().numpy()[keep], id=None)
            if 'keypoints' in output:
                points = output['keypoints'].cpu().numpy()[keep]
                logits = output['keypoints_scores'].cpu().numpy()[keep]
                data['pose_json'] = []
                for label, xy, scores in zip(labels[keep], points, logits):
                    # Heatmap logits are not calibrated probabilities. Keep them separately.
                    pose = make_pose(xy[:, :2], names.get(str(label)), 'torchvision')
                    for node, score in zip(pose['nodes'].values(), scores):
                        node['logit'] = float(score)
                    data['pose_json'].append(encode(pose))
            yield _ResultProxy(data)
