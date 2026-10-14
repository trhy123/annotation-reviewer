from dataclasses import dataclass
from itertools import islice

import cv2
import numpy as np
from .tracking_candidates import candidate_positions, color_descriptor, color_similarity


def features(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
    dy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    return gray, cv2.magnitude(dx, dy), cv2.Canny(image, 60, 140)


def correlation(image, template):
    if float(template.std()) < 1e-5:
        return np.zeros((image.shape[0] - template.shape[0] + 1,
                         image.shape[1] - template.shape[1] + 1), np.float32)
    response = np.clip(cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED), 0, 1)
    # A constant search patch has undefined normalized correlation. SIMD paths
    # otherwise produce spurious, scheduling-dependent runner-up peaks there.
    h, w = template.shape[:2]
    total, squares = cv2.integral2(image, sdepth=cv2.CV_64F, sqdepth=cv2.CV_64F)
    sums = total[h:, w:]-total[:-h, w:]-total[h:, :-w]+total[:-h, :-w]
    sums2 = squares[h:, w:]-squares[:-h, w:]-squares[h:, :-w]+squares[:-h, :-w]
    response[sums2-sums*sums/(h*w) <= 1e-6*h*w] = 0
    return response


@dataclass(frozen=True)
class Match:
    x: float
    y: float
    best_score: float
    second_score: float
    margin: float
    rotation: float = 0.0
    scale: float = 1.0
    width: int | None = None
    height: int | None = None
    template_frame: int | None = None
    components: tuple | None = None
    competitor_components: tuple | None = None
    evidence: tuple = ()
    support_size: tuple | None = None


def match_template(image, template, center, settings):
    if settings.rotation_range > 0 or settings.scale_range > 0:
        return match_pose(image, template, center, settings)
    th, tw = template.shape[:2]
    sw, sh = max(tw, settings.search_width), max(th, settings.search_height)
    left = max(0, int(round(center[0] - sw / 2)))
    top = max(0, int(round(center[1] - sh / 2)))
    roi = image[top:min(image.shape[0], top + sh), left:min(image.shape[1], left + sw)]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return None
    tg, tm, te = features(template)
    if float(tg.std()) < 1.0:
        return None  # A flat template has no unique spatial evidence.
    gray, gradient, edge = features(roi)
    luminance = correlation(gray, tg)
    gradients = correlation(gradient, tm)
    # SIMD/thread scheduling can perturb flat response ties by a few ULPs.
    # Keep candidate suppression stable across serial and parallel templates.
    candidates = []
    weights = np.asarray(settings.weights, dtype=float)
    weights /= max(float(weights.sum()), 1e-9)
    target_color = color_descriptor(template,settings.color_method)
    target_edge = te > 0
    for x,y in candidate_positions(luminance,gradients,roi,template,edge,te,settings):
        patch = roi[y:y + th, x:x + tw]
        color = color_similarity(patch,target_color,settings.color_method)
        pe = edge[y:y + th, x:x + tw] > 0
        union = np.count_nonzero(pe | target_edge)
        edge_score = np.count_nonzero(pe & target_edge) / union if union else 0.
        px, py = left + x + tw / 2, top + y + th / 2
        motion = np.exp(-2 * (((px - center[0]) / sw) ** 2 + ((py - center[1]) / sh) ** 2))
        score = float(weights @ [luminance[y, x], gradients[y, x], color, edge_score, motion])
        components = (float(luminance[y, x]), float(gradients[y, x]), color, edge_score, float(motion))
        candidates.append((score, px, py, components))
    candidates.sort(key=lambda item: item[:3], reverse=True)
    best, x, y, components = candidates[0]
    second = candidates[1][0] if len(candidates) > 1 else 0.
    return Match(x, y, best, second, best - second, components=components,
                 competitor_components=candidates[1][3] if len(candidates)>1 else None,
                 evidence=tuple((px,py,values) for _,px,py,values in candidates),support_size=(tw,th))


def pose_matrix(shape, angle, scale, center):
    """Map canonical template pixel centers to source-video pixel centers."""
    h, w = shape[:2]
    origin = ((w - 1) / 2, (h - 1) / 2)
    matrix = cv2.getRotationMatrix2D(origin, float(angle), float(scale))
    matrix[:, 2] += np.asarray(center) - np.asarray(origin)
    return matrix


def transformed_template(template, angle, scale):
    h, w = template.shape[:2]
    radians = np.deg2rad(angle)
    c, s = abs(np.cos(radians)), abs(np.sin(radians))
    width = max(2, int(np.ceil(scale * (w*c + h*s) - 1e-6)))
    height = max(2, int(np.ceil(scale * (h*c + w*s) - 1e-6)))
    matrix = pose_matrix(template.shape, angle, scale, ((width-1)/2, (height-1)/2))
    transformed = cv2.warpAffine(template, matrix, (width, height), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_REPLICATE)
    support = cv2.warpAffine(np.ones((h, w), np.float32), matrix, (width, height), flags=cv2.INTER_LINEAR)
    # Padding and the interpolation/gradient boundary must not provide evidence.
    mask = cv2.erode((support > .999).astype(np.uint8), np.ones((3, 3), np.uint8),
                     borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return transformed, mask


def masked_correlation(image, template, mask):
    if float(template[mask > 0].std()) < 1e-5:
        return np.zeros((image.shape[0]-template.shape[0]+1, image.shape[1]-template.shape[1]+1), np.float32)
    response = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED, mask=mask)
    return np.clip(np.nan_to_num(response, nan=0., posinf=0., neginf=0.), 0, 1)


def match_pose(image, template, center, settings):
    """Bounded coarse-to-fine pose bank; runner-up is another spatial target."""
    sw, sh = max(2, int(settings.search_width)), max(2, int(settings.search_height))
    left, top = max(0, int(round(center[0]-sw/2))), max(0, int(round(center[1]-sh/2)))
    roi = image[top:min(image.shape[0], top+sh), left:min(image.shape[1], left+sw)]
    if min(roi.shape[:2]) < 3:
        return None
    gray, gradient, edge = features(roi)
    weights = np.asarray(settings.weights, dtype=float)
    weights /= max(float(weights.sum()), 1e-9)
    angle_range = min(180., max(0., float(settings.rotation_range)))
    scale_range = min(.75, max(0., float(settings.scale_range)))
    angles = np.linspace(-angle_range, angle_range, 2*int(np.ceil(angle_range/10))+1) if angle_range else [0.]
    scales = np.linspace(1-scale_range, 1+scale_range, 2*int(np.ceil(scale_range/.1))+1) if scale_range else [1.]
    candidates, visited = [], set()

    def evaluate(angle, scale):
        key = (round(float(angle), 6), round(float(scale), 6))
        if key in visited:
            return
        visited.add(key)
        target, mask = transformed_template(template, angle, scale)
        h, w = target.shape[:2]
        valid = mask > 0
        if h > roi.shape[0] or w > roi.shape[1] or np.count_nonzero(valid) < 9:
            return
        tg, tm, te = features(target)
        if float(tg[valid].std()) < 1.:
            return
        luminance = masked_correlation(gray, tg, mask)
        gradients = masked_correlation(gradient, tm, mask)
        target_color = color_descriptor(target,settings.color_method,mask)
        target_edge = (te > 0) & valid
        for x,y in candidate_positions(luminance,gradients,roi,target,edge,te,settings,mask):
            patch = roi[y:y+h, x:x+w]
            color = color_similarity(patch,target_color,settings.color_method,mask)
            pe = (edge[y:y+h, x:x+w] > 0) & valid
            union = np.count_nonzero(pe | target_edge)
            edge_score = np.count_nonzero(pe & target_edge)/union if union else 0.
            px, py = left+x+w/2, top+y+h/2
            motion = np.exp(-2*(((px-center[0])/sw)**2+((py-center[1])/sh)**2))
            score = float(weights @ [luminance[y, x], gradients[y, x], color, edge_score, motion])
            components = (float(luminance[y,x]), float(gradients[y,x]), color, edge_score, float(motion))
            candidates.append(Match(px, py, score, 0., 0., float(angle), float(scale), w, h, components=components))

    for angle in angles:
        for scale in scales:
            evaluate(angle, scale)
    if not candidates:
        return None
    best = max(candidates, key=lambda candidate: candidate.best_score)
    angle_step = (angles[1]-angles[0])/2 if len(angles) > 1 else 0.
    scale_step = (scales[1]-scales[0])/2 if len(scales) > 1 else 0.
    for angle in (best.rotation-angle_step, best.rotation, best.rotation+angle_step):
        for scale in (best.scale-scale_step, best.scale, best.scale+scale_step):
            evaluate(np.clip(angle, -angle_range, angle_range), np.clip(scale, 1-scale_range, 1+scale_range))
    candidates.sort(key=lambda candidate: candidate.best_score, reverse=True)
    best = candidates[0]
    competitor = next((candidate for candidate in candidates[1:]
                   if abs(candidate.x-best.x) > max(2, min(candidate.width, best.width)/2)
                   or abs(candidate.y-best.y) > max(2, min(candidate.height, best.height)/2)), None)
    second = competitor.best_score if competitor else 0.
    return Match(best.x, best.y, best.best_score, second, best.best_score-second,
                 best.rotation, best.scale, best.width, best.height, components=best.components,
                 competitor_components=competitor.components if competitor else None,
                 evidence=tuple(islice(((item.x,item.y,item.components) for item in candidates
                     if abs(item.x-best.x)>max(2,min(item.width,best.width)/2)
                     or abs(item.y-best.y)>max(2,min(item.height,best.height)/2)),24)),
                 support_size=(best.width,best.height))
