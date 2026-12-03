"""Source-coordinate geometry shared by tracking and the GUI handles."""
import math

from .tracking_models import centered_box


def rotate_offset(dx, dy, degrees):
    if not degrees:
        return dx, dy
    angle = math.radians(degrees)
    cosine, sine = math.cos(angle), math.sin(angle)
    return cosine * dx + sine * dy, -sine * dx + cosine * dy


def corners(box):
    x, y, w, h = (float(box[key]) for key in ("x", "y", "w", "h"))
    offsets = {"tl": (-w / 2, -h / 2), "tr": (w / 2, -h / 2),
               "br": (w / 2, h / 2), "bl": (-w / 2, h / 2)}
    rotation = box.get("rotation", 0.)
    points = {}
    for name, offset in offsets.items():
        dx, dy = rotate_offset(*offset, rotation)
        points[name] = x + dx, y + dy
    return points


def drag_box(box, handle, start, current, mode, width, height):
    x, y = current
    rotation = box.get("rotation", 0.)
    if handle == "move":
        return dict(box, x=box["x"] + x - start[0], y=box["y"] + y - start[1])
    if rotation:
        cx, cy = box["x"], box["y"]
        dx, dy = rotate_offset(x - cx, y - cy, -rotation)
        result = drag_box(dict(box, rotation=0.), handle, start, (cx + dx, cy + dy), mode, width, height)
        dx, dy = rotate_offset(result["x"] - cx, result["y"] - cy, rotation)
        return dict(result, x=cx + dx, y=cy + dy, rotation=rotation)
    if mode == "WH":
        w = max(2., abs(x - box["x"]) * 2)
        h = max(2., abs(y - box["y"]) * 2)
        return dict(x=box["x"], y=box["y"], w=w, h=h)
    opposite = {"tl": "br", "tr": "bl", "bl": "tr", "br": "tl"}[handle]
    ox, oy = corners(box)[opposite]
    left, right = sorted((x, ox))
    top, bottom = sorted((y, oy))
    return centered_box((left + right) / 2, (top + bottom) / 2,
                        max(2., right - left), max(2., bottom - top), width, height,
                        allow_outside=True)
