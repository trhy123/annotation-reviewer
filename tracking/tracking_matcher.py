from dataclasses import dataclass
from itertools import islice, product

import cv2
import numpy as np
from .tracking_candidates import candidate_positions, candidate_search_channels, color_descriptor, color_similarity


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


def search_region(image, center, width, height):
    left = int(round(center[0] - width / 2))
    top = int(round(center[1] - height / 2))
    right, bottom = max(0, left + width), max(0, top + height)
    left, top = max(0, left), max(0, top)
    return image[top:bottom, left:right], left, top


def match_template(image, template, center, settings, *, executor=None):
    if settings.rotation_range > 0 or settings.scale_range > 0 or settings.search_rotation:
        return match_pose(image, template, center, settings, executor=executor)
    return match_templates(image, (template,), center, settings, executor=executor)[0]


def match_templates(image, templates, center, settings, *, executor=None):
    """Share search features within the frame and keep results in template order."""
    if not templates:
        return []
    if settings.rotation_range > 0 or settings.scale_range > 0 or settings.search_rotation:
        return _match_poses(image, templates, center, settings, executor=executor)
    size = max(2, int(settings.search_width)), max(2, int(settings.search_height))
    roi, left, top = search_region(image, center, *size)
    if not roi.size:
        return [None] * len(templates)
    roi_features = features(roi)
    channels = candidate_search_channels(roi, roi_features[2], settings)
    search = roi, left, top, roi_features, channels

    def evaluate(template):
        return _match_upright(template, size, search, center, settings)

    results = executor.map(evaluate, templates) if executor and len(templates) > 1 else map(evaluate, templates)
    return list(results)


def _match_upright(template, size, search, center, settings):
    sw, sh = size
    roi, left, top, roi_features, channels = search
    th, tw = template.shape[:2]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return None
    tg, tm, te = features(template)
    if float(tg.std()) < 1.0:
        return None  # A flat template has no unique spatial evidence.
    gray, gradient, edge = roi_features
    luminance = correlation(gray, tg)
    gradients = correlation(gradient, tm)
    # SIMD/thread scheduling can perturb flat response ties by a few ULPs.
    # Keep candidate suppression stable across serial and parallel templates.
    candidates = []
    weights = np.asarray(settings.weights, dtype=float)
    weights /= max(float(weights.sum()), 1e-9)
    target_color = color_descriptor(template,settings.color_method)
    target_edge = te > 0
    for x, y in candidate_positions(luminance, gradients, roi, template, edge, te, settings,
                                    search_channels=channels):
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


def _rotated_size(w, h, angle, scale=1.):
    radians = np.deg2rad(angle)
    c, s = abs(np.cos(radians)), abs(np.sin(radians))
    return scale * (w*c + h*s), scale * (h*c + w*s)


def transformed_template(template, angle, scale):
    h, w = template.shape[:2]
    width, height = (max(2, int(np.ceil(size - 1e-6))) for size in _rotated_size(w, h, angle, scale))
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


def match_pose(image, template, center, settings, *, executor=None):
    return _match_poses(image, (template,), center, settings, executor=executor)[0]


def _match_poses(image, templates, center, settings, *, executor=None):
    """Share one pool for the coarse and refined poses of every enabled template."""
    sw, sh = max(2, int(settings.search_width)), max(2, int(settings.search_height))
    search_angle = settings.search_rotation % 360.
    if search_angle:
        roi_w, roi_h = (int(np.ceil(size)) + 1 for size in _rotated_size(sw, sh, search_angle))
        c, s = np.cos(np.deg2rad(search_angle)), np.sin(np.deg2rad(search_angle))
    else:
        roi_w, roi_h = sw, sh
    roi, left, top = search_region(image, center, roi_w, roi_h)
    if min(roi.shape[:2]) < 3:
        return [None] * len(templates)
    gray, gradient, edge = features(roi)
    channels = candidate_search_channels(roi, edge, settings)
    weights = np.asarray(settings.weights, dtype=float)
    weights /= max(float(weights.sum()), 1e-9)
    angle_range = min(180., max(0., float(settings.rotation_range)))
    scale_range = min(.75, max(0., float(settings.scale_range)))
    angles = np.linspace(-angle_range, angle_range, 2*int(np.ceil(angle_range/10))+1) if angle_range else [0.]
    scales = np.linspace(1-scale_range, 1+scale_range, 2*int(np.ceil(scale_range/.1))+1) if scale_range else [1.]

    def evaluate(job):
        index, angle, scale = job
        target, mask = transformed_template(templates[index], angle, scale)
        h, w = target.shape[:2]
        valid = mask > 0
        if h > roi.shape[0] or w > roi.shape[1] or np.count_nonzero(valid) < 9:
            return []
        eligible = None
        if search_angle:
            source_h, source_w = templates[index].shape[:2]
            local_w, local_h = _rotated_size(source_w, source_h, angle - search_angle, scale)
            limit_x, limit_y = (sw - local_w) / 2 + 1e-6, (sh - local_h) / 2 + 1e-6
            if limit_x < 0 or limit_y < 0:
                return []
            # Test the full projected template in local search coordinates
            # before any scoring channel can nominate a position.
            dx = left + w / 2 - center[0] + np.arange(roi.shape[1] - w + 1)[None, :]
            dy = top + h / 2 - center[1] + np.arange(roi.shape[0] - h + 1)[:, None]
            eligible = np.abs(c*dx - s*dy) <= limit_x
            eligible &= np.abs(s*dx + c*dy) <= limit_y
            if not eligible.any():
                return []
        tg, tm, te = features(target)
        if float(tg[valid].std()) < 1.:
            return []
        luminance = masked_correlation(gray, tg, mask)
        gradients = masked_correlation(gradient, tm, mask)
        target_color = color_descriptor(target,settings.color_method,mask)
        target_edge = (te > 0) & valid
        matches = []
        for x, y in candidate_positions(luminance, gradients, roi, target, edge, te, settings, mask,
                                        search_channels=channels, eligible=eligible):
            patch = roi[y:y+h, x:x+w]
            color = color_similarity(patch,target_color,settings.color_method,mask)
            pe = (edge[y:y+h, x:x+w] > 0) & valid
            union = np.count_nonzero(pe | target_edge)
            edge_score = np.count_nonzero(pe & target_edge)/union if union else 0.
            px, py = left+x+w/2, top+y+h/2
            dx, dy = px-center[0], py-center[1]
            if search_angle:
                dx, dy = c*dx-s*dy, s*dx+c*dy
            motion = np.exp(-2*((dx/sw)**2+(dy/sh)**2))
            score = float(weights @ [luminance[y, x], gradients[y, x], color, edge_score, motion])
            components = (float(luminance[y,x]), float(gradients[y,x]), color, edge_score, float(motion))
            matches.append(Match(px, py, score, 0., 0., float(angle), float(scale), w, h, components=components))
        return matches

    def evaluate_batch(groups):
        jobs = []
        for index, poses in groups:
            for angle, scale in poses:
                key = (round(float(angle), 6), round(float(scale), 6))
                if key not in visited[index]:
                    visited[index].add(key)
                    jobs.append((index, angle, scale))
        results = executor.map(evaluate, jobs) if executor and len(jobs) > 1 else map(evaluate, jobs)
        for (index, _, _), matches in zip(jobs, results):
            candidates[index].extend(matches)

    angle_step = (angles[1]-angles[0])/2 if len(angles) > 1 else 0.
    scale_step = (scales[1]-scales[0])/2 if len(scales) > 1 else 0.
    group_size = min(16, max(1, int(settings.match_workers))) if executor else 1
    results = []
    for start in range(0, len(templates), group_size):
        indices = range(start, min(start + group_size, len(templates)))
        candidates = {index: [] for index in indices}
        visited = {index: set() for index in indices}
        evaluate_batch((index, product(angles, scales)) for index in indices)
        refinement = []
        for index, matches in candidates.items():
            if not matches:
                continue
            best = max(matches, key=lambda candidate: candidate.best_score)
            refined_angles = np.clip([best.rotation-angle_step, best.rotation, best.rotation+angle_step], -angle_range, angle_range)
            refined_scales = np.clip([best.scale-scale_step, best.scale, best.scale+scale_step], 1-scale_range, 1+scale_range)
            refinement.append((index, product(refined_angles, refined_scales)))
        evaluate_batch(refinement)
        results.extend(_pose_result(matches) if matches else None for matches in candidates.values())
    return results


def _pose_result(candidates):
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
