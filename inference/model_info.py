"""Checkpoint metadata and upstream options; no GUI or file writes."""
from pathlib import Path
import math
import re


def rounded_imgsz(value):
    return max(32, min(8192, int(math.floor(float(value) / 32 + .5)) * 32))


def model_capabilities(model):
    network = getattr(model, 'model', model)
    layers = getattr(network, 'model', [])
    head = layers[-1] if len(layers) else None
    supported = bool(getattr(head, 'end2end', False) or hasattr(head, 'one2one_cv2'))
    return supported, bool(getattr(network, 'end2end', False))


def prediction_options(model, nms=None, augment=False, agnostic_nms=False):
    from ultralytics.cfg import DEFAULT_CFG_DICT
    supported, _ = model_capabilities(model)
    if nms is False and not supported:
        raise ValueError('NMS=False requires a model with a native NMS-free detection head.')
    result = dict(rect=True, augment=bool(augment), agnostic_nms=bool(agnostic_nms))
    if nms is not None:
        # Older releases use end2end; their nms argument only controls export.
        if 'end2end' in DEFAULT_CFG_DICT:
            result['end2end'] = not nms
        else:
            result['nms'] = bool(nms)
    return result


def inference_class_names(model, configured):
    """Pose checkpoints carry their own class labels."""
    if getattr(model, 'task', None) == 'pose':
        return getattr(model, 'names', None) or configured
    return configured


def checkpoint_metadata(ckpt, network):
    args = ckpt.get('train_args') or {}
    yaml = getattr(network, 'yaml', {}) or {}
    family = 'Unknown'
    for value in (yaml.get('yaml_file'), args.get('model')):
        match = re.search(r'yolo(\d+)([nslmx])?', str(value or ''), re.I)
        if match:
            family = 'YOLO' + match[1] + (match[2] or str(yaml.get('scale') or ''))
            break
    results = ckpt.get('train_results') or {}
    elapsed = []
    for value in results.get('time', []):
        try:
            value = float(value)
            if math.isfinite(value) and value >= 0:
                elapsed.append(value)
        except (ValueError, TypeError):
            pass
    duration = None
    if elapsed:
        # CSV time is cumulative seconds per training session, not epoch duration.
        seconds = elapsed[-1] + sum(a for a, b in zip(elapsed, elapsed[1:]) if b < a)
        minutes = int(seconds // 60)
        duration = f'{minutes // 60} h {minutes % 60} min'
    supported, end2end = model_capabilities(type('Model', (), {'model': network})())
    epoch = ckpt.get('epoch')
    return dict(family=family, training_imgsz=args.get('imgsz'), saved_date=ckpt.get('date'),
        checkpoint_epoch=epoch if isinstance(epoch, int) and epoch >= 0 else None,
        logged_epoch=(results.get('epoch') or [None])[-1], training_time=duration,
        train_args=args, supports_nms_free=supported, end2end=end2end)


def read_model_metadata(path):
    from ultralytics import YOLO
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    if path.suffix.lower()=='.ckpt':
        from inference.sleap_bridge import stages
        return dict(family='SLEAP',task='pose',stages=[str(p) for p in stages(path)])
    if path.suffix.lower() != '.pt':
        raise ValueError('Training metadata is available for trusted Ultralytics .pt checkpoints only.')
    model = YOLO(str(path))
    result = {**checkpoint_metadata(model.ckpt or {}, model.model), 'task': getattr(model, 'task', None)}
    if result['task']=='pose':
        from core.pose import names_for
        result['pose_names'] = names_for(model)
    return result
