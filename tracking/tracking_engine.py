from dataclasses import replace
import math

import cv2
import numpy as np
from .tracking_geometry import rotate_offset
from .tracking_matcher import match_template, match_templates, pose_matrix
from .tracking_predictor import KalmanPredictor
from .tracking_models import centered_box
from .tracking_weights import WeightState, contrast_evidence


def visible_window(shape, center, image_shape, *, margin=0.):
    """Return template pixel bounds that fit in the image at this position."""
    h, w = shape[:2]
    ih, iw = image_shape[:2]
    inset_x, inset_y = int(w * margin), int(h * margin)
    left, top = center[0] - w / 2, center[1] - h / 2
    return (max(0, math.ceil(inset_x - left)), max(0, math.ceil(inset_y - top)),
            min(w, math.floor(iw - inset_x - left)), min(h, math.floor(ih - inset_y - top)))


def full_box_match(match, box, offset):
    """Convert a match of a visible crop back to the full template rectangle."""
    angle = math.radians(match.rotation)
    c, s = math.cos(angle) * match.scale, math.sin(angle) * match.scale
    dx, dy = offset
    shift_x, shift_y = c * dx + s * dy, -s * dx + c * dy
    w, h = box['w'], box['h']
    return replace(match, x=match.x - shift_x, y=match.y - shift_y,
                   width=math.ceil(w * abs(c) + h * abs(s) - 1e-6),
                   height=math.ceil(h * abs(c) + w * abs(s) - 1e-6),
                   evidence=tuple((x - shift_x, y - shift_y, values) for x, y, values in match.evidence))


class TrackingEngine:
    def __init__(self, image, frame, box, settings):
        self.settings = settings
        self.templates = []
        self.weight_state = WeightState(settings)
        self.active_template = 0
        self.last_rotation, self.last_scale = 0., 1.
        self.feature_signature = (settings.color_method,settings.candidate_strategy,settings.candidate_budget)
        self.update_trusted = 0
        self.update_template = None
        self.template_update_reason = 'waiting'
        self.add_template(image, frame, box)

    def synchronize_weights(self):
        signature = (self.settings.color_method,self.settings.candidate_strategy,self.settings.candidate_budget)
        changed = signature != getattr(self,'feature_signature',signature)
        self.feature_signature = signature
        if changed:
            self.weight_state = WeightState(self.settings)
        if self.weight_state.sync(self.settings) or changed:
            for sample in self.templates:
                sample.pop('weight_contrast',None)

    def calibrate_weights(self, image, frame, sample=None):
        self.synchronize_weights()
        if self.settings.weight_mode == 'Fixed':
            self.weight_state.calibrate([])
            return
        samples = [sample] if sample is not None else [item for item in self.templates if item.get('enabled',True)]
        fixed = replace(self.settings, weight_mode='Fixed', rotation_range=0., scale_range=0.)
        for item in samples:
            dx, dy = item.get('image_offset', (0., 0.))
            center = (self.box['x'] + dx, self.box['y'] + dy)
            target = item['original']
            matched = match_template(image,target,center,fixed)
            contrast = contrast_evidence(matched,center,(target.shape[1],target.shape[0]))
            background = self.settings.background_box
            if (background is not None and matched is not None and matched.components is not None
                    and abs(matched.x-center[0]) <= max(2,target.shape[1]/4)
                    and abs(matched.y-center[1]) <= max(2,target.shape[0]/4)):
                x,y,w,h = background
                left,top = max(0,int(x-w/2)),max(0,int(y-h/2))
                right,bottom = min(image.shape[1],int(x+w/2)),min(image.shape[0],int(y+h/2))
                roi = image[top:bottom,left:right]
                if roi.shape[0] >= target.shape[0] and roi.shape[1] >= target.shape[1]:
                    negative = match_template(roi,target,(roi.shape[1]/2,roi.shape[0]/2),
                        replace(fixed,search_width=roi.shape[1],search_height=roi.shape[0]))
                    if negative is not None and negative.components is not None:
                        contrast = np.asarray(matched.components)[:4]-np.asarray(negative.components)[:4]
            if contrast is not None:
                item['weight_contrast'] = tuple(contrast)
        self.rebuild_weights()

    def rebuild_weights(self):
        self.synchronize_weights()
        contrasts = [item['weight_contrast'] for item in self.templates
                     if item.get('enabled',True) and 'weight_contrast' in item]
        self.weight_state.calibrate(contrasts)

    @staticmethod
    def crop(image, box):
        w, h = int(round(box["w"])), int(round(box["h"]))
        # Annotation centers use rectangle edges; OpenCV samples pixel centers.
        return cv2.getRectSubPix(image, (w, h), (float(box["x"]) - .5, float(box["y"]) - .5))

    @property
    def original(self):
        return self.templates[self.active_template]["original"]

    @property
    def template(self):
        return self.templates[self.active_template]["template"]

    @template.setter
    def template(self, value):
        self.templates[self.active_template]["template"] = value

    def add_template(self, image, frame, box):
        box = centered_box(box["x"], box["y"], round(box["w"]), round(box["h"]),
                           image.shape[1], image.shape[0], allow_outside=True)
        x, y, w, h = (box[k] for k in ('x', 'y', 'w', 'h'))
        left, top, right, bottom = visible_window((h, w), (x, y), image.shape)
        if right <= left or bottom <= top:
            raise ValueError("The Tracking template has no visible pixels.")
        dx, dy = (left + right - w) / 2, (top + bottom - h) / 2
        original = self.crop(image, dict(x=x + dx, y=y + dy, w=right - left, h=bottom - top))
        sample = dict(frame=frame, original=original, template=original.copy(), box=box,
                      offset=tuple(self.settings.mark_offset), image_offset=(dx, dy), enabled=True)
        index = next((i for i, item in enumerate(self.templates) if item["frame"] == frame), len(self.templates))
        if index == len(self.templates):
            self.templates.append(sample)
        else:
            self.templates[index] = sample
        self.active_template = index
        self.box = dict(box)
        self.last_rotation, self.last_scale = 0., 1.
        self.fixed_center = (box["x"], box["y"])
        self.predictor = KalmanPredictor(*self.fixed_center, frame)
        self.update_trusted = 0
        self.update_template = None
        self.template_update_reason = 'waiting'
        self.calibrate_weights(image,frame,sample)

    def offset_vector(self):
        dx, dy = self.templates[self.active_template]["offset"]
        angle = math.radians(self.last_rotation)
        c, s = math.cos(angle)*self.last_scale, math.sin(angle)*self.last_scale
        return c*dx+s*dy, -s*dx+c*dy

    def marked_box(self, width, height):
        dx, dy = self.offset_vector()
        return centered_box(self.box["x"]+dx, self.box["y"]+dy, self.box["w"], self.box["h"],
                            width, height, allow_outside=True)

    def correct_position(self, x, y, frame, *, human=True):
        dx, dy = self.offset_vector()
        self.box.update(x=x-dx, y=y-dy)
        self.predictor = KalmanPredictor(x-dx, y-dy, frame)
        if human:
            self.weight_state.corrected()
            self.update_trusted = 0
            self.template_update_reason = 'corrected'

    def step(self, image, frame, cursor=None, executor=None):
        self.synchronize_weights()
        scoring = (self.settings if self.settings.weight_mode == 'Fixed' else
                   replace(self.settings,weights=self.weight_state.effective))
        scoring = replace(scoring, search_rotation=self.search_rotation())
        center = self.search_center(frame, cursor)
        enabled = [(i, sample) for i, sample in enumerate(self.templates) if sample.get("enabled", True)]
        templates = [sample["template"] for _, sample in enabled if not any(sample.get('image_offset', ()))]
        results = iter(match_templates(image, templates, center, scoring, executor=executor))
        available = []
        source_matches = {}
        for index, sample in enabled:
            template = sample['template']
            dx, dy = sample.get('image_offset', (0., 0.))
            if dx or dy:
                dx_search, dy_search = rotate_offset(dx, dy, scoring.search_rotation)
                result = match_template(image, template, (center[0] + dx_search, center[1] + dy_search), scoring,
                                        executor=executor)
            else:
                result = next(results)
            source_match = result
            if result is not None and template.shape[:2] != (sample['box']['h'], sample['box']['w']):
                result = full_box_match(result, sample['box'], (dx, dy))
            if result is None or result.best_score < scoring.threshold or result.margin < scoring.margin:
                edge_result = self.match_near_border(image, sample, center, scoring, executor)
                if edge_result is not None and (result is None or edge_result.best_score > result.best_score):
                    if result is not None:
                        same = (abs(edge_result.x - result.x) <= max(2, edge_result.width / 2)
                                and abs(edge_result.y - result.y) <= max(2, edge_result.height / 2))
                        second = max(edge_result.second_score, result.second_score if same else result.best_score)
                        edge_result = replace(edge_result, second_score=second,
                                              margin=edge_result.best_score - second)
                    result = edge_result
                    source_match = None
            if result is None:
                continue
            source_matches[index] = source_match
            available.append((index, result))
        match = None
        if available:
            index, best = max(available, key=lambda item: round(item[1].best_score, 6))
            bw = best.width or self.templates[index]["template"].shape[1]
            bh = best.height or self.templates[index]["template"].shape[0]
            second = best.second_score
            for i, other in available:
                ow = other.width or self.templates[i]["template"].shape[1]
                oh = other.height or self.templates[i]["template"].shape[0]
                same = abs(other.x-best.x) <= max(2, min(bw, ow)/2) and abs(other.y-best.y) <= max(2, min(bh, oh)/2)
                second = max(second, other.second_score if same else other.best_score)
            match = replace(best, second_score=second, margin=best.best_score-second,
                            template_frame=self.templates[index]["frame"])
        accepted = match is not None and match.best_score >= self.settings.threshold and match.margin >= self.settings.margin
        stop = ((self.settings.stop == "Poor match" and not accepted) or
                (self.settings.stop == "No match" and (match is None or match.best_score <= .2)))
        observed_full_template = accepted and source_matches[index] is not None
        if accepted:
            self.active_template = index
            self.last_rotation, self.last_scale = match.rotation, match.scale
            self.box = centered_box(match.x, match.y, match.width or self.template.shape[1],
                                    match.height or self.template.shape[0], image.shape[1], image.shape[0],
                                    allow_outside=True)
            self.predictor.update(match.x, match.y, frame)
            source_match = source_matches[index]
            reliable = (observed_full_template and match.best_score >= self.settings.update_score
                        and match.margin >= self.settings.update_margin)
            self.update_trusted = (getattr(self,'update_trusted',0)+1
                if reliable and getattr(self,'update_template',None) == index else 1 if reliable else 0)
            self.update_template = index
            update = observed_full_template and (not self.settings.guard_update or
                                                 (reliable and self.update_trusted >= self.settings.update_streak))
            self.template_update_reason = ('updating' if update else 'waiting' if not observed_full_template
                                           else 'collecting' if reliable else 'confidence')
            if update:
                if source_match.width is None:
                    patch = self.crop(image, dict(x=source_match.x, y=source_match.y,
                                                  w=self.template.shape[1], h=self.template.shape[0]))
                else:
                    matrix = pose_matrix(self.template.shape, match.rotation, match.scale,
                                         (source_match.x-.5, source_match.y-.5))
                    patch = cv2.warpAffine(image, matrix, (self.template.shape[1], self.template.shape[0]),
                                           flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
                evolved = cv2.addWeighted(self.template, 1-self.settings.evolution, patch, self.settings.evolution, 0)
                self.template = cv2.addWeighted(evolved, 1-self.settings.tether, self.original, self.settings.tether, 0)
        else:
            self.update_trusted = 0
            self.template_update_reason = 'poor'
        self.weight_state.observe(match,self.settings,center,observed_full_template)
        return self.marked_box(image.shape[1], image.shape[0]) if accepted else None, match, stop

    @staticmethod
    def match_near_border(image, sample, center, settings, executor):
        template = sample['template']
        h, w = template.shape[:2]
        dx, dy = sample.get('image_offset', (0., 0.))
        dx, dy = rotate_offset(dx, dy, settings.search_rotation)
        width, height = image.shape[1], image.shape[0]
        # Try the larger visible crop first. A tighter crop tolerates more motion from the prediction.
        for margin in (.25, .5):
            left, top, right, bottom = visible_window(template.shape, (center[0] + dx, center[1] + dy),
                                                      image.shape, margin=margin)
            if ((left, top, right, bottom) == (0, 0, w, h)
                    or min(right - left, bottom - top) < 3
                    or (right - left) * (bottom - top) < w * h / 4):
                continue
            ox, oy = sample.get('image_offset', (0., 0.))
            offset = ox + (left + right - w) / 2, oy + (top + bottom - h) / 2
            dx_search, dy_search = rotate_offset(*offset, settings.search_rotation)
            result = match_template(image, template[top:bottom, left:right],
                                    (center[0] + dx_search, center[1] + dy_search), settings,
                                    executor=executor)
            if result is None or result.best_score < settings.threshold or result.margin < settings.margin:
                continue
            match = full_box_match(result, sample['box'], offset)
            if ((left > 0 and match.x - match.width / 2 < 0)
                    or (right < w and match.x + match.width / 2 > width)
                    or (top > 0 and match.y - match.height / 2 < 0)
                    or (bottom < h and match.y + match.height / 2 > height)):
                return match
        return None

    def search_rotation(self):
        return self.last_rotation if self.settings.rotation_range > 0 else 0.

    def search_center(self, frame, cursor=None):
        mode = self.settings.search_mode
        if cursor is not None:
            center = cursor
        elif mode == "Predict" and frame != self.predictor.frame:
            center = self.predictor.predict(frame)[0][:2]
        elif mode == "Fixed":
            if self.settings.fixed_center is not None:
                return self.settings.fixed_center
            return (self.fixed_center[0] + self.settings.search_offset[0],
                    self.fixed_center[1] + self.settings.search_offset[1])
        else:
            center = (self.box["x"], self.box["y"])
        dx, dy = rotate_offset(*self.settings.search_offset, self.search_rotation())
        return float(center[0]) + dx, float(center[1]) + dy
