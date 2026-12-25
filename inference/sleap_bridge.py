"""Inference for SLEAP-NN U-Net confidence maps in the Reviewer's own worker."""
from pathlib import Path
import re

import numpy as np

_FORMAT = 'annotation-reviewer.sleap-unet.v1'


def _config(path):
    import yaml
    config = path.with_name('training_config.yaml')
    if not config.is_file():
        raise ValueError('SLEAP .ckpt requires its training_config.yaml. A packed .arpose includes it.')
    cfg = yaml.safe_load(config.read_text(encoding='utf-8-sig'))
    data = cfg['data_config']
    model = cfg['model_config']
    unet = model['backbone_config'].get('unet')
    heads = {k: v for k, v in model['head_configs'].items() if v}
    if not unet or unet.get('stacks', 1) != 1 or unet.get('stem_stride') or not unet.get('up_interpolate'):
        raise ValueError('Supported SLEAP backbone: single-stack U-Net with bilinear upsampling and no stem.')
    if len(heads) != 1 or next(iter(heads)) not in ('centroid', 'centered_instance', 'single_instance'):
        raise ValueError('Choose a SLEAP centroid, centered-instance pair or single-instance confidence map model.')
    kind = next(iter(heads))
    head = heads[kind]['confmaps']
    sk = data['skeletons'][0]
    names = head.get('part_names') or [n['name'] for n in sk['nodes']]
    edges = [[e['source']['name'], e['destination']['name']] for e in sk.get('edges', ())]
    anchor = head.get('anchor_part')
    nodes = [n['name'] for n in sk['nodes']]
    if not nodes or len(set(nodes)) != len(nodes) or (anchor and anchor not in nodes):
        raise ValueError('Invalid SLEAP skeleton or anchor.')
    if kind != 'centroid' and (len(names) != len(set(names)) or not set(names) <= set(nodes)):
        raise ValueError('Keypoint names do not match the skeleton.')
    skeleton = (sorted(nodes), sorted(edges), anchor)
    return kind, skeleton, names, edges, data, unet, head


def _stage(path):
    import torch
    kind, _, names, edges, data, unet, head = _config(path)
    if kind == 'centroid':
        names, edges = ['centroid'], []
    prep = data['preprocessing']
    state = torch.load(path, map_location='cpu', weights_only=True)['state_dict']
    # Only save model tensors and decoding parameters. Never copy labels, paths or optimizer state.
    return dict(kind=kind, state=state, names=names, edges=edges, scale=float(prep['scale']),
                height=prep.get('max_height'), width=prep.get('max_width'), crop=prep.get('crop_size'),
                grayscale=bool(prep.get('ensure_grayscale')), stride=int(unet['max_stride']),
                output_stride=int(head['output_stride']), sigmoid=bool(head.get('use_sigmoid_activation')))


def checkpoint_paths(checkpoint):
    path = Path(checkpoint).resolve()
    pair = [path.parent.parent / name / path.name for name in ('centroid', 'centered_instance')]
    return pair if path in pair and all(p.is_file() for p in pair) else [path]


def selected_checkpoints(sources):
    """Resolve a run, config or explicit checkpoints. Never guess between competing runs."""
    def preferred(folder):
        best = folder / 'best.ckpt'
        if best.is_file():
            return best
        found = list(folder.glob('*.ckpt'))
        if len(found) != 1:
            raise ValueError(f'Choose the exact checkpoint in {folder}.')
        return found[0]

    paths = [Path(p).resolve() for p in sources]
    if len(paths) == 1:
        src = paths[0]
        if src.name == 'training_config.yaml' and src.is_file():
            src = src.parent
        if src.is_dir():
            if (src / 'training_config.yaml').is_file():
                paths = [preferred(src)]
                kind = _config(paths[0])[0]
                if kind in ('centroid', 'centered_instance'):
                    other = 'centroid' if kind == 'centered_instance' else 'centered_instance'
                    for cfg in src.parent.glob('*/training_config.yaml'):
                        if cfg.parent != src and _config(cfg)[0] == other:
                            paths.append(preferred(cfg.parent))
            else:
                paths = [preferred(c.parent) for c in src.glob('*/training_config.yaml')]
        else:
            paths = checkpoint_paths(src)
    if not 1 <= len(paths) <= 2 or any(p.suffix.lower() != '.ckpt' or not p.is_file() for p in paths):
        raise ValueError('Select one SLEAP run or a specific pair of checkpoints.')
    stages = {}
    for path in paths:
        kind, skeleton = _config(path)[:2]
        if kind in stages:
            raise ValueError(f'Duplicate SLEAP stage: {kind}.')
        stages[kind] = path, skeleton
    if len(stages) == 1 and 'centered_instance' not in stages:
        return paths
    if set(stages) != {'centroid', 'centered_instance'}:
        raise ValueError('Centered-instance needs a matching centroid checkpoint.')
    first, second = stages['centroid'], stages['centered_instance']
    if first[1] != second[1]:
        raise ValueError('SLEAP skeletons or anchor parts do not match.')
    return [first[0], second[0]]


def load_stages(checkpoint):
    import torch
    path = None if isinstance(checkpoint, (list, tuple)) else Path(checkpoint).resolve()
    if path and path.suffix.lower() == '.arpose':
        obj = torch.load(path, map_location='cpu', weights_only=True)
        if not isinstance(obj, dict) or obj.get('format') != _FORMAT:
            raise ValueError('Unsupported Reviewer pose package.')
        stages = obj['stages']
    else:
        stages = [_stage(p) for p in selected_checkpoints([path] if path else checkpoint)]
    kinds = [s['kind'] for s in stages]
    if kinds not in (['centroid'], ['single_instance'], ['centroid', 'centered_instance']):
        raise ValueError('Centered-instance needs a matching centroid checkpoint in a sibling centroid folder.')
    if len(stages) == 2 and not stages[1].get('crop'):
        raise ValueError('Missing centered-instance crop size.')
    return stages


def pack_model(checkpoint, destination):
    import torch
    stages = load_stages(checkpoint)
    for stage in stages:
        _UNet(stage)
    with Path(destination).open('xb') as output:
        torch.save(dict(format=_FORMAT, stages=stages), output)


class _UNet:
    """Resolve ordered convolution groups from SLEAP-NN's named tensors."""
    def __init__(self, stage):
        self.spec = stage
        state = stage['state']
        self.layers = {}
        for key in sorted(state):
            if not key.endswith('.weight'):
                continue
            block = re.match(r'model\.backbone\.(encoders|decoders)\.0\.\w+_stack\.(\d+)\.blocks\.', key)
            if block:
                group = block[1], int(block[2])
            elif key.startswith('model.backbone.middle_blocks.'):
                group = 'middle'
            elif key.startswith('model.head_layers.0.') and 'ConfmapsHead' in key:
                group = 'head'
            else:
                raise ValueError(f'Unsupported SLEAP layer {key}.')
            weight, bias = state[key], state[key.removesuffix('weight') + 'bias']
            if weight.ndim != 4 or weight.shape[0] != len(bias):
                raise ValueError('Invalid SLEAP convolution.')
            self.layers.setdefault(group, []).append((weight, bias))
        stride = stage['stride']
        self.levels = stride.bit_length() - 1
        self.up = self.levels - (stage['output_stride'].bit_length() - 1)
        if (self.levels < 1 or 2 ** self.levels != stride or not 0 <= self.up <= self.levels or
                2 ** (self.levels - self.up) != stage['output_stride'] or
                any(('encoders', i) not in self.layers for i in range(self.levels)) or
                any(('decoders', i) not in self.layers for i in range(self.up)) or
                len(self.layers.get('head', [])) != 1 or len(self.layers['head'][0][1]) != len(stage['names']) or
                len(state) != 2 * sum(map(len, self.layers.values()))):
            raise ValueError('SLEAP configuration and weights do not match a supported U-Net.')

    def to(self, device):
        for k, layers in self.layers.items():
            self.layers[k] = [(w.to(device), b.to(device)) for w, b in layers]

    def __call__(self, image):
        import torch
        from torch.nn import functional as F
        from torchvision.transforms.v2.functional import resize, rgb_to_grayscale
        if self.spec['grayscale']:
            image = rgb_to_grayscale(image)
        h, w = image.shape[-2:]
        scale, stride = self.spec['scale'], self.spec['stride']
        if scale != 1:
            image = resize(image, [int(h * scale), int(w * scale)])
        h, w = image.shape[-2:]
        device = self.layers['head'][0][0].device
        x = F.pad(image.to(device), (0, -w % stride, 0, -h % stride)).float().div_(255)

        def block(value, key):
            for weight, bias in self.layers.get(key, ()):
                value = F.relu(F.conv2d(value, weight, bias, padding='same'))
            return value

        skips = []
        for i in range(self.levels):
            x = block(x, ('encoders', i))
            skips.append(x)
            x = F.max_pool2d(x, 2)
        x = block(x, 'middle')
        for i in range(self.up):
            x = F.interpolate(x, scale_factor=2, mode='bilinear', align_corners=False)
            x = block(torch.cat((skips.pop(), x), dim=1), ('decoders', i))
        output = F.conv2d(x, *self.layers['head'][0])
        return output.sigmoid() if self.spec['sigmoid'] else output


def _refine(maps, frames, channels, y, x):
    """Integral refinement of each integer peak over a zero-padded 5x5 patch."""
    import torch
    from torch.nn import functional as F
    delta = torch.arange(5, device=maps.device)
    iy = y[:, None, None] + delta[:, None]
    ix = x[:, None, None] + delta
    patch = F.pad(maps, (2, 2, 2, 2))[frames[:, None, None], channels[:, None, None], iy, ix]
    total = patch.sum((1, 2))
    return torch.stack((x + (patch * (delta - 2)).sum((1, 2)) / total,
                        y + (patch * (delta[:, None] - 2)).sum((1, 2)) / total), dim=-1)


def _keypoints(net, images, threshold):
    import torch
    maps = net(images)
    n, k, _, width = maps.shape
    scores, indices = maps.flatten(2).max(-1)
    ids = torch.arange(n * k, device=maps.device)
    indices = indices.flatten()
    xy = _refine(maps, ids // k, ids % k, indices // width, indices % width).view(n, k, 2)
    xy *= net.spec['output_stride'] / net.spec['scale']
    xy[scores < threshold] = float('nan')
    return xy, scores.masked_fill(scores < threshold, 0)


def _centroids(net, images, threshold, limit):
    import torch
    from torch.nn import functional as F
    maps = net(images)
    h, w = maps.shape[-2:]
    padded = F.pad(maps, (1, 1, 1, 1), value=-float('inf'))
    peaks = maps > threshold
    for i in range(3):
        for j in range(3):
            if (i, j) != (1, 1):
                peaks &= maps > padded[:, :, i:i+h, j:j+w]
    b, c, y, x = peaks.nonzero(as_tuple=True)
    values = maps[b, c, y, x]
    if len(b) > limit:
        selected = []
        for frame in range(len(images)):
            ids = (b == frame).nonzero().flatten()
            selected.append(ids[values[ids].topk(limit).indices] if len(ids) > limit else ids)
        keep = torch.cat(selected)
        b, c, y, x, values = (t[keep] for t in (b, c, y, x, values))
    xy = _refine(maps, b, c, y, x) * (net.spec['output_stride'] / net.spec['scale'])
    valid = xy.isfinite().all(-1)
    return b[valid], xy[valid], values[valid]


def _crops(images, sample, corner, width, height):
    """Match the integer crop origin while preserving fractional offsets for decoding."""
    import torch
    half = corner.new_tensor([width // 2, height // 2])
    start = (corner + half).long() - half.long()
    x = start[:, 0, None, None] + torch.arange(width, device=images.device)
    y = start[:, 1, None, None] + torch.arange(height, device=images.device)[:, None]
    h, w = images.shape[-2:]
    crops = images[sample[:, None, None], :, y.clamp(0, h-1), x.clamp(0, w-1)]
    outside = (x < 0) | (x >= w) | (y < 0) | (y >= h)
    return crops.masked_fill(outside[..., None], 0).permute(0, 3, 1, 2).contiguous()


class SleapModel:
    task = 'pose'
    predictor = None
    names = {0: 'instance'}
    max_batch = 4

    def __init__(self, path):
        self.nets = [_UNet(stage) for stage in load_stages(path)]
        self.kpt_names = {0: self.nets[-1].spec['names']}

    def infer(self, frames, device, conf, max_det):
        import torch
        from torch.nn import functional as F
        from torchvision.transforms.v2.functional import resize
        for net in self.nets:
            net.to(device)
        # V2 CPU uint8 resize matches SLEAP's rounding before transfer to the GPU.
        images = torch.from_numpy(np.stack(frames)[..., ::-1].copy()).permute(0, 3, 1, 2).contiguous()
        first = self.nets[0]
        h, w = images.shape[-2:]
        mh, mw = first.spec['height'] or h, first.spec['width'] or w
        scale = min(mh / h, mw / w)
        if (mh, mw) != (h, w):
            nh, nw = round(h * scale), round(w * scale)
            images = F.pad(resize(images, (nh, nw)), (0, mw-nw, 0, mh-nh))
        results = [[] for _ in frames]
        centers = None
        if first.spec['kind'] == 'single_instance':
            points, scores = _keypoints(first, images, conf)
            ids = torch.arange(len(images), device=device)
            confidence = scores.mean(-1)
        else:
            ids, centers, confidence = _centroids(first, images, conf, max_det)
            if not len(ids):
                return results
            if len(self.nets) == 1:
                points, scores = centers[:, None], confidence[:, None]
            else:
                net = self.nets[1]
                side = int(net.spec['crop'])
                images = images.to(device)
                corner = centers - side / 2 + 0.5
                # SLEAP derives the integer extent for the batch from its first floating box.
                # At an fp32 rounding boundary it can be one pixel shorter than the nominal crop.
                size = (centers[0] + side / 2 - 0.5 - corner[0]).long() + 1
                width, height = size.tolist()
                batches = []
                for idx in range(0, len(ids), 16):
                    sl = slice(idx, idx + 16)
                    crops = _crops(images, ids[sl], corner[sl], width, height)
                    xy, vals = _keypoints(net, crops, conf)
                    batches.append((xy + corner[sl, None], vals))
                points, scores = (torch.cat(group) for group in zip(*batches))
            centers = (centers / scale).tolist()
        spec = self.nets[-1].spec
        data = torch.cat((points / scale, scores[..., None]), dim=-1).cpu().numpy()
        for i, (idx, score) in enumerate(zip(ids.tolist(), confidence.tolist())):
            results[idx].append(dict(points=data[i], names=spec['names'], edges=spec['edges'],
                                     score=score, centroid=centers[i] if centers is not None else None))
        return results

    def predict(self, frames, *, device='cpu', conf=.2, max_det=300, **kwargs):
        import torch
        from inference.inference_engine import _ResultProxy
        if isinstance(frames, np.ndarray):
            frames = [frames]
        if str(device).isdigit():
            device = 'cuda:' + str(device)
        with torch.inference_mode():
            results = self.infer(frames, device, conf, int(max_det))
        return [_ResultProxy(payload(instances)) for instances in results]


def payload(instances):
    from core.pose import make_pose, encode
    boxes, scores, poses = [], [], []
    for inst in instances:
        pts = np.asarray(inst['points'],dtype=float)
        good = pts[np.isfinite(pts[:,:2]).all(axis=1),:2]
        if not len(good):
            # A confident centroid can still be useful for reviewing a completely occluded pose.
            if inst.get('centroid') is None:
                continue
            good = np.asarray(inst['centroid'], dtype=float).reshape(1, 2)
        lo,hi = good.min(axis=0),good.max(axis=0)
        boxes.append([*((hi+lo)/2),*np.maximum((hi-lo)*1.25,8.)])
        scores.append(inst['score'])
        pose = make_pose(pts,inst['names'],inst.get('origin','sleap'),inst['edges'])
        if inst.get('visible') is not None:
            for node, visible in zip(pose['nodes'].values(), inst['visible']):
                if not visible and node['x'] is not None:
                    node['state'] = 'occluded'
        pose.update(box_source='derived',centroid=inst.get('centroid'),instance_score=inst['score'])
        if inst.get('track') is not None:
            pose['track'] = inst['track']
        poses.append(encode(pose))
    return dict(xywh=np.asarray(boxes,dtype=np.float32).reshape(-1,4),id=None,
                cls=np.zeros(len(boxes),np.float32),conf=np.asarray(scores,np.float32),pose_json=poses)
