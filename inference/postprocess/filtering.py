"""Detection postprocessing: filtering; uses the analyzer's shared per-video state."""
import numpy as np
import cv2
from .geometry import compute_iou


class FilteringMixin:
    def _record_nms_removal(self, det):
        callback = getattr(self, '_diagnostic_callback', None)
        if callback is not None:
            callback(dict(frame=int(getattr(self, '_processing_frame', 0)),
                track_id=-1, det_index=det.get('det_index', -1),
                raw_track_id=int(det['raw_track_id']), route='suppressed_observation',
                rejection_reason='custom_nms'))

    def estimate_blur(self, frame):
        cache = getattr(self, '_frame_features', None)
        if cache is not None:
            return cache.blur(self._processing_frame, frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())


    def adaptive_nms_iou(self, frame):
        if self.modules['fixed_postprocess_nms']:
            return float(self.parameters['CUSTOM_NMS_IOU'])
        blur = self.estimate_blur(frame)
        if blur < 20:
            return max(0.45, self.parameters["CUSTOM_NMS_IOU"] - 0.12)
        if blur < 40:
            return max(0.50, self.parameters["CUSTOM_NMS_IOU"] - 0.08)
        if blur > 120:
            return min(0.72, self.parameters["CUSTOM_NMS_IOU"] + 0.05)
        return self.parameters["CUSTOM_NMS_IOU"]


    def custom_nms(self, boxes, track_ids, classes, confidences, nms_iou, det_indices=None):
        detections = []
        for det_index, (box, tid, cls, conf) in enumerate(zip(boxes, track_ids, classes, confidences)):
            detections.append({
                "box": np.array(box, dtype=float),
                "observed_box": np.array(box, dtype=float),
                "det_index": int(det_indices[det_index]) if det_indices is not None else det_index,
                "raw_track_id": int(tid),
                "cls": int(cls),
                "conf": float(conf),
                "review_duplicate_conflict": 0
            })
        detections.sort(key=lambda d: d["conf"], reverse=True)

        if not self.modules['duplicate_suppression']:
            return detections
        keep = []
        for det in detections:
            replaced = False
            dropped = False
            for i, k in enumerate(keep):
                if not self.modules['species_rules'] and k['cls'] != det['cls']:
                    continue
                iou = compute_iou(det["box"], k["box"])
                if iou <= nms_iou:
                    continue
                if k["cls"] == self.bee_class_id and det["cls"] == self.hornet_class_id:
                    det["review_duplicate_conflict"] = 1
                    keep[i]["review_duplicate_conflict"] = 1
                    allow_override = (
                        (not self.parameters["NEVER_SUPPRESS_BEE_BY_HORNET"])
                        and det["conf"] >= float(self.parameters["HORNET_OVERRIDE_MIN_CONF"])
                        and (det["conf"] - k["conf"]) >= float(self.parameters["HORNET_OVERRIDE_CONF_MARGIN"])
                    )
                    if allow_override:
                        self._record_nms_removal(k)
                        keep[i] = det
                        replaced = True
                    else:
                        dropped = True
                else:
                    k["review_duplicate_conflict"] = 1
                    det["review_duplicate_conflict"] = 1
                    pri_keep = self._overlap_det_priority(k)
                    pri_new = self._overlap_det_priority(det)
                    if pri_new > pri_keep:
                        self._record_nms_removal(k)
                        keep[i] = det
                        replaced = True
                    else:
                        dropped = True
                break
            if dropped:
                self._record_nms_removal(det)
            if not dropped and not replaced:
                keep.append(det)
        return keep


    def _main_confidence_threshold(self):
        if self.postprocess_config.get('confidence_policy') == 'dual_stream_v1' and not self.modules['dual_confidence']:
            return float(self.parameters['LOW_DET_CONF_THRESHOLD'])
        return float(self.parameters['MAIN_DET_CONF_THRESHOLD'])


    def _split_main_and_low_conf_detections(self, detections):
        main = []
        low = []
        main_thr = self._main_confidence_threshold()
        low_thr = float(self.parameters["LOW_DET_CONF_THRESHOLD"])
        for det in detections:
            c = float(det.get("conf", 0.0))
            if c >= main_thr:
                main.append(det)
            elif c >= low_thr:
                low.append(det)
        return main, low


    def _is_likely_duplicate_new_detection(self, det, active_stable_ids, frame_id):
        if not self.modules['duplicate_suppression']:
            return False
        dbox = det["box"]
        dcls = int(det.get("cls", -1))
        for sid, mem in self.track_memory.items():
            if (self.modules['conservative_assignment'] or self.modules['guard_missing_owners']) and sid not in active_stable_ids:
                continue  # A rejected old identity must not erase a new observation.
            if not mem.get("confirmed", False):
                continue
            if sid not in active_stable_ids and (frame_id - int(mem.get("last_frame", frame_id))) > int(self.parameters["DUPLICATE_RECENT_FRAMES"]):
                continue
            mem_cls = int(mem.get("dominant_cls", mem["cls"]))
            if mem_cls != dcls:
                continue
            mbox = mem["bbox"]
            iou = compute_iou(mbox, dbox)
            dx = abs(float(mbox[0]) - float(dbox[0]))
            dy = abs(float(mbox[1]) - float(dbox[1]))
            w_ref = max(1.0, min(float(mbox[2]), float(dbox[2])))
            h_ref = max(1.0, min(float(mbox[3]), float(dbox[3])))
            ox1, oy1 = float(mbox[0] - mbox[2] / 2), float(mbox[1] - mbox[3] / 2)
            ox2, oy2 = float(mbox[0] + mbox[2] / 2), float(mbox[1] + mbox[3] / 2)
            nx1, ny1 = float(dbox[0] - dbox[2] / 2), float(dbox[1] - dbox[3] / 2)
            nx2, ny2 = float(dbox[0] + dbox[2] / 2), float(dbox[1] + dbox[3] / 2)
            inter_w = max(0.0, min(ox2, nx2) - max(ox1, nx1))
            inter_h = max(0.0, min(oy2, ny2) - max(oy1, ny1))
            contain = (inter_w * inter_h) / max(1.0, float(dbox[2] * dbox[3]))
            if iou >= float(self.parameters["NEW_TRACK_SUPPRESS_IOU"]) or contain >= 0.82:
                return True
            if dx <= 0.28 * w_ref and dy <= 0.55 * h_ref:
                return True
        return False


    def _is_cross_class_conflict_new_detection(self, det, active_stable_ids, frame_id):
        if not self.modules['duplicate_suppression'] or not self.modules['species_rules']:
            return False
        dbox = det["box"]
        dcls = int(det.get("cls", -1))
        dconf = float(det.get("conf", 0.0))
        for sid, mem in self.track_memory.items():
            if (self.modules['conservative_assignment'] or self.modules['guard_missing_owners']) and sid not in active_stable_ids:
                continue  # Missing hosts cannot erase observations of another class.
            if not mem.get("confirmed", False):
                continue
            if sid not in active_stable_ids and (frame_id - int(mem.get("last_frame", frame_id))) > int(self.parameters["DUPLICATE_RECENT_FRAMES"]):
                continue
            mem_cls = int(mem.get("dominant_cls", mem["cls"]))
            if mem_cls == dcls:
                continue
            if int(self._effective_det_cls(det, mem_cls)) != mem_cls:
                continue
            mbox = mem["bbox"]
            if not self._is_duplicate_overlap(mbox, dbox):
                continue
            recent_host = (
                int(frame_id - int(mem.get("last_frame", frame_id))) <= max(1, int(self.max_lost_frames) + 1)
                or int(mem.get("id_lock_until", 0)) >= int(frame_id)
            )
            if not recent_host:
                continue
            host_conf = float(mem.get("conf", 0.0))
            switch_conf = float(self.parameters["BEE_CLASS_SWITCH_MIN_CONF"]) if mem_cls == int(self.hornet_class_id) else float(self.parameters["HORNET_CLASS_SWITCH_MIN_CONF"])
            overlap_iou = compute_iou(mbox, dbox)
            decisive_conf = max(switch_conf + 0.08, host_conf + 0.16)
            if dconf < decisive_conf:
                return True
            if overlap_iou >= 0.55 and dconf < host_conf + 0.24:
                return True
        return False


    def _is_duplicate_overlap(self, box_a, box_b):
        iou = compute_iou(box_a, box_b)
        if iou >= float(self.parameters["NEW_TRACK_SUPPRESS_IOU"]):
            return True
        dx = abs(float(box_a[0]) - float(box_b[0]))
        dy = abs(float(box_a[1]) - float(box_b[1]))
        w_ref = max(1.0, min(float(box_a[2]), float(box_b[2])))
        h_ref = max(1.0, min(float(box_a[3]), float(box_b[3])))
        if dx <= float(self.parameters["NEW_TRACK_SUPPRESS_DX_FACTOR"]) * w_ref and dy <= float(self.parameters["NEW_TRACK_SUPPRESS_DY_FACTOR"]) * h_ref:
            return True
        ax1, ay1 = float(box_a[0] - box_a[2] / 2), float(box_a[1] - box_a[3] / 2)
        ax2, ay2 = float(box_a[0] + box_a[2] / 2), float(box_a[1] + box_a[3] / 2)
        bx1, by1 = float(box_b[0] - box_b[2] / 2), float(box_b[1] - box_b[3] / 2)
        bx2, by2 = float(box_b[0] + box_b[2] / 2), float(box_b[1] + box_b[3] / 2)
        inter_w = max(0.0, min(ax2, bx2) - max(ax1, bx1))
        inter_h = max(0.0, min(ay2, by2) - max(ay1, by1))
        inter_area = inter_w * inter_h
        contain = inter_area / max(1.0, float(box_b[2] * box_b[3]))
        return contain >= 0.82


    def _overlap_det_priority(self, det):
        raw_id = int(det.get("raw_track_id", -1))
        sid = self.raw_to_stable.get(raw_id, None)
        if sid is not None and sid in self.track_memory:
            mem = self.track_memory[sid]
            confirmed = 1 if mem.get("confirmed", False) else 0
            detected_count = int(mem.get("detected_count", 0))
            hits = int(mem.get("hits", 0))
            return (confirmed, detected_count, hits, float(det.get("conf", 0.0)))
        return (0, 0, 0, float(det.get("conf", 0.0)))


    def _stage_prepare(self, ctx):
        ctx.current_frame_data = []
        ctx.ignored_frame_data = []
        ctx.active_stable_ids = set()
        ctx.bee_areas = []
        ctx.relink_diag = {"timing": 0, "size": 0, "dist": 0, "score": 0, "class": 0}
        nms_iou = self.adaptive_nms_iou(ctx.frame)

        detections_all = []
        ctx.pose_by_index = {}
        if ctx.yolo_result.boxes is not None and len(ctx.yolo_result.boxes) > 0:
            boxes = ctx.yolo_result.boxes.xywh.cpu().numpy()
            if ctx.yolo_result.boxes.id is not None:
                track_ids = ctx.yolo_result.boxes.id.cpu().numpy().astype(int)
            else:
                track_ids = np.arange(len(boxes), dtype=int) + int(ctx.frame_id) * 10000
            classes = ctx.yolo_result.boxes.cls.cpu().numpy().astype(int)
            confidences = ctx.yolo_result.boxes.conf.cpu().numpy()
            indices = getattr(ctx.yolo_result.boxes, 'det_index', None)
            if indices is None:
                indices = np.arange(len(boxes))
            poses = self._poses(ctx.yolo_result)
            if poses is not None:
                ctx.pose_by_index = dict(zip(indices, poses))
            region = getattr(self, 'region', None)
            if region:
                region = region.at(ctx.frame_id)
                mask = region.select(boxes, poses)
                boxes, track_ids, classes, confidences, indices = (
                    np.asarray(a)[mask] for a in (boxes,track_ids,classes,confidences,indices))
            detections_all = self.custom_nms(boxes, track_ids, classes, confidences, nms_iou, indices)
            if region:
                detections_all = region.limit(detections_all, ctx.pose_by_index)
        ctx.detections, ctx.low_conf_detections = self._split_main_and_low_conf_detections(detections_all)
        self._association_reservations = {}
        ctx.profile_mark(f"detections_ready n={len(ctx.detections)} low={len(ctx.low_conf_detections)}", ctx.frame_id)
        bee_heights = [float(d["box"][3]) for d in ctx.detections if int(d.get("cls", -1)) == int(self.bee_class_id)]
        bee_widths = [float(d["box"][2]) for d in ctx.detections if int(d.get("cls", -1)) == int(self.bee_class_id)]
        median_bee_h = float(np.median(bee_heights)) if bee_heights else 40.0
        self.current_edge_margin = max(1.0, 0.5 * median_bee_h)
        if bee_widths:
            self.current_median_bee_w = max(1.0, float(np.median(bee_widths)))
        for det in ctx.detections:
            edge_dist = self._distance_to_nearest_edge(det["box"], ctx.width, ctx.height)
            self._update_edge_history(det.get("raw_track_id", -1), ctx.frame_id, edge_dist)
            det["reid"] = self._extract_reid_embedding(ctx.frame, det["box"]) if ctx.reid_enabled else None
        ctx.profile_mark("reid_done", ctx.frame_id)

