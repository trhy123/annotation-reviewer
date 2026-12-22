"""Checkpoint metadata and upstream options; no GUI or file writes."""
from pathlib import Path
import hashlib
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
    if getattr(model, 'task', None) == 'pose' or getattr(model, 'arch', None):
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


def input_geometry(model, height, width, requested):
    if getattr(model, 'nets', None):
        spec = model.nets[0].spec
        stride = spec['stride']
        extent = (spec['height'] or height, spec['width'] or width)
        size = [math.ceil(int(side * spec['scale']) / stride) * stride for side in extent]
        return dict(upstream_imgsz=size, upstream_rect=False,
                    crop_size=model.nets[-1].spec['crop'], input_scale=spec['scale'])
    if getattr(model, 'dynamic', None) is False:
        return dict(upstream_imgsz=model.info['imgsz'], upstream_rect=False)
    return dict(upstream_imgsz=int(requested), upstream_rect=True)


def model_identity(path):
    # A SLEAP pair has the same ordered inputs whichever checkpoint the user selected.
    path = Path(path).resolve()
    paths = [path]
    if path.suffix.lower() == '.ckpt':
        from inference.sleap_bridge import checkpoint_paths
        paths = [src for ck in checkpoint_paths(path) for src in (ck, ck.with_name('training_config.yaml'))]
    files = {}
    for src in paths:
        digest = hashlib.sha256()
        with src.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        files[str(src)] = digest.hexdigest()
    result = dict(sha256=files[str(path)], size_bytes=path.stat().st_size)
    if len(files) > 1:
        result['sleap_files'] = files
        result['pose_model_id'] = hashlib.sha256(''.join(files.values()).encode('ascii')).hexdigest()
    return result


def read_model_metadata(path):
    from ultralytics import YOLO
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    from inference.model_adapters import load_model, UltralyticsExport, TorchvisionModel
    model = load_model(str(path), YOLO)
    if isinstance(model, UltralyticsExport):
        result = dict(family='Ultralytics ' + path.suffix[1:], task=model.task,
                      input_size=None if model.dynamic else model.info.get('imgsz'), batch=model.max_batch,
                      backend='ultralytics_export',
                      end2end=bool(model.info.get('end2end')))
    elif isinstance(model, TorchvisionModel):
        result = dict(family=model.arch, task=model.task, backend='torchvision')
    elif hasattr(model, 'nets'):
        stages = [n.spec['kind'] for n in model.nets]
        result = dict(family='SLEAP U-Net', task=model.task, stages=stages,
                      scale=model.nets[0].spec['scale'], crop_size=model.nets[-1].spec['crop'])
    else:
        result = {**checkpoint_metadata(model.ckpt or {}, model.model), 'task': model.task}
    result['class_names'] = model.names
    if result['task'] == 'pose':
        from core.pose import names_for
        result['pose_names'] = names_for(model)
        identity = model_identity(path)
        result['pose_model_id'] = identity.get('pose_model_id', identity['sha256'])
    return result
