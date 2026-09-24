"""ROI inference in DetectionWorker only; importing this module loads no model."""
import math

import cv2
from video_frame_reader import OrdinalVideoCapture
import numpy as np


def refine_roi(model, image, box, class_name, *, device, half=False):
    """Return a nearby same-class box, or None to retain the manual point."""
    height, width = image.shape[:2]
    x, y, w, h = (float(box[key]) for key in ("x", "y", "w", "h"))
    if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0:
        raise ValueError("Invalid ROI seed box")
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("ROI seed is outside the source video")
    names = model.names
    names = names.items() if isinstance(names, dict) else enumerate(names)
    classes = [int(key) for key, value in names if str(value).casefold() == str(class_name).strip().casefold()]
    if not classes:
        return None
    radius = max(24, int(math.ceil(max(w, h) * 3)))
    left, top = max(0, int(x) - radius), max(0, int(y) - radius)
    right, bottom = min(width, int(x) + radius + 1), min(height, int(y) + radius + 1)
    results = model.predict(image[top:bottom, left:right], device=device, half=half,
                            classes=classes, conf=.25, verbose=False)
    candidates = []
    for result in results:
        if result.boxes is None:
            continue
        coordinates = result.boxes.xyxy.cpu().numpy()
        scores = result.boxes.conf.cpu().numpy()
        labels = result.boxes.cls.cpu().numpy()
        for bounds, confidence, label in zip(coordinates, scores, labels):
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
            candidates.append(((not contains, distance, -float(confidence)),
                               dict(x=float(cx), y=float(cy), w=float(x2-x1), h=float(y2-y1),
                                    assist_confidence=float(confidence))))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def serve_roi(model, requests, emit, *, device, half=False):
    """One serial request at a time; the GUI owns the single latest waiting slot."""
    import json

    capture, path = None, None
    try:
        names = model.names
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
                if request["path"] != path:
                    if capture is not None:
                        capture.release()
                    path = request["path"]
                    capture = OrdinalVideoCapture(path)
                frame = int(request["frame"])
                if frame < 1:
                    raise ValueError("Frame numbers start at 1")
                capture.set(cv2.CAP_PROP_POS_FRAMES, frame - 1)
                ok, image = capture.read()
                if not ok:
                    raise RuntimeError(f"Cannot decode frame {frame}")
                box = refine_roi(model, image, request["box"], request["class_name"], device=device, half=half)
                emit("roi_result", request_id=request["request_id"], box=box,
                     device=str(getattr(model, "device", device)))
            except Exception as exc:
                emit("roi_result", request_id=request.get("request_id"), box=None, error=str(exc))
    finally:
        if capture is not None:
            capture.release()
