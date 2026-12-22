"""Detection postprocessing: identity; uses the analyzer's shared per-video state."""
import numpy as np
from .geometry import compute_iou
from .geometry import bbox_distance
try:
    from scipy.optimize import linear_sum_assignment
except Exception:
    linear_sum_assignment = None


class IdentityMixin:
    def _memory_ref_cls(self, mem):
        return int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id)))


    def _effective_det_cls(self, det, ref_cls):
        if not self.modules['species_rules']:
            return int(det.get('cls', -1))
        det_cls = int(det.get("cls", -1))
        det_conf = float(det.get("conf", 0.0))
        ref_cls_i = int(ref_cls)
        if ref_cls_i == int(self.bee_class_id) and det_cls == int(self.hornet_class_id):
            if det_conf < float(self.parameters["HORNET_CLASS_SWITCH_MIN_CONF"]):
                return int(self.bee_class_id)
        if ref_cls_i == int(self.hornet_class_id) and det_cls == int(self.bee_class_id):
            if det_conf < float(self.parameters["BEE_CLASS_SWITCH_MIN_CONF"]):
                return int(self.hornet_class_id)
        return det_cls


    def _soft_compete_penalty(self, det_box, relink_sid, frame_id, relink_dist):
        det_box = np.array(det_box, dtype=float)
        penalty = 0.0
        for sid, mem in self.track_memory.items():
            if int(sid) == int(relink_sid):
                continue
            if not mem.get("confirmed", False):
                continue
            if mem.get("state") == "dead":
                continue
            if (int(frame_id) - int(mem.get("last_frame", frame_id))) > max(1, int(self.max_lost_frames)):
                continue
            comp_box = np.array(mem.get("bbox", det_box), dtype=float)
            comp_dist = float(bbox_distance(det_box, comp_box))
            margin_px = float(self.parameters["RELINK_COMPETE_MARGIN"]) * max(1.0, min(float(det_box[2]), float(comp_box[2])))
            if comp_dist + margin_px < float(relink_dist):
                gap = (float(relink_dist) - float(comp_dist)) / max(1.0, margin_px)
                penalty = max(penalty, min(0.35, 0.12 + 0.10 * max(0.0, gap)))
        return penalty


    def _try_overlap_first_reuse(self, frame_id, det, active_stable_ids):
        if not self.modules['overlap_id_reuse']:
            return None
        det_box = np.array(det["box"], dtype=float)
        det_cls = int(det.get("cls", -1))
        best_sid = None
        best_rank = None
        for sid, mem in self.track_memory.items():
            if sid in active_stable_ids:
                continue
            if mem.get("state") == "dead":
                continue
            if not mem.get("confirmed", False):
                continue
            frames_diff = int(frame_id - int(mem.get("last_frame", frame_id)))
            if frames_diff != 1:
                continue
            if mem.get("state") == "pending_lost":
                continue
            if self._is_edge_exit_track(mem):
                continue
            if self._raw_id_claim_conflict(det, sid, frame_id):
                continue
            mem_cls = int(mem.get("dominant_cls", mem.get("cls", -1)))
            if int(self._effective_det_cls(det, mem_cls)) != mem_cls or det_cls != mem_cls:
                continue
            mem_box = np.array(mem.get("bbox", det_box), dtype=float)
            if not self._is_duplicate_overlap(mem_box, det_box):
                continue

            dist = float(bbox_distance(mem_box, det_box))
            area_ref = max(1.0, float(mem_box[2] * mem_box[3]))
            dist_gate = 2.4 * np.sqrt(area_ref)
            dy = float(det_box[1] - mem_box[1])
            if dy < -0.35 * max(1.0, float(mem_box[3])):
                continue
            if dist > dist_gate and not (dy > 0.0 and self._drop_speed_ok(mem_box[0], mem_box[1], det_box[0], det_box[1], frames_diff, ref_h=mem_box[3])):
                continue

            iou = compute_iou(mem_box, det_box)
            rank = (-float(iou), float(dist), int(frames_diff), int(sid))
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_sid = int(sid)
        return best_sid


    def _stable_gate(self, det_box, mem, frame_id=None):
        mem_box = mem["bbox"] if isinstance(mem, dict) else mem
        area_ref = max(1.0, mem_box[2] * mem_box[3])
        dist_gate = self.parameters["STABLE_MATCH_DIST_FACTOR"] * np.sqrt(area_ref)
        size_ratio_w = max(det_box[2], mem_box[2]) / max(1.0, min(det_box[2], mem_box[2]))
        size_ratio_h = max(det_box[3], mem_box[3]) / max(1.0, min(det_box[3], mem_box[3]))
        size_gate = self.parameters["STABLE_SIZE_RATIO_BASE"]
        if isinstance(mem, dict):
            use_frame = int(mem.get("last_frame", 0) if frame_id is None else frame_id)
            if use_frame <= int(mem.get("size_relax_until", -1)):
                size_gate = self.parameters["STABLE_SIZE_RATIO_RELAXED"]
        size_ok = size_ratio_w < size_gate and size_ratio_h < size_gate
        iou = compute_iou(det_box, mem_box)
        dist = bbox_distance(det_box, mem_box)
        return (dist <= dist_gate or iou >= self.parameters["STABLE_MATCH_IOU_MIN"]) and size_ok


    def _coarse_match_candidate(self, mem, det, frame_id):
        """Cheap prefilter before expensive conflict/overlap checks."""
        if self._is_recent_hornet_occluded_bee(mem, frame_id):
            return True
        det_box = np.array(det["box"], dtype=float)
        mem_box = np.array(mem.get("bbox", det_box), dtype=float)
        area_ref = max(1.0, float(mem_box[2] * mem_box[3]), float(det_box[2] * det_box[3]))
        scale = float(np.sqrt(area_ref))
        frames_diff = max(1, int(frame_id - int(mem.get("last_frame", frame_id))))
        size_ratio_w = max(float(det_box[2]), float(mem_box[2])) / max(1.0, min(float(det_box[2]), float(mem_box[2])))
        size_ratio_h = max(float(det_box[3]), float(mem_box[3])) / max(1.0, min(float(det_box[3]), float(mem_box[3])))
        if size_ratio_w > 5.5 or size_ratio_h > 5.5:
            return False
        dx = abs(float(det_box[0] - mem_box[0]))
        dy = abs(float(det_box[1] - mem_box[1]))
        loose_x = max(80.0, scale * (3.0 + 0.45 * min(frames_diff, 12)))
        loose_y = max(100.0, scale * (4.2 + 0.60 * min(frames_diff, 12)))
        if dx <= loose_x and dy <= loose_y:
            return True
        return compute_iou(det_box, mem_box) >= max(0.003, float(self.parameters["STABLE_MATCH_IOU_MIN"]) * 0.15)


    def _allow_direct_track_match(self, mem, det, frame_id):
        if mem.get("state") in ("dead", "pending_lost"):
            return False
        frames_diff = int(frame_id - int(mem.get("last_frame", frame_id)))
        if frames_diff > 1 and not self.modules['gap_recovery']:
            return False
        direct_limit = int(self.max_lost_frames)
        if (
            int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) == int(self.bee_class_id)
            and self._is_recent_hornet_occluded_bee(mem, frame_id)
        ):
            direct_limit = max(direct_limit, int(self._hornet_occlusion_recovery_limit()))
        if frames_diff <= 0 or frames_diff > direct_limit:
            return False
        if self._is_edge_exit_track(mem):
            return False
        old_x, old_y, _, old_h = [float(v) for v in mem["bbox"]]
        new_x, new_y = [float(v) for v in det["box"][:2]]
        dy = float(new_y - old_y)
        dx = abs(float(new_x - old_x))
        min_dy = max(float(self.parameters["PENDING_DROP_HINT_MIN_DY_PX"]), float(self.parameters["PENDING_DROP_HINT_MIN_DY_FACTOR"]) * max(1.0, old_h))
        if (
            frames_diff >= 2
            and dy >= min_dy
            and dx <= self._drop_max_dx_px()
            and self._drop_speed_ok(old_x, old_y, new_x, new_y, frames_diff, ref_h=old_h)
        ):
            return False
        return True


    def _raw_id_claim_conflict(self, det, candidate_sid, frame_id):
        raw_id = int(det.get("raw_track_id", -1))
        if raw_id < 0:
            return False
        owner_sid = self.raw_to_stable.get(raw_id, None)
        if owner_sid is None or int(owner_sid) == int(candidate_sid):
            return False
        owner = self.track_memory.get(int(owner_sid), None)
        if owner is None or owner.get("state") == "dead":
            return False
        owner_cls = int(owner.get("dominant_cls", owner.get("cls", -1)))
        det_cls_eff = int(self._effective_det_cls(det, owner_cls))
        if (self.modules['species_rules'] and not self.modules['conservative_assignment']
                and owner_cls == int(self.bee_class_id) and det_cls_eff == int(self.bee_class_id)):
            return False
        recent_limit = max(int(self._hornet_occlusion_recovery_limit()), 2)
        owner_recent = (
            owner.get("confirmed", False)
            and (
                int(frame_id - int(owner.get("last_frame", frame_id))) <= recent_limit
                or owner.get("state") == "pending_lost"
                or int(owner.get("id_lock_until", 0)) >= int(frame_id)
            )
        )
        return bool(owner_recent)


    def _predict_track_box(self, mem, frame_id):
        history = mem.get("history", [])
        if len(history) < 2:
            return np.array(mem["bbox"], dtype=float)
        f1, b1 = history[-2]
        f2, b2 = history[-1]
        dt = max(1, f2 - f1)
        vx = (b2[0] - b1[0]) / dt
        vy = (b2[1] - b1[1]) / dt
        df = max(1, frame_id - f2)
        pred = np.array([b2[0] + vx * df, b2[1] + vy * df, b2[2], b2[3]], dtype=float)
        return pred


    def _build_match_cost(self, mem, det, frame_id):
        pred_box = self._predict_track_box(mem, frame_id)
        det_box = det["box"]
        area_ref = max(1.0, pred_box[2] * pred_box[3])
        s = np.sqrt(area_ref)
        dx = abs(det_box[0] - pred_box[0]) / max(1.0, 1.2 * s)
        dy = abs(det_box[1] - pred_box[1]) / max(1.0, 1.8 * s)
        size_cost = abs(det_box[2] - pred_box[2]) / max(1.0, pred_box[2]) + abs(det_box[3] - pred_box[3]) / max(1.0, pred_box[3])
        iou = compute_iou(det_box, pred_box)
        app_sim = self._embedding_similarity(mem.get("reid"), det.get("reid"))
        app_cost = 1.0 - max(0.0, app_sim)
        total = 0.50 * dx + 0.34 * dy + 0.08 * app_cost + 0.10 * size_cost - 0.18 * iou
        return float(total), float(app_sim)


    def _match_to_existing_tracks(self, detections, frame_id):
        self._association_detections = detections
        self._association_costs = {}
        self._association_cost_frame = frame_id
        self._association_recent = [(sid, mem) for sid, mem in self.track_memory.items()
            if mem.get('state') != 'dead' and 0 < frame_id-int(mem['last_frame']) <= self.max_lost_frames]
        assignments = {}
        used_stable = set()

        for i, det in enumerate(detections):
            raw_id = det["raw_track_id"]
            if raw_id not in self.raw_to_stable:
                continue
            stable_id = self.raw_to_stable[raw_id]
            if stable_id not in self.track_memory:
                continue
            if self.track_memory[stable_id].get("state") == "dead":
                continue
            if stable_id in used_stable:
                continue
            mem = self.track_memory[stable_id]
            if not self._association_allowed(stable_id, det, frame_id, used_stable):
                continue
            if not self._allow_direct_track_match(mem, det, frame_id):
                continue
            if self._raw_id_claim_conflict(det, stable_id, frame_id):
                continue
            mem_ref_cls = self._memory_ref_cls(mem)
            hornet_resume = self._is_recent_hornet_occluded_bee(mem, frame_id)
            if (
                int(mem_ref_cls) == int(self.bee_class_id)
                and self._overlaps_recent_locked_opposite(det, mem_ref_cls, frame_id)
                and not hornet_resume
            ):
                continue
            if int(self._effective_det_cls(det, mem_ref_cls)) != int(mem_ref_cls):
                continue
            area_ref = max(1.0, mem["bbox"][2] * mem["bbox"][3])
            lock_dist_gate = 2.2 * np.sqrt(area_ref)
            lock_iou_gate = 0.02
            is_locked = mem.get("id_lock_until", 0) >= frame_id
            if (
                (is_locked and (bbox_distance(det["box"], mem["bbox"]) <= lock_dist_gate or compute_iou(det["box"], mem["bbox"]) >= lock_iou_gate))
                or self._stable_gate(det["box"], mem, frame_id=frame_id)
                or self._hornet_occlusion_resume_gate(det["box"], mem, frame_id)
            ):
                assignments[i] = stable_id
                used_stable.add(stable_id)

        remain_det_idx = [i for i in range(len(detections)) if i not in assignments]
        remain_tracks = [
            sid for sid, mem in self.track_memory.items()
            if sid not in used_stable
            and mem.get("state") != "dead"
            and not bool(self._is_edge_exit_track(mem))
            and mem.get("state") != "pending_lost"
            and 0 < int(frame_id - int(mem.get("last_frame", frame_id))) <= (
                max(
                    int(self.max_lost_frames),
                    int(self._hornet_occlusion_recovery_limit())
                )
                if self._is_recent_hornet_occluded_bee(mem, frame_id)
                else int(self.max_lost_frames)
            )
        ]
        if remain_det_idx and remain_tracks:
            cost_mat = np.full((len(remain_tracks), len(remain_det_idx)), 1e6, dtype=np.float32)
            for r, sid in enumerate(remain_tracks):
                mem = self.track_memory[sid]
                mem_ref_cls = self._memory_ref_cls(mem)
                hornet_resume = self._is_recent_hornet_occluded_bee(mem, frame_id)
                for c, di in enumerate(remain_det_idx):
                    det = detections[di]
                    if not self._association_allowed(sid, det, frame_id, used_stable):
                        continue
                    if not self._allow_direct_track_match(mem, det, frame_id):
                        continue
                    if not self._coarse_match_candidate(mem, det, frame_id):
                        continue
                    if self._raw_id_claim_conflict(det, sid, frame_id):
                        continue
                    if (
                        int(mem_ref_cls) == int(self.bee_class_id)
                        and self._overlaps_recent_locked_opposite(det, mem_ref_cls, frame_id)
                        and not hornet_resume
                    ):
                        continue
                    if int(self._effective_det_cls(det, mem_ref_cls)) != int(mem_ref_cls):
                        continue
                    if not (
                        self._stable_gate(det["box"], mem, frame_id=frame_id)
                        or self._hornet_occlusion_resume_gate(det["box"], mem, frame_id)
                    ):
                        continue
                    cost, app_sim = self._build_match_cost(mem, det, frame_id)
                    if hornet_resume:
                        cost -= 0.28
                    cost_mat[r, c] = cost

            if linear_sum_assignment is not None:
                rows, cols = linear_sum_assignment(cost_mat)
                for r, c in zip(rows, cols):
                    if cost_mat[r, c] > self.parameters["MATCH_COST_GATE"]:
                        continue
                    sid = remain_tracks[r]
                    di = remain_det_idx[c]
                    assignments[di] = sid
                    used_stable.add(sid)
            else:
                pairs = []
                for r in range(cost_mat.shape[0]):
                    for c in range(cost_mat.shape[1]):
                        pairs.append((float(cost_mat[r, c]), r, c))
                pairs.sort(key=lambda x: x[0])
                used_r = set()
                used_c = set()
                for cost, r, c in pairs:
                    if r in used_r or c in used_c:
                        continue
                    if cost > self.parameters["MATCH_COST_GATE"]:
                        continue
                    sid = remain_tracks[r]
                    di = remain_det_idx[c]
                    assignments[di] = sid
                    used_r.add(r)
                    used_c.add(c)
                    used_stable.add(sid)

        return assignments


    def _association_allowed(self, sid, det, frame_id, used=()):
        def reject(reason):
            callback = getattr(self, '_diagnostic_callback', None)
            if callback is not None:
                callback(dict(frame=int(frame_id), track_id=int(sid), det_index=det.get('det_index', -1),
                    route='rejected_candidate', rejection_reason=reason, raw_track_id=int(det['raw_track_id'])))
            return False
        mem = self.track_memory.get(sid)
        if mem is None or sid in used or int(mem['last_frame']) >= frame_id:
            return reject('identity_already_occupied_or_unavailable')
        reserved = getattr(self, '_association_reservations', {})
        if sid in reserved and reserved[sid] is not det:
            return reject('identity_reserved_for_other_detection')
        gap = frame_id - int(mem['last_frame'])
        if gap > 1 and not self.modules['gap_recovery']:
            return reject('gap_recovery_disabled')
        risky = (gap > 1 and self.modules['guard_gap_assignment']) or (
            self.raw_to_stable.get(det['raw_track_id']) == sid and self.modules['guard_raw_continuation'])
        if not (self.modules['conservative_assignment'] or risky):
            return True
        cache = getattr(self, '_association_costs', {}) if getattr(self, '_association_cost_frame', None) == frame_id else {}
        def cost(memory, target):
            key = (id(memory), int(memory['last_frame']), tuple(float(v) for v in target['box']))
            if key in cache:
                return cache[key]
            ref = self._predict_track_box(memory, frame_id) if frame_id-int(memory['last_frame']) <= self.max_lost_frames else memory['bbox']
            size = max(1.0, float(np.sqrt(max(1.0, ref[2]*ref[3]))))
            value = float(bbox_distance(ref, target['box'])/size)
            cache[key] = value
            return value
        chosen = cost(mem, det)
        if gap <= self.max_lost_frames and chosen > float(self.parameters['ADJACENT_RESIDUAL_FACTOR']):
            return reject('prediction_residual')
        margin = float(self.parameters['ASSIGNMENT_AMBIGUITY_MARGIN'])
        recent = self._association_recent if getattr(self, '_association_cost_frame', None) == frame_id else self.track_memory.items()
        alternatives = [cost(other, det) for other_sid, other in recent
            if other_sid != sid and (self.modules['conservative_assignment'] or other_sid not in used) and other.get('state') != 'dead'
            and self._memory_ref_cls(other) == self._memory_ref_cls(mem)
            and (self.modules['gap_recovery'] or frame_id-int(other['last_frame']) == 1)
            and 0 < frame_id-int(other['last_frame']) <= self.max_lost_frames]
        alternatives.extend(cost(mem, other) for other in getattr(self, '_association_detections', [])
            if other is not det and int(other['cls']) == int(det['cls']))
        if alternatives and min(alternatives)-chosen < margin:
            return reject('ambiguous_candidates')
        return True


    def _record_association(self, sid, det, frame_id, previous, box):
        callback = getattr(self, '_diagnostic_callback', None)
        if callback is None:
            return
        observed = det.get('observed_box', det['box'])
        shifted = float(np.linalg.norm(np.asarray(box)-np.asarray(observed)))
        gap = frame_id-int(previous['last_frame']) if previous else 0
        changed = previous is None or previous.get('raw_track_id') != det.get('raw_track_id')
        if changed or gap > 1 or shifted > 1e-6 or det.get('_low_conf_support'):
            callback(dict(frame=int(frame_id), track_id=int(sid), det_index=det.get('det_index', -1),
                route=det.get('_association_route', 'new' if previous is None else 'adjacent_match'),
                raw_track_id=int(det['raw_track_id']), previous_raw_id=previous.get('raw_track_id') if previous else None,
                gap_frames=max(0, gap-1), previous_frame=previous.get('last_frame') if previous else None,
                observed_box=[float(v) for v in observed], output_box=[float(v) for v in box],
                coordinate_adjustment=shifted, rejection_reason=None))


    def _geometry_hard_invalid(self, old_box, new_box, dist_factor):
        ox, oy, ow, oh = [float(v) for v in old_box]
        nx, ny, nw, nh = [float(v) for v in new_box]
        dy = float(ny - oy)
        dist = float(np.hypot(float(nx - ox), float(ny - oy)))
        dist_gate = float(dist_factor) * np.sqrt(max(1.0, float(ow * oh)))
        if dy < -1.2 * max(oh, nh):
            return True, dist, dy, dist_gate
        if dist > dist_gate:
            return True, dist, dy, dist_gate
        return False, dist, dy, dist_gate


    def _new_track(self, det, frame, frame_id, stable_id=None, start_confirmed=False, duplicate_suspect=False):
        if stable_id is None:
            stable_id = self.next_stable_id
            self.next_stable_id += 1
        x, y, w, h = det["box"]
        roi, _ = self.extract_roi(frame, x, y, w, h)
        cls = det["cls"]
        init_hits = int(self.parameters["TENTATIVE_MIN_HITS"]) if start_confirmed else 1
        self.track_memory[stable_id] = {
            "last_main_frame": frame_id,
            "last_frame": frame_id,
            "bbox": np.array(det["box"], dtype=float),
            "cls": cls,
            "roi": roi,
            "conf": float(det["conf"]),
            "state": "active",
            "pending_since": None,
            "hits": init_hits,
            "confirmed": bool(start_confirmed),
            "dominant_cls": cls,
            "cls_votes": {cls: 1},
            "raw_track_id": det["raw_track_id"],
            "id_lock_until": frame_id + 1,
            "reid": det.get("reid"),
            "history": [(frame_id, np.array(det["box"], dtype=float))],
            "hornet_occl_start": None,
            "hornet_occl_until": -1,
            "hornet_occl_anchor_box": None,
            "hornet_occl_anchor_frame": -1,
            "hornet_streak": 1 if int(cls) == int(self.hornet_class_id) else 0,
            "bee_streak": 1 if int(cls) == int(self.bee_class_id) else 0,
            "size_relax_until": -1,
            "duplicate_suspect": bool(duplicate_suspect),
            "detected_count": 1,
            "first_frame": int(frame_id),
            "confirmed_at": int(frame_id) if start_confirmed else None,
        }
        self.track_memory[stable_id]['raw_det_index'] = det.get('det_index', -1)
        self.track_memory[stable_id]['association_route'] = 'new'
        self._record_association(stable_id, det, frame_id, None, det['box'])
        self.raw_to_stable[det["raw_track_id"]] = stable_id
        return stable_id


    def _update_track(self, stable_id, det, frame, frame_id):
        mem = self.track_memory[stable_id]
        prev_box = np.array(mem["bbox"], dtype=float)
        x, y, w, h = det["box"]
        roi, _ = self.extract_roi(frame, x, y, w, h)

        cls_raw = int(det["cls"])
        det_conf = float(det.get("conf", 0.0))
        hornet_streak = int(mem.get("hornet_streak", 0))
        bee_streak = int(mem.get("bee_streak", 0))
        if cls_raw == int(self.hornet_class_id):
            hornet_streak += 1
        else:
            hornet_streak = 0
        if cls_raw == int(self.bee_class_id):
            bee_streak += 1
        else:
            bee_streak = 0
        mem["hornet_streak"] = int(hornet_streak)
        mem["bee_streak"] = int(bee_streak)
        cls_now = int(cls_raw)
        if (
            self.modules['species_rules'] and mem.get("confirmed", False)
            and int(mem.get("dominant_cls", cls_raw)) == int(self.bee_class_id)
            and cls_raw == int(self.hornet_class_id)
            and det_conf < float(self.parameters["HORNET_CLASS_SWITCH_MIN_CONF"])
            and hornet_streak < 2
        ):
            cls_now = int(self.bee_class_id)
        if (
            self.modules['species_rules'] and mem.get("confirmed", False)
            and int(mem.get("dominant_cls", cls_raw)) == int(self.hornet_class_id)
            and cls_raw == int(self.bee_class_id)
        ):
            cls_now = int(self.hornet_class_id)

        det_box_use = np.array(det["box"], dtype=float)
        if (
            not self.modules['preserve_observed_boxes'] and not det.get('_low_conf_support')
            and
            self.modules['species_rules'] and int(mem.get("dominant_cls", cls_now)) == int(self.bee_class_id)
            and det_conf < float(self.parameters["LOW_CONF_SMOOTH_CONF"])
        ):
            shift = float(np.hypot(float(det_box_use[0] - prev_box[0]), float(det_box_use[1] - prev_box[1])))
            max_shift = float(self.parameters["LOW_CONF_SMOOTH_MAX_SHIFT_H"]) * max(1.0, float(prev_box[3]))
            if shift <= max_shift:
                alpha = max(0.10, min(0.50, float(det_conf) / max(1e-6, float(self.parameters["LOW_CONF_SMOOTH_CONF"])) * 0.50))
                det_box_use = prev_box * (1.0 - alpha) + det_box_use * alpha
                x, y, w, h = [float(v) for v in det_box_use]
                roi, _ = self.extract_roi(frame, x, y, w, h)

        if self.modules['preserve_observed_boxes'] or det.get('_low_conf_support'):
            det_box_use = np.array(det.get('observed_box', det['box']), dtype=float)
            x, y, w, h = [float(v) for v in det_box_use]
            roi, _ = self.extract_roi(frame, x, y, w, h)
        self._record_association(stable_id, det, frame_id, mem, det_box_use)
        mem['raw_det_index'] = det.get('det_index', -1)
        mem['association_route'] = det.get('_association_route', 'adjacent_match')
        mem["last_frame"] = frame_id
        if not det.get('_low_conf_support'):
            mem['last_main_frame'] = frame_id
        mem["bbox"] = np.array(det_box_use, dtype=float)
        mem["roi"] = roi
        mem["conf"] = float(det["conf"])
        mem["state"] = "active"
        mem["pending_since"] = None
        mem["hornet_occl_start"] = None
        mem["hits"] += 1
        mem["detected_count"] = int(mem.get("detected_count", 0)) + 1
        mem["raw_track_id"] = det["raw_track_id"]
        if self.modules['conservative_assignment'] or self.modules['clear_raw_aliases']:
            for raw, owner in list(self.raw_to_stable.items()):
                if owner == stable_id and raw != det['raw_track_id']:
                    del self.raw_to_stable[raw]
        self.raw_to_stable[det["raw_track_id"]] = stable_id
        mem["reid"] = det.get("reid")
        mem["cls"] = int(cls_now)
        prev_area = max(1.0, float(prev_box[2] * prev_box[3]))
        new_area = max(1.0, float(w * h))
        area_ratio = max(prev_area, new_area) / min(prev_area, new_area)
        if area_ratio >= float(self.parameters["STABLE_SIZE_RELAX_TRIGGER"]):
            mem["size_relax_until"] = max(int(mem.get("size_relax_until", -1)), int(frame_id + self.parameters["STABLE_SIZE_RELAX_FRAMES"]))
        hist = mem.setdefault("history", [])
        hist.append((frame_id, np.array(det["box"], dtype=float)))
        if len(hist) > 8:
            del hist[0]

        mem["cls_votes"][cls_now] = mem["cls_votes"].get(cls_now, 0) + 1
        if mem["cls_votes"].get(cls_now, 0) >= mem["cls_votes"].get(mem["dominant_cls"], 0):
            mem["dominant_cls"] = cls_now

        need_hits = int(self.parameters["TENTATIVE_MIN_HITS"])
        if not mem["confirmed"] and mem["hits"] >= max(1, need_hits):
            mem["confirmed"] = True
            mem["confirmed_at"] = int(frame_id)


    def _stage_association(self, ctx):
        assignments = self._match_to_existing_tracks(ctx.detections, ctx.frame_id)
        self._prune_dormant_tracks(ctx.frame_id)
        matched_indices = set(assignments.keys())
        ctx.profile_mark(f"match_done assigned={len(assignments)}", ctx.frame_id)

        for i, stable_id in assignments.items():
            det = ctx.detections[i]
            det['_association_route'] = 'raw_id' if self.raw_to_stable.get(det['raw_track_id']) == stable_id else 'short_match'
            start_frame = self.track_memory[stable_id]['last_frame']
            start_box = np.array(self.track_memory[stable_id]['bbox'], dtype=float)
            prev_cls = int(self.track_memory[stable_id].get("dominant_cls", self.track_memory[stable_id].get("cls", det["cls"])))
            cls_name = self._class_label(prev_cls)
            self._retrofit_interpolation_sequence(
                ctx.all_data, ctx.frame_details, ctx.video_name, ctx.scale, stable_id, cls_name,
                start_frame, start_box, ctx.frame_id, det["box"], "interp"
            )
            self._update_track(stable_id, det, ctx.frame, ctx.frame_id)
            self.track_memory[stable_id]["id_lock_until"] = max(
                self.track_memory[stable_id].get("id_lock_until", 0),
                ctx.frame_id + 1
            )
            ctx.active_stable_ids.add(stable_id)

        self._prime_pending_candidates(ctx.frame, ctx.frame_id, ctx.active_stable_ids, ctx.detections)
        ctx.profile_mark("prime_done", ctx.frame_id)

        unmatched_indices = [i for i in range(len(ctx.detections)) if i not in matched_indices]
        global_relink_map = self._global_pending_relink(
            ctx.frame, ctx.frame_id,
            ctx.detections,
            unmatched_indices,
            ctx.width, ctx.height, ctx.camera_shift,
            low_conf_detections=ctx.low_conf_detections, diag=ctx.relink_diag
        )
        global_relink_map = {int(di): (int(sid), str(src)) for di, (sid, src) in global_relink_map.items()}
        self._association_reservations = {sid: ctx.detections[di] for di, (sid, _) in global_relink_map.items()}
        ctx.profile_mark(f"global_relink_done n={len(global_relink_map)}", ctx.frame_id)

        for i, det in enumerate(ctx.detections):
            if i in matched_indices:
                continue
            if i in global_relink_map:
                relink_id, relink_source = global_relink_map[i]
            else:
                relink_id, relink_source = self._run_relink_routes(
                    ctx.frame, ctx.frame_id, det, ctx.active_stable_ids, ctx.detections, ctx.low_conf_detections, ctx.relink_diag)
            if i in global_relink_map and relink_id is None:
                relink_id = self._try_dormant_static_relink(ctx.frame_id, det, ctx.active_stable_ids, ctx.detections)
                if relink_id is not None:
                    relink_source = 'static_relink'
            if relink_id is not None and not self._association_allowed(relink_id, det, ctx.frame_id, ctx.active_stable_ids):
                relink_id = None
            if relink_id is not None and relink_id in self.track_memory:
                det['_association_route'] = relink_source
                slip_info = self.slip_candidates.get(relink_id, None)
                prev_cls = int(self.track_memory[relink_id].get("dominant_cls", self.track_memory[relink_id].get("cls", det["cls"])))
                cls_name = self._class_label(prev_cls)
                start_frame = self.track_memory[relink_id]['last_frame']
                start_box = np.array(self.track_memory[relink_id]['bbox'], dtype=float)
                if slip_info is not None and relink_source == "drop_relink" and not self.modules['preserve_observed_boxes']:
                    det["box"] = self._clamp_drop_bbox(slip_info['last_position'], det["box"])
                is_downward = slip_info is not None and float(det["box"][1]) >= float(slip_info['last_position'][1])
                is_bee_track = prev_cls == self.bee_class_id
                interp_source = "drop_interp" if (is_bee_track and relink_source in ("drop_relink", "relaxed_relink") and is_downward) else "interp"
                self._retrofit_interpolation_sequence(
                    ctx.all_data, ctx.frame_details, ctx.video_name, ctx.scale, relink_id, cls_name,
                    start_frame, start_box, ctx.frame_id, det["box"], interp_source
                )

                self._update_track(relink_id, det, ctx.frame, ctx.frame_id)
                self.track_memory[relink_id]["id_lock_until"] = ctx.frame_id + int(self.parameters["DROP_RELINK_ID_LOCK_FRAMES"])
                ctx.active_stable_ids.add(relink_id)
                if relink_id in self.slip_candidates:
                    del self.slip_candidates[relink_id]
                continue

            overlap_reuse_id = self._try_overlap_first_reuse(ctx.frame_id, det, ctx.active_stable_ids)
            if overlap_reuse_id is not None and not self._association_allowed(overlap_reuse_id, det, ctx.frame_id, ctx.active_stable_ids):
                overlap_reuse_id = None
            if overlap_reuse_id is not None and overlap_reuse_id in self.track_memory:
                det['_association_route'] = 'overlap_reuse'
                prev_cls = int(self.track_memory[overlap_reuse_id].get("dominant_cls", self.track_memory[overlap_reuse_id].get("cls", det["cls"])))
                cls_name = self._class_label(prev_cls)
                start_frame = self.track_memory[overlap_reuse_id]['last_frame']
                start_box = np.array(self.track_memory[overlap_reuse_id]['bbox'], dtype=float)
                is_downward = float(det["box"][1]) >= float(start_box[1])
                interp_source = "drop_interp" if (self.modules['species_rules'] and self.modules['drop_relink'] and prev_cls == self.bee_class_id and is_downward) else "interp"
                self._retrofit_interpolation_sequence(
                    ctx.all_data, ctx.frame_details, ctx.video_name, ctx.scale, overlap_reuse_id, cls_name,
                    start_frame, start_box, ctx.frame_id, det["box"], interp_source
                )
                self._update_track(overlap_reuse_id, det, ctx.frame, ctx.frame_id)
                self.track_memory[overlap_reuse_id]["id_lock_until"] = max(
                    int(self.track_memory[overlap_reuse_id].get("id_lock_until", 0)),
                    int(ctx.frame_id + self.parameters["DROP_RELINK_ID_LOCK_FRAMES"])
                )
                ctx.active_stable_ids.add(overlap_reuse_id)
                if overlap_reuse_id in self.slip_candidates:
                    del self.slip_candidates[overlap_reuse_id]
                continue

            suppress_duplicate = self._is_likely_duplicate_new_detection(det, ctx.active_stable_ids, ctx.frame_id)
            suppress_cross_class = self._is_cross_class_conflict_new_detection(det, ctx.active_stable_ids, ctx.frame_id)
            suppress_raw_owner = self.modules['duplicate_suppression'] and self._raw_id_claim_conflict(det, -1, ctx.frame_id)
            if self.modules['conservative_assignment'] or self.modules['guard_missing_owners']:
                owner = self.track_memory.get(self.raw_to_stable.get(det['raw_track_id']), {})
                suppress_raw_owner = suppress_raw_owner and owner.get('last_frame') == ctx.frame_id
            if suppress_duplicate or suppress_cross_class or suppress_raw_owner:
                if ctx.diagnostic_callback is not None:
                    reasons = [name for name, enabled in (
                        ('duplicate_overlap', suppress_duplicate),
                        ('cross_class_conflict', suppress_cross_class),
                        ('raw_owner_conflict', suppress_raw_owner)) if enabled]
                    ctx.diagnostic_callback(dict(frame=int(ctx.frame_id), track_id=-1,
                        det_index=det.get('det_index', -1), route='suppressed_observation',
                        raw_track_id=int(det['raw_track_id']), rejection_reason=','.join(reasons)))
                det["review_duplicate_conflict"] = 1
                if suppress_cross_class:
                    det["review_class_conflict"] = 1
                if bool(self.modules["post_ignore"]):
                    ctx.ignored_frame_data.append({
                        "x": int(round(float(det["box"][0]))),
                        "y": int(round(float(det["box"][1]))),
                        "w": int(round(float(det["box"][2]))),
                        "h": int(round(float(det["box"][3]))),
                        "confidence": float(det.get("conf", np.nan)) * 100.0,
                        "class": self._class_label(det.get("cls", -1)),
                    })
                continue

            stable_id = self._new_track(
                det, ctx.frame, ctx.frame_id,
                start_confirmed=False,
                duplicate_suspect=False
            )
            ctx.active_stable_ids.add(stable_id)
        ctx.profile_mark(f"detection_assignment_done active={len(ctx.active_stable_ids)}", ctx.frame_id)


    def _stage_observed_rows(self, ctx):
        for stable_id in ctx.active_stable_ids:
            mem = self.track_memory[stable_id]
            is_confirmed = bool(mem.get("confirmed", False))
            x, y, w, h = mem['bbox']
            cls_num = int(mem.get("dominant_cls", mem['cls']))
            cls_name = self._class_label(cls_num)
            if cls_name == 'bee' and is_confirmed:
                self._mark_hornet_occlusion_contact(mem, ctx.frame_id, ctx.detections)
            area = w * h
            if cls_name == 'bee':
                ctx.bee_areas.append(area)

            review_class_conflict = 1 if cls_num != mem.get("dominant_cls", cls_num) else 0
            review_duplicate_conflict = 0
            for det in ctx.detections:
                sid = self.raw_to_stable.get(det["raw_track_id"], None)
                if sid == stable_id:
                    review_duplicate_conflict = int(det.get("review_duplicate_conflict", 0))
                    break

            item = self._build_track_item(
                ctx.video_name, ctx.scale, ctx.frame_id, stable_id, mem.get("raw_track_id", -1), 1,
                float(mem['conf']) * 100.0, area, cls_name, 'detect',
                (mem["state"] if is_confirmed else "tentative"), x, y, w, h
            )
            item['review_class_conflict'] = review_class_conflict
            item['review_duplicate_conflict'] = review_duplicate_conflict
            pose = ctx.pose_by_index.get(mem.get('raw_det_index'))
            if pose:
                item['pose_json'] = pose
            if ctx.diagnostic_callback is not None or pose:
                item['raw_det_index'] = mem.get('raw_det_index', -1)
                item['association_route'] = mem.get('association_route', 'unknown')
            ctx.current_frame_data.append(item)
        ctx.profile_mark(f"active_rows_done rows={len(ctx.current_frame_data)}", ctx.frame_id)


