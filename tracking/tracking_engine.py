from dataclasses import replace
import math

import cv2
from .tracking_matcher import match_template, pose_matrix
from .tracking_predictor import KalmanPredictor
from .tracking_models import centered_box


class TrackingEngine:
    def __init__(self, image, frame, box, settings):
        self.settings = settings
        self.box = centered_box(box["x"], box["y"], round(box["w"]), round(box["h"]), image.shape[1], image.shape[0])
        self.templates = []
        self.active_template = 0
        self.last_rotation, self.last_scale = 0., 1.
        self.add_template(image, frame, self.box)
        self.fixed_center = (self.box["x"], self.box["y"])
        self.predictor = KalmanPredictor(*self.fixed_center, frame)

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

    def offset_vector(self):
        dx, dy = self.templates[self.active_template]["offset"]
        angle = math.radians(self.last_rotation)
        c, s = math.cos(angle)*self.last_scale, math.sin(angle)*self.last_scale
        return c*dx+s*dy, -s*dx+c*dy

    def marked_box(self, width, height):
        dx, dy = self.offset_vector()
        return centered_box(self.box["x"]+dx, self.box["y"]+dy, self.box["w"], self.box["h"], width, height)

    def correct_position(self, x, y, frame):
        dx, dy = self.offset_vector()
        self.box.update(x=x-dx, y=y-dy)
        self.predictor = KalmanPredictor(x-dx, y-dy, frame)

    def step(self, image, frame, cursor=None, executor=None):
        center = self.search_center(frame, cursor)
        def evaluate(sample):
            return match_template(image, sample["template"], center, self.settings)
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
            if match.width is None:
                patch = self.crop(image, self.box)
            else:
                matrix = pose_matrix(self.template.shape, match.rotation, match.scale, (match.x-.5, match.y-.5))
                patch = cv2.warpAffine(image, matrix, (self.template.shape[1], self.template.shape[0]),
                                       flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
            evolved = cv2.addWeighted(self.template, 1-self.settings.evolution, patch, self.settings.evolution, 0)
            self.template = cv2.addWeighted(evolved, 1-self.settings.tether, self.original, self.settings.tether, 0)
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
