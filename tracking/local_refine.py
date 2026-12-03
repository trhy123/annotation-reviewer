"""Edge provider runs in TrackingWorker; YOLO uses yolo_client/yolo_roi IPC.

Providers return a source-pixel center box or None (keep the immediate box).
Never import/load a detection model in the GUI process.
"""
import cv2
import numpy as np


def bounded_assist_box(candidate, seed, image_width, image_height, anchor=None):
    """Keep the specified point inside a nearby, bounded refinement."""
    from .tracking_models import centered_box
    import math
    if not all(math.isfinite(float(candidate[k])) for k in ('x', 'y', 'w', 'h')):
        return None
    width, height = float(candidate['w']), float(candidate['h'])
    if width <= 0 or height <= 0 or width > max(8., seed['w']*2) or height > max(8., seed['h']*2):
        return None
    dx, dy = candidate['x']-seed['x'], candidate['y']-seed['y']
    if abs(dx) > width/2 or abs(dy) > height/2:
        return None
    if abs(dx) > max(2., seed['w']*.5) or abs(dy) > max(2., seed['h']*.5):
        return None
    box = centered_box(candidate['x'], candidate['y'], width, height, image_width, image_height,
                       allow_outside=True)
    if abs(box['x']-seed['x']) > box['w']/2 or abs(box['y']-seed['y']) > box['h']/2:
        return None
    if anchor is not None and (abs(box['x']-anchor[0]) > box['w']/2 or abs(box['y']-anchor[1]) > box['h']/2):
        return None
    return box


class EdgeAssist:
    def refine(self, image, box):
        if not (0 <= box["x"] < image.shape[1] and 0 <= box["y"] < image.shape[0]):
            return None
        radius = int(max(box["w"], box["h"]) * 1.5) + 3
        left, top = max(0, int(box["x"]) - radius), max(0, int(box["y"]) - radius)
        roi = image[top:int(box["y"]) + radius + 1, left:int(box["x"]) + radius + 1]
        lab = cv2.cvtColor(roi, cv2.COLOR_BGR2LAB).astype(float)
        sx, sy = int(box["x"]) - left, int(box["y"]) - top
        distance = np.linalg.norm(lab - lab[sy, sx], axis=2)
        mask = (distance < 28).astype(np.uint8)
        mask[cv2.Canny(roi, 60, 140) > 0] = 0
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        label = labels[sy, sx]
        if label == 0:
            return None
        x, y, w, h, area = stats[label]
        if area < 4 or area > roi.shape[0] * roi.shape[1] * .65:
            return None
        return {"x": float(left + x + w / 2), "y": float(top + y + h / 2), "w": float(w), "h": float(h)}
