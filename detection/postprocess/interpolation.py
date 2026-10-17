"""Detection postprocessing: interpolation; uses the analyzer's shared per-video state."""
import numpy as np


class InterpolationMixin:
    def _cap_missing_interpolation(self, all_data, frame_details, current_rows, frame_id):
        if not self.modules["separate_identity_memory"]:
            return
        remove_ids = {
            sid for sid, mem in self.track_memory.items()
            if frame_id - mem["last_frame"] > (
                float(self.parameters['HORNET_POSITION_HOLD_SECONDS']) * self.current_fps
                if self._has_hornet_identity_memory(mem) else self.max_lost_frames)
        }
        current_rows[:] = [
            row for row in current_rows
            if row.get("detected", 0) or row["track_id"] not in remove_ids
        ]
        for sid in remove_ids:
            mem = self.track_memory[sid]
            last = int(mem['last_frame'])
            cleared_last, cleared_until = mem.get('_cleared_missing', (-1, -1))
            start = max(last + 1, cleared_until + 1) if cleared_last == last else last + 1
            self._remove_track_interp_in_range(
                all_data, frame_details, sid, start, frame_id - 1
            )
            mem['_cleared_missing'] = (last, frame_id - 1)


    def _build_track_item(self, video_name, scale, frame_id, track_id, raw_track_id, detected, confidence,
                          area, cls_name, source, state, x, y, w, h):
        return {
            'video': video_name, 'frame': frame_id, 'scale': scale,
            'track_id': track_id, 'raw_track_id': raw_track_id,
            'detected': detected, 'source': source, 'state': state, 'confidence': confidence, 'area': area,
            'class': cls_name,
            'review_large_area': 0, 'review_class_conflict': 0, 'review_duplicate_conflict': 0,
            'is_first_frame': False,
            'x': x, 'y': y, 'w': w, 'h': h,
            'x1': x - w / 2, 'y1': y - h / 2, 'x2': x + w / 2, 'y2': y + h / 2,
            'is_last_frame': False
        }


    def _remove_track_interp_in_range(self, all_data, frame_details, stable_id, start_f, end_f):
        if end_f < start_f:
            return
        for f in range(start_f, end_f + 1):
            if f in frame_details:
                frame_details[f]['data'] = [
                    d for d in frame_details[f]['data']
                    if not (d.get('track_id') == stable_id and d.get('detected') == 0)
                ]
        if all_data is not None:
            all_data[:] = [
                d for d in all_data
                if not (d.get('track_id') == stable_id and d.get('detected') == 0 and start_f <= int(d.get('frame', 0)) <= end_f)
            ]


    def _retrofit_interpolation_sequence(self, all_data, frame_details, video_name, scale, stable_id,
                                         cls_name, start_frame, start_box, end_frame, end_box, source):
        if not self.modules['gap_interpolation']:
            return
        if end_frame <= start_frame + 1:
            return

        gap_len = end_frame - start_frame - 1
        if self.modules['capped_interpolation']:
            cap_seconds = self.parameters['MAX_DROP_INTERP_SECONDS'] if source == 'drop_interp' else self.parameters['MAX_INTERP_SECONDS']
            max_gap = max(0, int(np.floor(float(cap_seconds) * self.current_fps)))
            if gap_len > max_gap:
                self._remove_track_interp_in_range(all_data, frame_details, stable_id, start_frame + 1, end_frame - 1)
                return
        if source == "drop_interp" and gap_len > self.max_drop_interp_frames:
            source = "interp"

        start_f = start_frame + 1
        end_f = end_frame - 1
        self._remove_track_interp_in_range(all_data, frame_details, stable_id, start_f, end_f)

        arrow_thickness = 2 if source == "drop_interp" else 1
        interp_state = "pending_lost" if source == "drop_interp" else "occluded"
        for f in range(start_f, end_f + 1):
            ratio = (f - start_frame) / max(1.0, (end_frame - start_frame))
            x_interp = start_box[0] + (end_box[0] - start_box[0]) * ratio
            y_interp = start_box[1] + (end_box[1] - start_box[1]) * ratio
            w_interp = start_box[2] + (end_box[2] - start_box[2]) * ratio
            h_interp = start_box[3] + (end_box[3] - start_box[3]) * ratio
            interp_item = self._build_track_item(
                video_name, scale, f, stable_id, -1, 0, np.nan, w_interp * h_interp, cls_name,
                source, interp_state, x_interp, y_interp, w_interp, h_interp
            )
            if all_data is not None:
                all_data.append(interp_item)
            if f in frame_details:
                frame_details[f]['data'].append(interp_item)
                frame_details[f]['motion_arrows'].append({
                    "track_id": stable_id,
                    "start": (float(start_box[0]), float(start_box[1])),
                    "end": (float(end_box[0]), float(end_box[1])),
                    "thickness": arrow_thickness
                })


    def _mark_last_detected_frame_as_last(self, frame_details, stable_id, fallback_frame):
        target_frame = int(max(1, fallback_frame))
        if target_frame in frame_details:
            for item in reversed(frame_details[target_frame]['data']):
                if item['track_id'] == stable_id and item.get('detected', 0) == 1:
                    item['is_last_frame'] = True
                    return
            for item in reversed(frame_details[target_frame]['data']):
                if item['track_id'] == stable_id:
                    item['is_last_frame'] = True
                    return


    def _remove_post_disappear_interp(self, all_data, frame_details, stable_id, last_detected_frame, until_frame):
        self._remove_track_interp_in_range(
            all_data, frame_details, stable_id, int(last_detected_frame) + 1, int(until_frame)
        )


    def _trim_terminal_interp_tails(self, all_data, frame_details):
        last_detected = {}
        last_any = {}
        tail_only_after_detect = {}
        for frame_id, details in frame_details.items():
            for row in details.get("data", []):
                sid = int(row.get("track_id", -1))
                if sid < 0:
                    continue
                f = int(frame_id)
                last_any[sid] = max(last_any.get(sid, -1), f)
                if int(row.get("detected", 0)) == 1:
                    last_detected[sid] = max(last_detected.get(sid, -1), f)
        for sid, last_det in last_detected.items():
            last_frame = last_any.get(sid, -1)
            if last_frame <= last_det:
                continue
            ok = True
            for f in range(int(last_det) + 1, int(last_frame) + 1):
                details = frame_details.get(f, {})
                rows = [row for row in details.get("data", []) if int(row.get("track_id", -1)) == sid]
                if not rows:
                    continue
                for row in rows:
                    if int(row.get("detected", 0)) == 1:
                        ok = False
                        break
                    if str(row.get("state", "")) not in ("occluded", "pending_lost"):
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                tail_only_after_detect[sid] = (int(last_det), int(last_frame))

        for sid, (last_det, last_frame) in tail_only_after_detect.items():
            self._remove_post_disappear_interp(all_data, frame_details, sid, last_det, last_frame)
            self._mark_last_detected_frame_as_last(frame_details, sid, last_det)


    def _remove_track_rows_in_range(self, all_data, frame_details, stable_id, start_frame, end_frame, remove_detected=True, remove_interp=True):
        if end_frame < start_frame:
            return
        sid = int(stable_id)
        s = int(start_frame)
        e = int(end_frame)

        def _keep_row(row):
            if int(row.get("track_id", -1)) != sid:
                return True
            row_is_detected = int(row.get("detected", 0)) == 1
            if row_is_detected and bool(remove_detected):
                return False
            if (not row_is_detected) and bool(remove_interp):
                return False
            return True

        for f in range(s, e + 1):
            details = frame_details.get(f, None)
            if details is None:
                continue
            details["data"] = [row for row in details.get("data", []) if _keep_row(row)]

        if all_data is None:
            return
        all_data[:] = [
            row for row in all_data
            if not (
                int(row.get("track_id", -1)) == sid
                and s <= int(row.get("frame", 0)) <= e
                and (
                    (int(row.get("detected", 0)) == 1 and bool(remove_detected))
                    or (int(row.get("detected", 0)) == 0 and bool(remove_interp))
                )
            )
        ]


    def _rollback_unconfirmed_track(self, all_data, frame_details, stable_id, first_frame, until_frame):
        self._remove_track_rows_in_range(
            all_data,
            frame_details,
            stable_id,
            int(first_frame),
            int(until_frame),
            remove_detected=not self.modules['retain_unconfirmed_observations'],
            remove_interp=True
        )


