from dataclasses import replace
import math

import cv2
import numpy as np
from .tracking_matcher import match_template, pose_matrix
from .tracking_predictor import KalmanPredictor
from .tracking_models import centered_box
from .tracking_weights import WeightState, contrast_evidence


class TrackingEngine:
    def __init__(self, image, frame, box, settings):
        self.settings = settings
        self.box = centered_box(box["x"], box["y"], round(box["w"]), round(box["h"]), image.shape[1], image.shape[0])
        self.templates = []
        self.weight_state = WeightState(settings)
        self.active_template = 0
        self.last_rotation, self.last_scale = 0., 1.
        self.feature_signature = (settings.color_method,settings.candidate_strategy,settings.candidate_budget)
        self.update_trusted = 0
        self.update_template = None
        self.template_update_reason = 'waiting'
        self.add_template(image, frame, self.box)
        self.fixed_center = (self.box["x"], self.box["y"])
        self.predictor = KalmanPredictor(*self.fixed_center, frame)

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
        center = (self.box['x'],self.box['y'])
        fixed = replace(self.settings, weight_mode='Fixed', rotation_range=0., scale_range=0.)
        for item in samples:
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
        box = centered_box(box["x"], box["y"], round(box["w"]), round(box["h"]), image.shape[1], image.shape[0])
        original = self.crop(image, box).copy()
        sample = dict(frame=frame, original=original, template=original.copy(), box=box,
                      offset=tuple(self.settings.mark_offset), enabled=True)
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
        return centered_box(self.box["x"]+dx, self.box["y"]+dy, self.box["w"], self.box["h"], width, height)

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
        center = self.search_center(frame, cursor)
        def evaluate(sample):
            return match_template(image, sample["template"], center, scoring)
        enabled = [(i, sample) for i, sample in enumerate(self.templates) if sample.get("enabled", True)]
        samples = [sample for _, sample in enabled]
        results = list(executor.map(evaluate, samples)) if executor and len(samples) > 1 else [evaluate(item) for item in samples]
        available = [(entry[0], result) for entry, result in zip(enabled, results) if result is not None]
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
        if accepted:
            self.active_template = index
            self.last_rotation, self.last_scale = match.rotation, match.scale
            self.box = centered_box(match.x, match.y, match.width or self.template.shape[1],
                                    match.height or self.template.shape[0], image.shape[1], image.shape[0])
            self.predictor.update(match.x, match.y, frame)
            reliable = match.best_score >= self.settings.update_score and match.margin >= self.settings.update_margin
            self.update_trusted = (getattr(self,'update_trusted',0)+1
                if reliable and getattr(self,'update_template',None) == index else 1 if reliable else 0)
            self.update_template = index
            update = not self.settings.guard_update or (reliable and self.update_trusted >= self.settings.update_streak)
            self.template_update_reason = 'updating' if update else 'collecting' if reliable else 'confidence'
            if update:
                if match.width is None:
                    patch = self.crop(image, self.box)
                else:
                    matrix = pose_matrix(self.template.shape, match.rotation, match.scale, (match.x-.5, match.y-.5))
                    patch = cv2.warpAffine(image, matrix, (self.template.shape[1], self.template.shape[0]),
                                           flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
                evolved = cv2.addWeighted(self.template, 1-self.settings.evolution, patch, self.settings.evolution, 0)
                self.template = cv2.addWeighted(evolved, 1-self.settings.tether, self.original, self.settings.tether, 0)
        else:
            self.update_trusted = 0
            self.template_update_reason = 'poor'
        self.weight_state.observe(match,self.settings,center,accepted)
        return self.marked_box(image.shape[1], image.shape[0]) if accepted else None, match, stop

    def search_center(self, frame, cursor=None):
        mode = self.settings.search_mode
        if cursor is not None:
            center = cursor
        elif mode == "Predict":
            center = self.predictor.predict(frame)[0][:2]
        elif mode == "Fixed":
            return self.settings.fixed_center or self.fixed_center
        else:
            center = (self.box["x"], self.box["y"])
        return (float(center[0]) + self.settings.search_offset[0],
                float(center[1]) + self.settings.search_offset[1])
