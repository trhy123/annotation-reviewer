"""ROI inference in InferenceWorker only; importing this module loads no model."""
import math

import cv2
from media.video_frame_reader import OrdinalVideoCapture
import numpy as np


def refine_roi(model, image, box, class_name, *, device, half=False, class_names=None, region=None, pose_target=None):
    """Return a nearby same-class box, or None to retain the manual point."""
    height, width = image.shape[:2]
    x, y, w, h = (float(box[key]) for key in ("x", "y", "w", "h"))
    if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0:
        raise ValueError("Invalid ROI seed box")
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("ROI seed is outside the source video")
    names = model.names if class_names is None else class_names
    names = names.items() if isinstance(names, dict) else enumerate(names)
    classes = [int(key) for key, value in names if str(value).casefold() == str(class_name).strip().casefold()]
    if not classes:
        return None
    radius = max(24, int(math.ceil(max(w, h) * 3)))
    left, top = max(0, int(x) - radius), max(0, int(y) - radius)
    right, bottom = min(width, int(x) + radius + 1), min(height, int(y) + radius + 1)
    crop = image[top:bottom, left:right]
    if region and region.mask_input:
        crop = region.masked(crop, left=left, top=top)
    predict = {}
    if pose_target:
        # Preserve the training scale when inference is restricted to a local crop.
        side = pose_target.get('imgsz', 0)
        if side:
            predict['imgsz'] = max(256,32*math.ceil(side*max(crop.shape[:2])/max(width,height)/32))
    results = model.predict(crop, device=device, half=half, classes=classes, conf=.25, verbose=False, **predict)
    candidates = []
    for result in results:
        if result.boxes is None:
            continue
        coordinates = result.boxes.xyxy.cpu().numpy()
        scores = result.boxes.conf.cpu().numpy()
        labels = result.boxes.cls.cpu().numpy()
        poses = None
        if pose_target or region and region.keypoint:
            from core.pose import names_for
            from inference.model_adapters import result_poses
            poses = result_poses(result, names_for(model))
        for i, (bounds, confidence, label) in enumerate(zip(coordinates, scores, labels)):
            if int(label) not in classes or not np.isfinite(bounds).all() or not math.isfinite(float(confidence)):
                continue
            x1, y1, x2, y2 = map(float, bounds)
            x1, x2 = np.clip([x1 + left, x2 + left], left, right)
            y1, y2 = np.clip([y1 + top, y2 + top], top, bottom)
            if x2 <= x1 or y2 <= y1:
                continue
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            distance = math.hypot(cx - x, cy - y)
            contains = x1 <= x <= x2 and y1 <= y <= y2
            if not contains and distance > max(6, math.hypot(w, h) * 1.5):
                continue
            candidate = dict(x=float(cx), y=float(cy), w=float(x2-x1), h=float(y2-y1),
                             assist_confidence=float(confidence))
            if region:
                local = region.anchor_point(poses[i]) if poses is not None else None
                if local:
                    candidate['roi_point'] = [local[0] + left, local[1] + top]
                if not region.group(candidate.get('roi_point', (cx, cy))):
                    continue
            if pose_target:
                from core.pose import decode, encode
                pose = decode(poses[i]) if poses is not None else {}
                if not pose:
                    continue
                for node in pose['nodes'].values():
                    if node.get('x') is not None:
                        node['x'] += left
                        node['y'] += top
                candidate['pose_json'] = encode(pose)
                candidates.append(candidate)
            else:
                candidates.append(((not contains, distance, -float(confidence)), candidate))
    if pose_target:
        from tracking.pose_tracking import choose_instance
        return choose_instance(candidates, pose_target['previous'], pose_target['radius'],
                               motion=pose_target.get('motion',(0.,0.)), previous_box=pose_target.get('previous_box'),
                               keys=pose_target.get('keys'))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def serve_roi(model, requests, emit, *, device, half=False, class_names=None):
    """One serial request at a time; the GUI owns the single latest waiting slot."""
    import json

    capture, path, capture_mode = None, None, None
    region = region_key = None
    try:
        names = model.names if class_names is None else class_names
        emit("roi_ready", protocol=1, device=str(device), half=half,
             classes=list(names.values()) if isinstance(names, dict) else list(names))
        for line in requests:
            request = {}
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    request = {}
                    raise ValueError("ROI request must be a JSON object")
                if request.get("action") == "shutdown":
                    break
                if request.get("action") != "refine":
                    raise ValueError("Unknown ROI action")
                preview = 'picture_seconds' in request
                if request["path"] != path or preview != capture_mode or (preview and request['picture_seconds'] == 0):
                    if capture is not None:
                        capture.release()
                    path = request["path"]
                    capture = cv2.VideoCapture(path) if preview else OrdinalVideoCapture(path)
                    capture_mode = preview
                frame = int(request["frame"])
                if frame < 1:
                    raise ValueError("Frame numbers start at 1")
                if preview:
                    seconds = float(request['picture_seconds'])
                    if not math.isfinite(seconds) or seconds < 0:
                        raise ValueError('Invalid picture timestamp')
                    if seconds > 0:
                        capture.set(cv2.CAP_PROP_POS_MSEC, max(0., seconds-.5)*1000)
                else:
                    capture.set(cv2.CAP_PROP_POS_FRAMES, frame - 1)
                ok, image = capture.read()
                if preview:
                    while ok and capture.get(cv2.CAP_PROP_POS_MSEC)/1000 < seconds-.00001:
                        ok, image = capture.read()
                    if ok and abs(capture.get(cv2.CAP_PROP_POS_MSEC)/1000-seconds) > .00001:
                        raise RuntimeError('ROI decoder could not verify the selected preview picture')
                if not ok:
                    raise RuntimeError(f"Cannot decode frame {frame}")
                config = request.get('inference_roi')
                profiles = request.get('pose_profiles', {})
                key = (path, image.shape[:2], config, profiles)
                if key != region_key:
                    from core.inference_roi import Region
                    from core.pose import validate_profiles
                    region = (Region(config, image.shape[1], image.shape[0], validate_profiles(profiles))
                              if config and config.get('enabled') else None)
                    region_key = key
                box = refine_roi(model, image, request["box"], request["class_name"], device=device,
                                 half=half, class_names=class_names, region=region.at(frame) if region else None,
                                 pose_target=request.get('pose_target'))
                emit("roi_result", request_id=request["request_id"], box=box,
                     device=str(getattr(model, "device", device)))
            except Exception as exc:
                emit("roi_result", request_id=request.get("request_id"), box=None, error=str(exc))
    finally:
        if capture is not None:
            capture.release()
