"""Detection postprocessing: relink; uses the analyzer's shared per-video state."""
import numpy as np
from .geometry import bbox_distance
try:
    from scipy.optimize import linear_sum_assignment
except Exception:
    linear_sum_assignment = None


class RelinkMixin:
    def _valid_relink_timing(self, frames_diff, min_delay_override=None):
        min_delay = self.min_reappear_delay_frames if min_delay_override is None else max(1, int(min_delay_override))
        return min_delay <= int(frames_diff) <= self.retrieval_window


    def _drop_max_dx_px(self):
        return max(1.0, 5.0 * max(1.0, float(self.current_median_bee_w)))


    def _relink_score_gate(self, gate_with_appearance, gate_without_appearance):
        return gate_with_appearance if self.modules["roi_similarity"] else gate_without_appearance


    def _is_disappear_near_edge(self, box):
        if self.frame_width <= 0 or self.frame_height <= 0:
            return False
        return self._is_near_edge(box, self.frame_width, self.frame_height, self.current_edge_margin)


    def _is_edge_exit_track(self, mem):
        history = list(mem.get("history", []))
        hist_need = max(4, int(self.parameters["EDGE_EXIT_HISTORY_FRAMES"]))
        if len(history) < hist_need:
            return False
        boxes = [np.array(box, dtype=float) for _, box in history[-hist_need:]]
        distances = [
            self._distance_to_nearest_edge(box, self.frame_width, self.frame_height)
            for box in boxes
        ]
        if not distances or distances[-1] > float(self.current_edge_margin):
            return False
        tol = float(self.parameters["EDGE_EXIT_MONO_TOL_PX"])
        deltas = [float(distances[idx] - distances[idx - 1]) for idx in range(1, len(distances))]
        inward_steps = sum(1 for dv in deltas if dv <= tol)
        min_inward = max(2, int(np.ceil(0.65 * len(deltas))))
        if inward_steps < min_inward:
            return False
        total_drop = float(distances[0] - distances[-1])
        min_drop = max(float(self.parameters["EDGE_EXIT_MIN_TOTAL_DROP_PX"]), 0.20 * float(self.current_edge_margin))
        return total_drop >= min_drop


    def _drop_speed_cm_s(self, old_x, old_y, new_x, new_y, frames_diff):
        if self.current_scale_px_per_cm <= 0 or self.current_fps <= 0:
            return None
        dt = max(1e-6, float(frames_diff) / float(self.current_fps))
        dist_px = float(np.hypot(float(new_x) - float(old_x), float(new_y) - float(old_y)))
        return float(dist_px / float(self.current_scale_px_per_cm) / dt)


    def _drop_speed_ok(self, old_x, old_y, new_x, new_y, frames_diff, ref_h=1.0):
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return False
        speed_cm_s = self._drop_speed_cm_s(old_x, old_y, new_x, new_y, frames_diff)
        if speed_cm_s is not None:
            return float(self.parameters["DROP_SPEED_MIN_CM_S"]) <= speed_cm_s <= float(self.parameters["DROP_SPEED_MAX_CM_S"])
        dy = float(new_y) - float(old_y)
        h_ref = max(1.0, float(ref_h))
        speed_h = dy / max(1.0, float(frames_diff) * h_ref)
        return float(self.parameters["DROP_SPEED_MIN_H_PER_FRAME_FALLBACK"]) <= speed_h <= float(self.parameters["DROP_SPEED_MAX_H_PER_FRAME_FALLBACK"])


    def _relink_diag_hit(self, diag, key):
        if self.enable_relink_debug and diag is not None and key in diag:
            diag[key] += 1


    def _has_downward_reappear_hint(self, mem, detections):
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return False
        if int(self._memory_ref_cls(mem)) != int(self.bee_class_id):
            return False
        last_box = mem["bbox"]
        cls_id = self._memory_ref_cls(mem)
        ref_raw_id = int(mem.get("raw_track_id", -1))
        old_x, old_y, old_w, old_h = [float(v) for v in last_box]
        min_dy = max(1.0, min(float(self.parameters["PENDING_DROP_HINT_MIN_DY_PX"]), float(self.parameters["PENDING_DROP_HINT_MIN_DY_FACTOR"]) * max(1.0, old_h)))
        max_dx = self._drop_max_dx_px()
        for det in detections:
            if int(self._effective_det_cls(det, cls_id)) != int(cls_id):
                continue
            x, y, w, h = [float(v) for v in det["box"]]
            dy = y - old_y
            if dy < min_dy:
                continue
            dx = abs(x - old_x)
            if dx > max_dx:
                continue
            area_ratio = max(
                max(1.0, float(old_w * old_h)),
                max(1.0, float(w * h))
            ) / max(1.0, min(float(old_w * old_h), float(w * h)))
            if area_ratio > float(self.parameters["PENDING_DROP_HINT_MAX_AREA_RATIO"]):
                continue
            if not self._drop_speed_ok(old_x, old_y, x, y, 1, ref_h=old_h):
                continue
            if ref_raw_id >= 0 and int(det.get("raw_track_id", -999999)) == ref_raw_id:
                return True
            if self._is_recent_region_sparse(x, y, min(old_w, w)):
                return True
        return False


    def _make_slip_candidate(self, mem, frame_id):
        vx = 0.0
        vy = 0.0
        hist = mem.get("history", [])
        if len(hist) >= 2:
            f1, b1 = hist[-2]
            f2, b2 = hist[-1]
            dt = max(1, int(f2 - f1))
            vx = float((b2[0] - b1[0]) / dt)
            vy = float((b2[1] - b1[1]) / dt)
        return {
            'disappeared_at': int(frame_id),
            'last_position': np.array(mem['bbox'], dtype=float),
            'last_roi': mem.get('roi'),
            'cls': int(mem.get("dominant_cls", mem['cls'])),
            'raw_track_id': int(mem.get("raw_track_id", -1)),
            'last_velocity': (vx, vy),
            'edge_disappear': bool(self._is_edge_exit_track(mem))
        }


    def _try_drop_relink(self, frame, frame_id, det, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return None
        if int(det.get("cls", -1)) != int(self.bee_class_id):
            return None
        x, y, w, h = det["box"]
        roi_new = None
        if self.modules["roi_similarity"]:
            roi_new, _ = self.extract_roi(frame, x, y, w, h)
        score_gate = self._relink_score_gate(self.parameters["DROP_RELINK_SIM_THRESH"], self.parameters["DROP_RELINK_SCORE_GATE_NO_APP"])
        candidates = []

        for slip_id, slip_info in list(self.slip_candidates.items()):
            mem = self.track_memory.get(int(slip_id), None)
            if mem is None or mem.get("state") != "pending_lost":
                continue
            if bool(slip_info.get("edge_disappear", False)):
                continue
            if int(slip_info.get("cls", -1)) != int(self.bee_class_id):
                continue
            frames_diff = frame_id - int(slip_info['disappeared_at'])
            if frames_diff > self.retrieval_window:
                del self.slip_candidates[slip_id]
                continue
            if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                self._relink_diag_hit(diag, "timing")
                continue
            if int(self._effective_det_cls(det, slip_info['cls'])) != int(slip_info['cls']):
                self._relink_diag_hit(diag, "class")
                continue
            if self._raw_id_claim_conflict(det, slip_id, frame_id):
                self._relink_diag_hit(diag, "class")
                continue

            old_box = np.array(slip_info['last_position'], dtype=float)
            old_x, old_y, old_w, old_h = [float(v) for v in old_box]
            dx = float(x - old_x)
            dy = float(y - old_y)
            dist = float(np.hypot(dx, dy))
            if dy <= 0.0:
                self._relink_diag_hit(diag, "dist")
                continue
            horizontal_shift = abs(float(x - old_x))
            max_horizontal = self._drop_max_dx_px()
            if horizontal_shift > max_horizontal:
                self._relink_diag_hit(diag, "dist")
                continue
            area_ratio = max(
                max(1.0, float(old_w * old_h)),
                max(1.0, float(w * h))
            ) / max(1.0, min(float(old_w * old_h), float(w * h)))
            if area_ratio > float(self.parameters["PENDING_DROP_HINT_MAX_AREA_RATIO"]):
                self._relink_diag_hit(diag, "size")
                continue
            occ_count = self._recent_bee_presence_count(x, y, min(old_w, float(w)))
            is_sparse_target = self._is_recent_region_sparse(x, y, min(old_w, float(w)))
            sim = self._relink_roi_similarity(slip_info.get('last_roi'), roi_new)
            if not self._drop_speed_ok(old_x, old_y, x, y, frames_diff, ref_h=old_h):
                self._relink_diag_hit(diag, "timing")
                continue
            if occ_count >= int(self.parameters["DROP_OCCUPANCY_STRONG_COUNT"]):
                min_dy = float(self.parameters["DROP_OCCUPANCY_MIN_DY_FACTOR"]) * max(1.0, old_h)
                min_dist = float(self.parameters["DROP_OCCUPANCY_DIST_FACTOR"]) * max(1.0, old_h)
                if dy < min_dy and dist < min_dist:
                    self._relink_diag_hit(diag, "dist")
                    continue

            occupy_pen = 0.07 * max(0.0, float(occ_count))
            compete_pen = self._soft_compete_penalty(det["box"], slip_id, frame_id, dist)
            low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip_info, low_conf_detections))
            same_raw_bonus = 0.24 if int(det.get("raw_track_id", -999999)) == int(slip_info.get("raw_track_id", -1)) and int(slip_info.get("raw_track_id", -1)) >= 0 else 0.0

            score = (
                -0.0018 * horizontal_shift
                -0.0004 * max(0.0, dy)
                +0.0016 * max(0.0, min(old_w, float(w)) * 2.0 - horizontal_shift)
                +0.0010 * min(frames_diff, 30.0)
                +(0.0025 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"]) if is_sparse_target else 0.0)
                +(0.55 * sim if self.modules["roi_similarity"] else 0.0)
                +low_conf_bonus
                +same_raw_bonus
                -occupy_pen
                -compete_pen
            )
            if score >= score_gate:
                candidates.append((
                    float(horizontal_shift),
                    float(dist),
                    int(frames_diff),
                    -float(score),
                    int(slip_info['disappeared_at']),
                    int(slip_id)
                ))
            else:
                self._relink_diag_hit(diag, "score")

        if not candidates:
            return None
        candidates.sort(key=lambda t: (t[0], t[1], t[2], t[3], t[4], t[5]))
        return int(candidates[0][5])


    def _try_general_relink(self, frame, frame_id, det, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['general_relink'] or not self.modules['species_rules']:
            return None
        if int(det.get("cls", -1)) != int(self.bee_class_id):
            return None
        x, y, w, h = det["box"]
        roi_new = None
        if self.modules["roi_similarity"]:
            roi_new, _ = self.extract_roi(frame, x, y, w, h)
        score_gate = self._relink_score_gate(self.parameters["GENERAL_RELINK_SIM_THRESH"], self.parameters["GENERAL_RELINK_SCORE_GATE_NO_APP"])
        candidates = []

        for slip_id, slip_info in list(self.slip_candidates.items()):
            mem = self.track_memory.get(int(slip_id), None)
            if mem is None or mem.get("state") != "pending_lost":
                continue
            if bool(slip_info.get("edge_disappear", False)):
                continue
            if int(slip_info.get("cls", -1)) != int(self.bee_class_id):
                continue
            frames_diff = frame_id - int(slip_info['disappeared_at'])
            if not self._valid_relink_timing(frames_diff, min_delay_override=None):
                self._relink_diag_hit(diag, "timing")
                continue
            if int(self._effective_det_cls(det, slip_info['cls'])) != int(slip_info['cls']):
                self._relink_diag_hit(diag, "class")
                continue
            if self._raw_id_claim_conflict(det, slip_id, frame_id):
                self._relink_diag_hit(diag, "class")
                continue

            old_box = np.array(slip_info['last_position'], dtype=float)
            invalid, dist, dy, dist_gate = self._geometry_hard_invalid(old_box, det["box"], dist_factor=float(self.parameters["GENERAL_RELINK_DIST_FACTOR"]) * 1.15)
            if invalid:
                self._relink_diag_hit(diag, "dist")
                continue

            old_x, old_y, old_w, old_h = [float(v) for v in old_box]
            if not self._drop_speed_ok(old_x, old_y, x, y, max(1, frames_diff), ref_h=old_h):
                self._relink_diag_hit(diag, "timing")
                continue
            occ_count = self._recent_bee_presence_count(x, y, min(old_w, w))
            is_sparse_target = self._is_recent_region_sparse(x, y, min(old_w, w))
            sim = self._relink_roi_similarity(slip_info.get('last_roi'), roi_new)
            occupy_pen = 0.05 * max(0.0, float(occ_count))
            compete_pen = self._soft_compete_penalty(det["box"], slip_id, frame_id, dist)
            low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip_info, low_conf_detections))
            same_raw_bonus = 0.18 if int(det.get("raw_track_id", -999999)) == int(slip_info.get("raw_track_id", -1)) and int(slip_info.get("raw_track_id", -1)) >= 0 else 0.0

            score = (
                -0.06 * (dist / max(1.0, dist_gate))
                +0.0010 * min(frames_diff, 30.0)
                +0.0011 * max(0.0, dy)
                -0.0016 * max(0.0, -dy)
                +(0.0020 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"]) if is_sparse_target else 0.0)
                +(0.70 * sim if self.modules["roi_similarity"] else 0.0)
                +low_conf_bonus
                +same_raw_bonus
                -occupy_pen
                -compete_pen
            )
            if score >= score_gate:
                candidates.append((
                    float(abs(x - old_x)),
                    float(dist),
                    int(frames_diff),
                    -float(score),
                    int(slip_info['disappeared_at']),
                    int(slip_id)
                ))
            else:
                self._relink_diag_hit(diag, "score")

        if not candidates:
            return None
        candidates.sort(key=lambda t: (t[0], t[1], t[2], t[3], t[4], t[5]))
        return int(candidates[0][5])


    def _try_relaxed_nearest_relink(self, frame_id, det, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['general_relink'] or not self.modules['species_rules']:
            return None
        x, y, w, h = det["box"]
        best_match_id = None
        best_rank = None

        for slip_id, slip_info in list(self.slip_candidates.items()):
            frames_diff = frame_id - int(slip_info['disappeared_at'])
            if not self._valid_relink_timing(frames_diff, min_delay_override=None):
                self._relink_diag_hit(diag, "timing")
                continue
            if int(self._effective_det_cls(det, slip_info['cls'])) != int(slip_info['cls']):
                self._relink_diag_hit(diag, "class")
                continue

            old_box = np.array(slip_info['last_position'], dtype=float)
            invalid, dist, dy, dist_gate = self._geometry_hard_invalid(old_box, det["box"], dist_factor=3.6)
            if invalid:
                self._relink_diag_hit(diag, "dist")
                continue

            old_x, old_y, old_w, old_h = [float(v) for v in old_box]
            occ_count = self._recent_bee_presence_count(x, y, min(old_w, w))
            speed_pen = 0.0 if self._drop_speed_ok(old_x, old_y, x, y, max(1, frames_diff), ref_h=old_h) else 0.08
            edge_pen = 0.08 if bool(slip_info.get("edge_disappear", False)) else 0.0
            compete_pen = self._soft_compete_penalty(det["box"], slip_id, frame_id, dist)
            low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip_info, low_conf_detections))

            score = (
                dist / max(1.0, dist_gate)
                +0.35 * max(0.0, -dy) / max(1.0, old_h)
                -0.12 * max(0.0, dy) / max(1.0, old_h)
                +0.03 * max(0.0, float(occ_count))
                +speed_pen
                +edge_pen
                +compete_pen
                -low_conf_bonus
                -0.03 * min(frames_diff, 30.0)
            )
            rank = (
                float(abs(x - old_x)),
                float(dist),
                float(score),
                int(slip_info['disappeared_at']),
                int(slip_id)
            )
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_match_id = int(slip_id)

        return best_match_id


    def _is_static_track(self, mem):
        if self.modules['species_rules'] and self._memory_ref_cls(mem) != int(self.bee_class_id):
            return False
        history = mem.get("history", [])
        need = int(self.parameters["STATIC_HISTORY_MIN_HITS"])
        if not mem.get("confirmed", False) or len(history) < need or self._is_edge_exit_track(mem):
            return False
        boxes = np.asarray([box for _, box in history], dtype=float)
        span = float(np.hypot(np.ptp(boxes[:, 0]), np.ptp(boxes[:, 1])))
        size = max(1.0, min(float(mem["bbox"][2]), float(mem["bbox"][3])))
        return span <= float(self.parameters["STATIC_MAX_DISPLACEMENT_FACTOR"]) * size


    def _has_hornet_identity_memory(self, mem):
        anchor = int(mem.get('hornet_occl_anchor_frame', -1))
        return (self.modules['separate_identity_memory'] and self.modules['species_rules']
                and self.modules['hornet_occlusion'] and self._memory_ref_cls(mem) == int(self.bee_class_id)
                and anchor >= 0 and int(mem['last_frame']) - anchor <= self.retrieval_window)


    def _dormant_memory_limit(self, mem):
        seconds = float(self.parameters['DORMANT_STATIC_SECONDS']) if self.modules['dormant_static_relink'] else 0.0
        if self._has_hornet_identity_memory(mem):
            seconds = max(seconds, float(self.parameters['HORNET_IDENTITY_MEMORY_SECONDS']))
        return seconds * self.current_fps


    def _prune_dormant_tracks(self, frame_id):
        for sid, mem in list(self.dormant_tracks.items()):
            if frame_id - mem["last_frame"] > self._dormant_memory_limit(mem) or self.current_camera_motion.get("active", False):
                del self.dormant_tracks[sid]


    def _remember_dormant_track(self, stable_id, mem, frame_id):
        if not self._is_static_track(mem):
            return
        limit = self._dormant_memory_limit(mem)
        if frame_id - mem["last_frame"] > limit or self.current_camera_motion.get("active", False):
            return
        self.dormant_tracks[stable_id] = dict(mem, state="dormant")
        # Remove every historical raw-ID alias; dormant matching never trusts it.
        for raw_id, sid in list(self.raw_to_stable.items()):
            if sid == stable_id:
                del self.raw_to_stable[raw_id]


    def _try_dormant_static_relink(self, frame_id, det, active_stable_ids, detections=None):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules["dormant_static_relink"] and not (
                self.modules['separate_identity_memory'] and self.modules['hornet_occlusion']):
            return None
        self._prune_dormant_tracks(frame_id)
        if self.current_camera_motion.get("active", False):
            return None
        if float(det.get("conf", 0.0)) < self._main_confidence_threshold():
            return None
        for sid in active_stable_ids:
            active = self.track_memory.get(sid)
            if active is not None and self._memory_ref_cls(active) == int(det["cls"]) and self._is_duplicate_overlap(active["bbox"], det["box"]):
                return None
        # Include expiring tracks: assignment precedes retirement in this frame.
        candidates = dict(self.dormant_tracks)
        candidates.update({
            sid: mem for sid, mem in self.track_memory.items()
            if frame_id - mem["last_frame"] > self.max_lost_frames
        })
        matches = []
        for sid, mem in candidates.items():
            if sid in active_stable_ids or not self._is_static_track(mem):
                continue
            if not 0 < frame_id - mem["last_frame"] <= self._dormant_memory_limit(mem):
                continue
            if int(det["cls"]) != self._memory_ref_cls(mem) or self._raw_id_claim_conflict(det, sid, frame_id):
                continue
            old = mem["bbox"]
            new = det["box"]
            size_ratio = max(max(float(old[i]), float(new[i])) / max(1.0, min(float(old[i]), float(new[i]))) for i in (2, 3))
            size = max(1.0, min(float(old[2]), float(old[3]), float(new[2]), float(new[3])))
            if size_ratio > float(self.parameters["STATIC_RELINK_SIZE_RATIO"]):
                continue
            if bbox_distance(old, new) > float(self.parameters["STATIC_RELINK_DIST_FACTOR"]) * size:
                continue
            matches.append(sid)
        # Ambiguous stationary neighbours cannot establish identity.
        if len(matches) != 1:
            return None
        sid = matches[0]
        old = candidates[sid]['bbox']
        for other in detections or []:
            if other is det or int(other['cls']) != self._memory_ref_cls(candidates[sid]):
                continue
            box = other['box']
            size = max(1.0, min(float(old[2]), float(old[3]), float(box[2]), float(box[3])))
            ratio = max(max(float(old[i]), float(box[i])) / max(1.0, min(float(old[i]), float(box[i]))) for i in (2, 3))
            if (ratio <= float(self.parameters['STATIC_RELINK_SIZE_RATIO'])
                    and bbox_distance(old, box) <= float(self.parameters['STATIC_RELINK_DIST_FACTOR']) * size):
                return None
        self.track_memory[sid] = candidates[sid]
        self.dormant_tracks.pop(sid, None)
        self.slip_candidates.pop(sid, None)
        return sid


    def _clamp_drop_bbox(self, old_box, new_box):
        old_x, old_y, old_w, old_h = old_box
        new_x, new_y, new_w, new_h = new_box
        old_area = max(1.0, old_w * old_h)
        new_area = max(1.0, new_w * new_h)
        area_ratio = max(old_area, new_area) / min(old_area, new_area)
        if area_ratio > 2.4:
            return np.array([new_x, new_y, old_w, old_h], dtype=float)
        return np.array([new_x, new_y, new_w, new_h], dtype=float)


    def _is_near_edge(self, box, width, height, margin=None):
        if margin is None:
            margin = self.parameters['EDGE_MARGIN_PX']
        x, y, w, h = box
        return (x - w / 2 <= margin or x + w / 2 >= width - margin or
                y - h / 2 <= margin or y + h / 2 >= height - margin)


    def _distance_to_nearest_edge(self, box, width, height):
        x, y, w, h = box
        left = x - w / 2
        right = width - (x + w / 2)
        top = y - h / 2
        bottom = height - (y + h / 2)
        return float(min(left, right, top, bottom))


    def _update_edge_history(self, raw_track_id, frame_id, edge_distance):
        if raw_track_id is None or int(raw_track_id) < 0:
            return
        rid = int(raw_track_id)
        hist = self.edge_track_history.setdefault(rid, [])
        hist.append((int(frame_id), float(edge_distance)))
        if len(hist) > 6:
            del hist[0]


    def _edge_entry_priority(self, raw_track_id):
        if raw_track_id is None or int(raw_track_id) < 0:
            return True
        rid = int(raw_track_id)
        hist = self.edge_track_history.get(rid, [])
        if len(hist) < 3:
            return True
        dists = [v for _, v in hist[-3:]]
        return (dists[2] > dists[1] + 1.0) and (dists[1] > dists[0] + 1.0)


    def _prime_pending_candidates(self, frame, frame_id, active_stable_ids, detections):
        if not self.modules['species_rules']:
            return
        for stable_id, mem in list(self.track_memory.items()):
            if stable_id in active_stable_ids:
                continue
            if mem.get("state") in ("dead", "pending_lost"):
                continue
            if not mem.get("confirmed", False):
                continue
            if int(self._memory_ref_cls(mem)) != int(self.bee_class_id):
                continue
            frames_lost = frame_id - int(mem.get("last_frame", frame_id))
            if frames_lost <= 0 or frames_lost > self.max_lost_frames:
                continue

            x, y, w, h = mem["bbox"]
            roi_now, _ = self.extract_roi(frame, x, y, w, h)
            is_empty = self.roi_is_empty(mem.get("roi"), roi_now) if mem.get("roi") is not None else False
            has_drop_hint = self._has_downward_reappear_hint(mem, detections)
            if self._is_edge_exit_track(mem):
                continue
            hornet_cover_hold = self._should_hold_bee_occlusion(mem, frame_id, detections)
            if is_empty and hornet_cover_hold and not has_drop_hint:
                continue
            empty_confirmed = bool(is_empty) and int(frames_lost) >= int(self.pending_empty_confirm_frames)
            if not has_drop_hint and not empty_confirmed:
                continue

            mem["state"] = "pending_lost"
            if stable_id not in self.slip_candidates:
                slip = self._make_slip_candidate(mem, frame_id)
                self.slip_candidates[stable_id] = slip


    def _apply_conservation_relink(self, frame, frame_id, detections, unmatched_indices, width, height, camera_shift):
        if not self.modules['gap_recovery']:
            return {}
        if not self.modules['general_relink'] or not self.modules['species_rules']:
            return {}
        if camera_shift > 12.0:
            return {}

        bee_heights = [float(d["box"][3]) for d in detections if d["cls"] == self.bee_class_id]
        median_bee_h = float(np.median(bee_heights)) if bee_heights else 40.0
        edge_margin = max(1.0, 0.5 * median_bee_h)
        pending_ids = []
        for sid, info in self.slip_candidates.items():
            if sid not in self.track_memory:
                continue
            mem = self.track_memory[sid]
            if mem.get("state") == "dead":
                continue
            frames_diff = frame_id - int(info['disappeared_at'])
            if frames_diff > self.retrieval_window:
                continue
            if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                continue
            pending_ids.append(sid)
        if not pending_ids or not unmatched_indices:
            return {}

        candidate_pairs = []
        score_gate = self._relink_score_gate(self.parameters["CONSERVE_RELINK_MIN_SCORE"], self.parameters["CONSERVE_RELINK_SCORE_GATE_NO_APP"])
        for i in unmatched_indices:
            det = detections[i]
            raw_id = det.get("raw_track_id", -1)
            edge_dist = self._distance_to_nearest_edge(det["box"], width, height)
            self._update_edge_history(raw_id, frame_id, edge_dist)
            if self._is_near_edge(det["box"], width, height, edge_margin) and self._edge_entry_priority(raw_id):
                continue

            roi_new = None
            if self.modules["roi_similarity"]:
                roi_new, _ = self.extract_roi(frame, det["box"][0], det["box"][1], det["box"][2], det["box"][3])

            for sid in pending_ids:
                slip = self.slip_candidates[sid]
                if int(self._effective_det_cls(det, slip['cls'])) != int(slip['cls']):
                    continue
                if self._is_near_edge(slip['last_position'], width, height, edge_margin):
                    continue

                old_x, old_y, old_w, old_h = slip['last_position']
                new_x, new_y, new_w, _ = det["box"]
                dx = float(new_x - old_x)
                dy = float(new_y - old_y)
                dist = float(np.hypot(dx, dy))
                if dist > self.parameters["GENERAL_RELINK_DIST_FACTOR"] * np.sqrt(max(1.0, float(old_w * old_h))):
                    continue
                if abs(dx) > min(float(old_w), float(new_w)) * 5.0:
                    continue

                sim = self._relink_roi_similarity(slip.get('last_roi'), roi_new)
                frames_diff = frame_id - int(slip['disappeared_at'])
                occ_count = self._recent_bee_presence_count(new_x, new_y, min(float(old_w), float(new_w)))
                sparse_target = self._is_recent_region_sparse(new_x, new_y, min(float(old_w), float(new_w)))
                score = (
                    -0.0020 * abs(dx)
                    -0.0010 * max(0.0, -dy)
                    +0.0015 * max(0.0, dy)
                    +0.0010 * min(frames_diff, 30.0)
                    -0.0010 * max(0.0, float(occ_count))
                    +(0.0020 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"]) if sparse_target else 0.0)
                    +(0.70 * sim if self.modules["roi_similarity"] else 0.0)
                )
                if score >= score_gate:
                    candidate_pairs.append((
                        float(abs(dx)),
                        float(dist),
                        0 if sparse_target else 1,
                        -float(score),
                        int(slip['disappeared_at']),
                        i,
                        sid
                    ))

        candidate_pairs.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
        assigned_det = set()
        assigned_sid = set()
        forced = {}
        for _, _, _, _, _, det_idx, sid in candidate_pairs:
            if det_idx in assigned_det or sid in assigned_sid:
                continue
            forced[det_idx] = sid
            assigned_det.add(det_idx)
            assigned_sid.add(sid)
        return forced


    def _global_pending_relink(self, frame, frame_id, detections, unmatched_indices, width, height, camera_shift, low_conf_detections=None, diag=None):
        if not self.modules['gap_recovery']:
            return {}
        if not self.modules['drop_relink'] or not self.modules['species_rules']:
            return {}
        if not self.modules["global_relink"]:
            return {}

        pending_ids = []
        for sid, info in list(self.slip_candidates.items()):
            if sid not in self.track_memory:
                del self.slip_candidates[sid]
                continue
            if bool(info.get("edge_disappear", False)):
                continue
            frames_diff = int(frame_id - int(info.get('disappeared_at', frame_id)))
            if frames_diff > int(self.retrieval_window):
                del self.slip_candidates[sid]
                continue
            if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                continue
            mem = self.track_memory.get(sid, None)
            if mem is None or mem.get("state") in ("dead",) or mem.get("state") != "pending_lost":
                continue
            pending_ids.append(int(sid))

        det_list = [int(i) for i in unmatched_indices]
        if not pending_ids or not det_list:
            return {}

        cost_mat = np.full((len(pending_ids), len(det_list)), 1e6, dtype=np.float32)
        source_map = {}

        for r, sid in enumerate(pending_ids):
            slip = self.slip_candidates[sid]
            if int(slip.get('cls', -1)) != int(self.bee_class_id):
                continue
            old_x, old_y, old_w, old_h = [float(v) for v in slip['last_position']]
            old_area_root = np.sqrt(max(1.0, old_w * old_h))
            for c, di in enumerate(det_list):
                det = detections[di]
                if self._raw_id_claim_conflict(det, sid, frame_id):
                    self._relink_diag_hit(diag, "class")
                    continue
                if int(self._effective_det_cls(det, int(slip['cls']))) != int(slip['cls']):
                    self._relink_diag_hit(diag, "class")
                    continue
                frames_diff = int(frame_id - int(slip['disappeared_at']))
                if not self._valid_relink_timing(frames_diff, min_delay_override=1):
                    self._relink_diag_hit(diag, "timing")
                    continue

                x, y, w, h = [float(v) for v in det["box"]]
                dx = float(x - old_x)
                dy = float(y - old_y)
                if dy <= 0.0:
                    self._relink_diag_hit(diag, "dist")
                    continue
                max_dx = self._drop_max_dx_px()
                horizontal_shift = abs(dx)
                if horizontal_shift > max_dx:
                    self._relink_diag_hit(diag, "dist")
                    continue
                if not self._drop_speed_ok(old_x, old_y, x, y, max(1, frames_diff), ref_h=old_h):
                    self._relink_diag_hit(diag, "timing")
                    continue
                dist = float(np.hypot(dx, dy))
                occ_count = self._recent_bee_presence_count(x, y, min(old_w, w))
                sparse_target = self._is_recent_region_sparse(x, y, min(old_w, w))
                compete_pen = self._soft_compete_penalty(det["box"], sid, frame_id, dist)
                low_conf_bonus = float(self.parameters["LOW_CONF_HINT_WEIGHT"]) * float(self._low_conf_hint_score(slip, low_conf_detections))
                same_raw_bonus = 0.22 if int(det.get("raw_track_id", -999999)) == int(slip.get("raw_track_id", -1)) and int(slip.get("raw_track_id", -1)) >= 0 else 0.0
                speed_cm_s = self._drop_speed_cm_s(old_x, old_y, x, y, frames_diff)
                if speed_cm_s is not None:
                    speed_mid = 0.5 * (float(self.parameters["DROP_SPEED_MIN_CM_S"]) + float(self.parameters["DROP_SPEED_MAX_CM_S"]))
                    speed_dev = abs(speed_cm_s - speed_mid) / max(1.0, speed_mid)
                else:
                    speed_h_per_frame = dy / max(1.0, float(frames_diff) * max(1.0, old_h))
                    speed_mid_h = 0.5 * (float(self.parameters["DROP_SPEED_MIN_H_PER_FRAME_FALLBACK"]) + float(self.parameters["DROP_SPEED_MAX_H_PER_FRAME_FALLBACK"]))
                    speed_dev = abs(speed_h_per_frame - speed_mid_h) / max(1e-6, speed_mid_h)

                norm_dx = horizontal_shift / max(1.0, max_dx)
                norm_dist = dist / max(1.0, old_area_root)
                cost = (
                    1.80 * norm_dx
                    + 0.35 * norm_dist
                    + 0.35 * speed_dev
                    + 0.08 * max(0.0, float(occ_count))
                    + 0.05 * max(0.0, frames_diff - 1)
                    + compete_pen
                    - low_conf_bonus
                    - same_raw_bonus
                )
                if sparse_target:
                    cost -= 0.06 * float(self.parameters["DROP_EMPTY_PRIOR_BONUS"])

                if cost > float(self.parameters["GLOBAL_RELINK_COST_GATE"]):
                    self._relink_diag_hit(diag, "score")
                    continue

                cost_mat[r, c] = float(cost)
                source_map[(r, c)] = "drop_relink"

        results = {}
        if linear_sum_assignment is not None:
            rows, cols = linear_sum_assignment(cost_mat)
            for r, c in zip(rows, cols):
                v = float(cost_mat[r, c])
                if v >= 1e5:
                    continue
                di = det_list[c]
                sid = pending_ids[r]
                src = source_map.get((r, c), "general_relink")
                results[int(di)] = (int(sid), str(src))
        else:
            pairs = []
            for r in range(cost_mat.shape[0]):
                for c in range(cost_mat.shape[1]):
                    v = float(cost_mat[r, c])
                    if v < 1e5:
                        pairs.append((v, r, c))
            pairs.sort(key=lambda t: t[0])
            used_r, used_c = set(), set()
            for _, r, c in pairs:
                if r in used_r or c in used_c:
                    continue
                used_r.add(r)
                used_c.add(c)
                di = det_list[c]
                sid = pending_ids[r]
                src = source_map.get((r, c), "general_relink")
                results[int(di)] = (int(sid), str(src))
        return results


    def _run_relink_routes(self, frame, frame_id, det, active, detections, low, diag):
        for route in self.postprocess_config['pipeline']['relink']:
            if route == 'hornet_resume':
                sid = self._try_hornet_occlusion_resume(frame_id, det, active)
            elif route == 'general_relink':
                sid = self._try_general_relink(frame, frame_id, det, low_conf_detections=low, diag=diag)
            elif route == 'drop_relink':
                sid = self._try_drop_relink(frame, frame_id, det, low_conf_detections=low, diag=diag)
            else:
                sid = self._try_dormant_static_relink(frame_id, det, active, detections)
            if sid is not None:
                return sid, route
        return None, ''
