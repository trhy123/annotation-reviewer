"""Guided fitting in decoded pixels. Only narrow strips around the drawn boundary are sampled."""
import numpy as np

from core.inference_roi import outline


def _samples(image, points, directions, margin):
    import cv2
    offsets = np.arange(-margin-2, margin+3, dtype=np.float32)
    xy = (points[:, None] + directions[:, None] * offsets[None, :, None]).astype(np.float32)
    pixels = cv2.remap(image, xy, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY).astype(float)
    # Broad transitions and single-pixel noise receive less weight than a distinct, nearby edge.
    gradient = (gray[:, 4:] + gray[:, 3:-1] - gray[:, 1:-3] - gray[:, :-4]) / 2
    offsets = offsets[2:-2]
    return offsets, gradient * (1 - .35 * np.abs(offsets) / margin)


def _round_edge(image, shape, contour, margin):
    import cv2
    center = np.array(shape['center'])
    rays = contour - center
    rays /= np.linalg.norm(rays, axis=1, keepdims=True)
    offsets, gradient = _samples(image, contour, rays, margin)
    for sign in (1, -1):
        strength = gradient * sign
        good = strength.max(1) >= 14
        if good.mean() < .45:
            continue
        pts = contour[good] + rays[good] * offsets[strength[good].argmax(1), None]
        if shape['type'] == 'ellipse':
            xy, size, angle = cv2.fitEllipse(pts.astype(np.float32))
            fit = dict(shape, center=list(xy), radii=[s/2 for s in size], angle=angle)
        else:
            a = np.column_stack([2 * pts, np.ones(len(pts))])
            x, y, _ = np.linalg.lstsq(a, (pts**2).sum(1), rcond=None)[0]
            radii = np.linalg.norm(pts - [x, y], axis=1)
            radius = float(np.median(radii))
            if abs(radius - shape['radius']) > margin or radius <= 0:
                continue
            fit = dict(shape, center=[float(x), float(y)], radius=radius)
            if shape['type'] == 'ring':
                inner = shape['inner_radius']
                delta, g = _samples(image, [x,y] + inner*rays, rays, margin)
                contrast = np.abs(g).mean(0)
                if contrast.max() >= 10:
                    inner += float(delta[contrast.argmax()])
                if not 0 < inner < radius:
                    continue
                fit['inner_radius'] = inner
        if np.linalg.norm(np.asarray(fit['center']) - center) > margin:
            continue
        # Reject fitted ellipses extending well beyond the original guide.
        if min(fit.get('radii', [1])) <= 0:
            continue
        boundary = outline(fit)
        error = np.linalg.norm(contour[:, None] - boundary, axis=2).min(1)
        residual = np.linalg.norm(pts[:, None] - boundary, axis=2).min(1)
        if error.max() <= 1.5*margin and np.median(residual) <= max(3., margin*.44):
            yield np.median(strength[good].max(1)) * good.mean(), fit


def _rectangle(image, shape, margin):
    angle = np.deg2rad(shape.get('angle', 0))
    axes = np.array([[np.cos(angle), np.sin(angle)], [-np.sin(angle), np.cos(angle)]])
    half = np.array(shape['size'])/2
    center = np.array(shape['center'], dtype=float)
    size = np.array(shape['size'], dtype=float)
    offsets = []
    for i in range(2):
        along = np.linspace(-.8, .8, 48)[:, None] * half[1-i] * axes[1-i]
        for sign in (-1, 1):
            direction = np.tile(axes[i] * sign, (len(along), 1))
            steps, g = _samples(image, shape['center'] + along + half[i]*direction, direction, margin)
            contrast = np.abs(g).mean(0)
            offset = float(steps[contrast.argmax()]) if contrast.max() >= 12 else 0
            offsets.append(offset)
            center += sign * axes[i] * offset / 2
            size[i] += offset
    if any(offsets) and min(size) > 1:
        return dict(shape, center=center.tolist(), size=size.tolist())


def snap_candidates(image, shape):
    """Return nearby editable alternatives, never move a shape on an uninformative frame."""
    import cv2
    contour = outline(shape)
    span = min(np.ptp(contour, axis=0))
    if span < 8:
        return []
    margin = int(np.clip(span * .075, 4, 28))
    if 'radius' in shape or 'radii' in shape:
        fits = sorted(_round_edge(image, shape, contour, margin), key=lambda p: -p[0])
        return [fit for _, fit in fits]
    if 'size' in shape:
        fit = _rectangle(image, shape, margin)
        return [fit] if fit else []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    edge = cv2.Canny(gray, 60, 130)
    vertices = contour.copy()
    for vertex in vertices:
        x, y = np.rint(vertex).astype(int)
        left, top = max(0, x-6), max(0, y-6)
        yy, xx = np.nonzero(edge[top:y+7, left:x+7])
        if len(xx):
            distance = (xx + left - x)**2 + (yy + top - y)**2
            j = distance.argmin()
            if distance[j] <= 36:
                vertex[:] = [xx[j] + left, yy[j] + top]
    if np.array_equal(vertices, contour) or not cv2.contourArea(vertices.astype(np.float32)):
        return []
    return [dict(shape, points=vertices.tolist())]
