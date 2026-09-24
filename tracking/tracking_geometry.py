"""Source-coordinate geometry shared by tracking and the GUI handles."""
from .tracking_models import centered_box


def corners(box):
    x, y, w, h = (float(box[key]) for key in ("x", "y", "w", "h"))
    return {"tl": (x - w / 2, y - h / 2), "tr": (x + w / 2, y - h / 2),
            "br": (x + w / 2, y + h / 2), "bl": (x - w / 2, y + h / 2)}


def drag_box(box, handle, start, current, mode, width, height):
    x, y = current
    if handle == "move":
        return centered_box(box["x"] + x - start[0], box["y"] + y - start[1],
                            box["w"], box["h"], width, height)
    if mode == "WH":
        # Keep the center fixed, including when it is near an image edge.
        w = min(max(2., abs(x - box["x"]) * 2), 2 * min(box["x"], width - box["x"]))
        h = min(max(2., abs(y - box["y"]) * 2), 2 * min(box["y"], height - box["y"]))
        return dict(x=box["x"], y=box["y"], w=w, h=h)
    opposite = {"tl": "br", "tr": "bl", "bl": "tr", "br": "tl"}[handle]
    ox, oy = corners(box)[opposite]
    x, y = min(width, max(0., x)), min(height, max(0., y))
    left, right = sorted((x, ox))
    top, bottom = sorted((y, oy))
    return centered_box((left + right) / 2, (top + bottom) / 2,
                        max(2., right - left), max(2., bottom - top), width, height)
