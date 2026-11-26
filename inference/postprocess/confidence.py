"""Detection postprocessing: confidence; uses the analyzer's shared per-video state."""
import numpy as np
from .geometry import bbox_distance


class ConfidenceMixin:
    def _low_conf_candidates(self, low):
        # ByteTrack-style second association: raw IDs are hints, not identities.
        # Only established tracks are eligible; gates and two-sided competition
        # below must still pass before a weak observation can continue one.
        for det in low:
            if self.modules['low_conf_geometry_fallback']:
                for sid, mem in self.track_memory.items():
                    if mem.get('confirmed') and mem.get('state') != 'dead':
                        yield sid, det
            else:
                yield self.raw_to_stable.get(det['raw_track_id']), det

    def _continue_low_confidence(self, low, main, frame, frame_id, active, all_data, frame_details, video_name, scale):
        """Second pass: weak observations may support, but never create, identities."""
        if not self.modules['dual_confidence']:
            return
        margin = float(self.parameters['ASSIGNMENT_AMBIGUITY_MARGIN'])
        limit = float(self.parameters['LOW_CONF_MAX_SECONDS']) * self.current_fps
        proposals = []
        for sid, det in self._low_conf_candidates(low):
            mem = self.track_memory.get(sid)
            if not mem or not mem.get('confirmed') or mem.get('state') == 'dead' or sid in active:
                continue
            if not self.modules['low_conf_geometry_fallback'] and mem.get('raw_track_id') != det['raw_track_id']:
                continue
            gap = frame_id - int(mem['last_frame'])
            if gap < 1 or gap > self.max_lost_frames or (gap > 1 and not self.modules['gap_recovery']):
                continue
            if frame_id - mem.get('last_main_frame', mem['last_frame']) > limit:
                continue
            if int(det['cls']) != int(self._memory_ref_cls(mem)):
                continue
            ref = self._predict_track_box(mem, frame_id)
            size = max(1., float(np.sqrt(max(1., ref[2]*ref[3]))))
            cost = float(bbox_distance(ref, det['box'])) / size
            area = max(1., float(det['box'][2]*det['box'][3]))
            ratio = max(area, size*size) / min(area, size*size)
            if cost > self.parameters['ADJACENT_RESIDUAL_FACTOR'] or ratio > self.parameters['STABLE_SIZE_RATIO_BASE']:
                continue
            rivals = [float(bbox_distance(ref, other['box'])) / size for other in main + low
                      if other is not det and int(other['cls']) == int(det['cls'])]
            for other_sid, other in self.track_memory.items():
                if other_sid == sid or other.get('state') == 'dead' or self._memory_ref_cls(other) != int(det['cls']):
                    continue
                if 0 <= frame_id-int(other['last_frame']) <= self.max_lost_frames:
                    other_ref = self._predict_track_box(other, frame_id)
                    rivals.append(float(bbox_distance(other_ref, det['box'])) /
                                  max(1., float(np.sqrt(max(1., other_ref[2]*other_ref[3])))))
            if rivals and min(rivals) - cost < margin:
                callback = getattr(self, '_diagnostic_callback', None)
                if callback:
                    callback(dict(frame=frame_id, track_id=sid, det_index=det.get('det_index', -1),
                                  raw_track_id=int(det['raw_track_id']), route='rejected_candidate',
                                  rejection_reason='ambiguous_low_confidence'))
                continue
            proposals.append((sid, det))
        # Reject duplicate ownership rather than choosing whichever detection came first.
        for sid, det in proposals:
            if sum(owner == sid for owner, _ in proposals) != 1:
                continue
            if sum(candidate is det for _, candidate in proposals) != 1:
                continue
            if not self._association_allowed(sid, det, frame_id, active):
                continue
            mem = self.track_memory[sid]
            det['_association_route'] = 'low_conf_support'
            det['_low_conf_support'] = True
            self._retrofit_interpolation_sequence(all_data, frame_details, video_name, scale, sid,
                self._class_label(self._memory_ref_cls(mem)), mem['last_frame'], mem['bbox'],
                frame_id, det['box'], 'interp')
            self._update_track(sid, det, frame, frame_id)
            active.add(sid)
            self.slip_candidates.pop(sid, None)


    def _low_conf_hint_score(self, slip_info, low_conf_detections):
        if not bool(self.modules["low_conf_hints"]) or not low_conf_detections:
            return 0.0
        cls_id = int(slip_info.get("cls", self.bee_class_id))
        ref_raw_id = int(slip_info.get("raw_track_id", -1))
        old_box = np.array(slip_info.get("last_position", [0.0, 0.0, 1.0, 1.0]), dtype=float)
        old_x, old_y = float(old_box[0]), float(old_box[1])
        max_dist = max(8.0, float(self.parameters["LOW_CONF_HINT_MAX_DIST"]) * max(1.0, float(self.current_median_bee_w)))
        best = 0.0
        for det in low_conf_detections:
            if int(self._effective_det_cls(det, cls_id)) != cls_id:
                continue
            dbox = np.array(det["box"], dtype=float)
            dist = float(bbox_distance(old_box, dbox))
            if dist > max_dist:
                continue
            conf = float(det.get("conf", 0.0))
            conf_norm = max(0.0, min(1.0, conf / max(1e-6, float(self.parameters["MAIN_DET_CONF_THRESHOLD"]))))
            dist_norm = 1.0 - (dist / max(1e-6, max_dist))
            dy = float(dbox[1] - old_y)
            dy_bonus = 0.10 if dy > 0.0 else -0.05
            det_raw_id = int(det.get("raw_track_id", -999999))
            same_raw = (ref_raw_id >= 0) and (det_raw_id == ref_raw_id)
            raw_bonus = 0.30 if same_raw else 0.0
            raw_penalty = 0.18 if (ref_raw_id >= 0 and not same_raw) else 0.0
            score = conf_norm * dist_norm + dy_bonus + raw_bonus - raw_penalty
            if score > best:
                best = score
        return max(0.0, min(1.0, best))


    def _stage_low_confidence(self, ctx):
        self._continue_low_confidence(ctx.low_conf_detections, ctx.detections, ctx.frame, ctx.frame_id,
            ctx.active_stable_ids, ctx.all_data, ctx.frame_details, ctx.video_name, ctx.scale)


