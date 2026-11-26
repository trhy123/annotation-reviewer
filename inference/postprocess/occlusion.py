"""Detection postprocessing: occlusion; uses the analyzer's shared per-video state."""
import numpy as np
from .geometry import compute_iou
from .geometry import bbox_distance


class OcclusionMixin:
    def _is_hornet_occluding(self, box, detections, iou_thresh=0.15):
        if not self.modules['species_rules']:
            return False
        bx, by, bw, bh = box
        diag_ref = max(1.0, float(np.hypot(bw, bh)))
        for det in detections:
            if det.get("cls") != self.hornet_class_id:
                continue
            hbox = det["box"]
            if compute_iou(box, hbox) >= iou_thresh:
                return True
            dx = float(hbox[0] - bx)
            dy = float(hbox[1] - by)
            if np.hypot(dx, dy) <= 0.9 * diag_ref:
                return True
        return False


    def _best_hornet_occlusion_anchor(self, box, detections, frame_id):
        if not self.modules['species_rules']:
            return None
        bx, by, bw, bh = [float(v) for v in box]
        diag_ref = max(1.0, float(np.hypot(bw, bh)))
        best_rank = None
        best_box = None

        for det in detections:
            if int(det.get("cls", -1)) != int(self.hornet_class_id):
                continue
            hbox = np.array(det["box"], dtype=float)
            iou = float(compute_iou(box, hbox))
            dist = float(bbox_distance(box, hbox))
            if iou < 0.15 and dist > 0.9 * diag_ref:
                continue
            rank = (-iou, dist)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_box = hbox

        target_cls_i = int(self.bee_class_id)
        for sid, mem in self.track_memory.items():
            if not mem.get("confirmed", False):
                continue
            if mem.get("state") == "dead":
                continue
            mem_cls = int(mem.get("dominant_cls", mem.get("cls", -1)))
            if mem_cls == target_cls_i:
                continue
            recent = (
                int(frame_id - int(mem.get("last_frame", frame_id))) <= max(1, int(self.max_lost_frames) + 1)
                or int(mem.get("id_lock_until", 0)) >= int(frame_id)
            )
            if not recent:
                continue
            mbox = np.array(mem.get("bbox", box), dtype=float)
            iou = float(compute_iou(box, mbox))
            dist = float(bbox_distance(box, mbox))
            if iou < 0.15 and dist > 0.9 * diag_ref:
                continue
            rank = (-iou, dist)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_box = mbox
        return best_box


    def _overlaps_recent_locked_opposite(self, det, target_cls, frame_id):
        if not self.modules['species_rules']:
            return False
        dbox = det["box"]
        target_cls_i = int(target_cls)
        for sid, mem in self.track_memory.items():
            if not mem.get("confirmed", False):
                continue
            if mem.get("state") == "dead":
                continue
            mem_cls = int(mem.get("dominant_cls", mem.get("cls", -1)))
            if mem_cls == target_cls_i:
                continue
            recent = (
                int(frame_id - int(mem.get("last_frame", frame_id))) <= max(1, int(self.max_lost_frames) + 1)
                or int(mem.get("id_lock_until", 0)) >= int(frame_id)
            )
            if not recent:
                continue
            mbox = np.array(mem.get("bbox", dbox), dtype=float)
            if self._is_duplicate_overlap(mbox, dbox):
                return True
            if mem_cls == int(self.hornet_class_id) and target_cls_i == int(self.bee_class_id):
                dist = float(bbox_distance(mbox, dbox))
                area_ref = max(1.0, float(mbox[2] * mbox[3]))
                if dist <= 0.85 * np.sqrt(area_ref):
                    return True
        return False


    def _is_recent_hornet_occluded_bee(self, mem, frame_id):
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return False
        if int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) != int(self.bee_class_id):
            return False
        if not mem.get("confirmed", False):
            return False
        recover_until = int(mem.get("hornet_occl_until", -1))
        occl_start = mem.get("hornet_occl_start")
        if occl_start is None and recover_until < int(frame_id):
            return False
        frames_gap = int(frame_id - int(mem.get("last_frame", frame_id)))
        return 0 < frames_gap <= int(self._hornet_occlusion_recovery_limit())


    def _hornet_occlusion_recovery_limit(self):
        return max(1, int(self.max_lost_frames), min(int(self.hornet_occlusion_hold_frames), int(self.retrieval_window)))


    def _mark_hornet_occlusion_contact(self, mem, frame_id, detections):
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return False
        if int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) != int(self.bee_class_id):
            return False
        anchor_box = self._best_hornet_occlusion_anchor(mem.get("bbox", [0.0, 0.0, 1.0, 1.0]), detections, frame_id)
        if anchor_box is None:
            return False
        limit = int(self._hornet_occlusion_recovery_limit())
        mem["hornet_occl_until"] = max(int(mem.get("hornet_occl_until", -1)), int(frame_id + limit))
        mem["hornet_occl_anchor_box"] = np.array(anchor_box, dtype=float)
        mem["hornet_occl_anchor_frame"] = int(frame_id)
        return True


    def _hornet_occlusion_reference_boxes(self, mem, frame_id, det_box):
        refs = [("bbox", np.array(mem.get("bbox", det_box), dtype=float))]
        anchor_box = mem.get("hornet_occl_anchor_box", None)
        anchor_frame = int(mem.get("hornet_occl_anchor_frame", -1))
        if anchor_box is not None and 0 <= anchor_frame and int(frame_id - anchor_frame) <= int(self._hornet_occlusion_recovery_limit()):
            refs.append(("anchor", np.array(anchor_box, dtype=float)))
        return refs


    def _should_hold_bee_occlusion(self, mem, frame_id, detections):
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return False
        if (self.modules['separate_identity_memory']
                and frame_id - mem.get('last_frame', frame_id) >
                float(self.parameters['HORNET_IDENTITY_MEMORY_SECONDS']) * self.current_fps):
            return False
        if int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id))) != int(self.bee_class_id):
            return False
        box = np.array(mem.get("bbox", [0.0, 0.0, 1.0, 1.0]), dtype=float)
        if self._is_hornet_occluding(box, detections):
            return True
        pseudo_det = {"box": box}
        if self._overlaps_recent_locked_opposite(pseudo_det, self.bee_class_id, frame_id):
            return True
        occl_start = mem.get("hornet_occl_start")
        if occl_start is None:
            return False
        occl_age = int(frame_id - int(occl_start))
        return 0 <= occl_age <= int(self._hornet_occlusion_recovery_limit())


    def _hornet_occlusion_resume_gate(self, det_box, mem, frame_id):
        if not self._is_recent_hornet_occluded_bee(mem, frame_id):
            return False
        det_box = np.array(det_box, dtype=float)
        base_box = np.array(mem.get("bbox", det_box), dtype=float)
        area_ref = max(1.0, float(base_box[2] * base_box[3]))
        dist_gate = 3.2 * np.sqrt(area_ref)
        for _, ref_box in self._hornet_occlusion_reference_boxes(mem, frame_id, det_box):
            dist = float(bbox_distance(ref_box, det_box))
            iou = float(compute_iou(ref_box, det_box))
            size_ratio_w = max(float(det_box[2]), float(base_box[2])) / max(1.0, min(float(det_box[2]), float(base_box[2])))
            size_ratio_h = max(float(det_box[3]), float(base_box[3])) / max(1.0, min(float(det_box[3]), float(base_box[3])))
            size_ok = size_ratio_w < max(float(self.parameters["STABLE_SIZE_RATIO_RELAXED"]), 4.2) and size_ratio_h < max(float(self.parameters["STABLE_SIZE_RATIO_RELAXED"]), 4.2)
            if size_ok and (dist <= dist_gate or iou >= 0.01):
                return True
        return False


    def _matches_recent_hornet_occluded_bee(self, det, frame_id, active_stable_ids=None):
        det_cls = int(det.get("cls", -1))
        if det_cls != int(self.bee_class_id):
            return False
        active_stable_ids = set(active_stable_ids or [])
        for sid, mem in self.track_memory.items():
            if sid in active_stable_ids:
                continue
            if mem.get("state") == "dead":
                continue
            if not self._is_recent_hornet_occluded_bee(mem, frame_id):
                continue
            if int(self._effective_det_cls(det, self._memory_ref_cls(mem))) != int(self.bee_class_id):
                continue
            if self._hornet_occlusion_resume_gate(det["box"], mem, frame_id):
                return True
        return False


    def _try_hornet_occlusion_resume(self, frame_id, det, active_stable_ids):
        if not self.modules['gap_recovery']:
            return None
        if not self.modules['hornet_occlusion'] or not self.modules['species_rules']:
            return None
        if int(det.get("cls", -1)) != int(self.bee_class_id):
            return None
        best_sid = None
        best_rank = None
        for sid, mem in self.track_memory.items():
            if sid in active_stable_ids:
                continue
            if mem.get("state") == "dead":
                continue
            if not self._is_recent_hornet_occluded_bee(mem, frame_id):
                continue
            if int(self._effective_det_cls(det, self._memory_ref_cls(mem))) != int(self.bee_class_id):
                continue
            if self._raw_id_claim_conflict(det, sid, frame_id):
                continue
            if not self._hornet_occlusion_resume_gate(det["box"], mem, frame_id):
                continue
            det_box = np.array(det["box"], dtype=float)
            best_geom = None
            for ref_tag, ref_box in self._hornet_occlusion_reference_boxes(mem, frame_id, det_box):
                dist = float(bbox_distance(ref_box, det_box))
                iou = float(compute_iou(ref_box, det_box))
                geom_rank = (0 if ref_tag == "anchor" else 1, dist, -iou)
                if best_geom is None or geom_rank < best_geom:
                    best_geom = geom_rank
            app_sim = float(self._embedding_similarity(mem.get("reid"), det.get("reid")))
            same_raw = int(det.get("raw_track_id", -999999)) == int(mem.get("raw_track_id", -1))
            rank = (
                0 if same_raw else 1,
                best_geom[0] if best_geom is not None else 1,
                best_geom[1] if best_geom is not None else 1e9,
                -app_sim,
                best_geom[2] if best_geom is not None else 0.0,
                int(sid)
            )
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_sid = int(sid)
        return best_sid


    def _stage_lost_tracks(self, ctx):
        med_bee_area = np.median(ctx.bee_areas) if ctx.bee_areas else 0
        area_threshold = med_bee_area * self.parameters["SIZE_RELAX_AREA_MULT"] if med_bee_area > 0 else 0
        for item in ctx.current_frame_data:
            if self.modules['species_rules'] and item['class'] == 'bee' and item['detected'] == 1 and area_threshold > 0 and item['area'] > area_threshold:
                item['review_large_area'] = 1
                sid = int(item['track_id'])
                if sid in self.track_memory:
                    self.track_memory[sid]["size_relax_until"] = max(
                        int(self.track_memory[sid].get("size_relax_until", -1)),
                        int(ctx.frame_id + self.parameters["STABLE_SIZE_RELAX_FRAMES"])
                    )

        for stable_id, mem in list(self.track_memory.items()):
            if stable_id in ctx.active_stable_ids:
                continue
            if mem["state"] == "dead":
                continue
            if not mem.get("confirmed", False):
                frames_lost_tmp = ctx.frame_id - int(mem.get("last_frame", ctx.frame_id))
                if frames_lost_tmp >= int(self.parameters["TENTATIVE_MAX_MISS_FRAMES"]):
                    first_frame_tmp = int(mem.get("first_frame", mem.get("last_frame", ctx.frame_id)))
                    last_frame_tmp = int(mem.get("last_frame", ctx.frame_id))
                    self._rollback_unconfirmed_track(
                        ctx.all_data, ctx.frame_details, stable_id, first_frame_tmp, max(first_frame_tmp, last_frame_tmp)
                    )
                    raw_id_tmp = mem.get("raw_track_id", None)
                    if raw_id_tmp in self.raw_to_stable and self.raw_to_stable[raw_id_tmp] == stable_id:
                        del self.raw_to_stable[raw_id_tmp]
                    if stable_id in self.slip_candidates:
                        del self.slip_candidates[stable_id]
                    del self.track_memory[stable_id]
                continue

            frames_lost = ctx.frame_id - mem['last_frame']
            x, y, w, h = mem['bbox']
            cls_name = self._class_label(mem.get("dominant_cls", mem['cls']))
            hornet_cover_hold = self._should_hold_bee_occlusion(mem, ctx.frame_id, ctx.detections)
            if hornet_cover_hold:
                self._mark_hornet_occlusion_contact(mem, ctx.frame_id, ctx.detections)
                if mem.get("hornet_occl_start") is None:
                    mem["hornet_occl_start"] = ctx.frame_id
            else:
                mem["hornet_occl_start"] = None
            occl_start = mem.get("hornet_occl_start")
            occl_age = (ctx.frame_id - occl_start) if occl_start is not None else 0
            mem_cls_id = int(mem.get("dominant_cls", mem.get("cls", self.bee_class_id)))
            long_hornet_occlusion = (
                mem_cls_id == int(self.bee_class_id)
                and hornet_cover_hold
                and occl_age <= self._hornet_occlusion_recovery_limit()
            )

            if mem["state"] == "pending_lost":
                if long_hornet_occlusion:
                    mem["state"] = "active"
                    if stable_id in self.slip_candidates:
                        del self.slip_candidates[stable_id]
                    ctx.current_frame_data.append(
                        self._build_track_item(
                            ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                            cls_name, 'interp', 'occluded', x, y, w, h
                        )
                    )
                    continue
                if stable_id in self.slip_candidates:
                    frames_pending = ctx.frame_id - self.slip_candidates[stable_id]['disappeared_at']
                    if frames_pending <= self.max_lost_frames:
                        ctx.current_frame_data.append(
                            self._build_track_item(
                                ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                                cls_name, 'interp', 'occluded', x, y, w, h
                            )
                        )
                        continue
                    if frames_pending <= self.retrieval_window:
                        continue
                self._remove_post_disappear_interp(ctx.all_data, ctx.frame_details, stable_id, mem['last_frame'], ctx.frame_id - 1)
                self._mark_last_detected_frame_as_last(ctx.frame_details, stable_id, mem['last_frame'])
                self._remember_dormant_track(stable_id, mem, ctx.frame_id)
                mem["state"] = "dead"
                if stable_id in self.slip_candidates:
                    del self.slip_candidates[stable_id]
                raw_id = mem.get("raw_track_id", None)
                if raw_id in self.raw_to_stable and self.raw_to_stable[raw_id] == stable_id:
                    del self.raw_to_stable[raw_id]
                del self.track_memory[stable_id]
                continue

            if long_hornet_occlusion:
                ctx.current_frame_data.append(
                    self._build_track_item(
                        ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                        cls_name, 'interp', 'occluded', x, y, w, h
                    )
                )
                continue

            if frames_lost <= self.max_lost_frames:
                if not self.modules['species_rules'] or int(mem.get("dominant_cls", mem['cls'])) != int(self.bee_class_id):
                    ctx.current_frame_data.append(
                        self._build_track_item(
                            ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                            cls_name, 'interp', 'occluded', x, y, w, h
                        )
                    )
                    continue
                roi_now, _ = self.extract_roi(ctx.frame, x, y, w, h)
                is_empty = self.roi_is_empty(mem['roi'], roi_now) if mem.get('roi') is not None else False
                has_drop_hint = self._has_downward_reappear_hint(mem, ctx.detections)
                edge_exit = self._is_edge_exit_track(mem)
                if is_empty and hornet_cover_hold and not has_drop_hint:
                    is_empty = False
                empty_confirmed = bool(is_empty) and int(frames_lost) >= int(self.pending_empty_confirm_frames)

                if edge_exit or (not has_drop_hint and not empty_confirmed):
                    ctx.current_frame_data.append(
                        self._build_track_item(
                            ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                            cls_name, 'interp', 'occluded', x, y, w, h
                        )
                    )
                else:
                    mem["state"] = "pending_lost"
                    if stable_id not in self.slip_candidates:
                        slip = self._make_slip_candidate(mem, ctx.frame_id)
                        self.slip_candidates[stable_id] = slip
                    ctx.current_frame_data.append(
                        self._build_track_item(
                            ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                            cls_name, 'interp', 'occluded', x, y, w, h
                        )
                    )
            else:
                if stable_id in self.slip_candidates:
                    frames_pending = ctx.frame_id - self.slip_candidates[stable_id]['disappeared_at']
                    if frames_pending <= self.max_lost_frames:
                        ctx.current_frame_data.append(
                            self._build_track_item(
                                ctx.video_name, ctx.scale, ctx.frame_id, stable_id, -1, 0, np.nan, w * h,
                                cls_name, 'interp', 'occluded', x, y, w, h
                            )
                        )
                        continue
                    if frames_pending <= self.retrieval_window:
                        continue
                self._remove_post_disappear_interp(ctx.all_data, ctx.frame_details, stable_id, mem['last_frame'], ctx.frame_id - 1)
                self._mark_last_detected_frame_as_last(ctx.frame_details, stable_id, mem['last_frame'])
                self._remember_dormant_track(stable_id, mem, ctx.frame_id)
                mem["state"] = "dead"
                if stable_id in self.slip_candidates:
                    del self.slip_candidates[stable_id]
                raw_id = mem.get("raw_track_id", None)
                if raw_id in self.raw_to_stable and self.raw_to_stable[raw_id] == stable_id:
                    del self.raw_to_stable[raw_id]
                del self.track_memory[stable_id]

        self._cap_missing_interpolation(ctx.all_data, ctx.frame_details, ctx.current_frame_data, ctx.frame_id)
        if not self.modules['position_hold']:
            ctx.current_frame_data[:] = [row for row in ctx.current_frame_data if row.get('detected')]
        ctx.profile_mark(f"lost_tracks_done rows={len(ctx.current_frame_data)}", ctx.frame_id)


