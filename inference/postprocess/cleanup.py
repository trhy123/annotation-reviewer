"""Detection postprocessing: cleanup; uses the analyzer's shared per-video state."""
import numpy as np
import pandas as pd
from .geometry import compute_iou
from .geometry import bbox_distance


class CleanupMixin:
    def _box_contain_ratio(self, box_a, box_b):
        # Ratio of intersection area to box_b area.
        ax1 = float(box_a[0] - box_a[2] / 2.0)
        ay1 = float(box_a[1] - box_a[3] / 2.0)
        ax2 = float(box_a[0] + box_a[2] / 2.0)
        ay2 = float(box_a[1] + box_a[3] / 2.0)
        bx1 = float(box_b[0] - box_b[2] / 2.0)
        by1 = float(box_b[1] - box_b[3] / 2.0)
        bx2 = float(box_b[0] + box_b[2] / 2.0)
        by2 = float(box_b[1] + box_b[3] / 2.0)
        inter_w = max(0.0, min(ax2, bx2) - max(ax1, bx1))
        inter_h = max(0.0, min(ay2, by2) - max(ay1, by1))
        inter_area = inter_w * inter_h
        b_area = max(1.0, float(box_b[2] * box_b[3]))
        return float(inter_area / b_area)


    def _row_to_box(self, row):
        return np.array([
            float(row.get("x", 0.0)),
            float(row.get("y", 0.0)),
            float(row.get("w", 1.0)),
            float(row.get("h", 1.0)),
        ], dtype=float)


    def _append_ignored_from_row(self, details, row):
        details.setdefault("ignored", []).append({
            "x": float(row.get("x", 0.0)),
            "y": float(row.get("y", 0.0)),
            "w": float(row.get("w", 0.0)),
            "h": float(row.get("h", 0.0)),
            "confidence": float(row.get("confidence", np.nan))
        })


    def _post_ignore_short_overlaps(self, frame_details, emit_ignored=True):
        detect_rows_by_track = {}
        for frame_id, details in frame_details.items():
            for row in details.get("data", []):
                if int(row.get("detected", 0)) != 1:
                    continue
                tid = int(row.get("track_id", -1))
                if tid < 0:
                    continue
                detect_rows_by_track.setdefault(tid, []).append((int(frame_id), row))

        detect_counts = {tid: len(rows) for tid, rows in detect_rows_by_track.items()}
        ignored_track_ids = set()

        for tid, rows in detect_rows_by_track.items():
            if len(rows) <= 0 or len(rows) > int(self.parameters["GHOST_ROLLBACK_MAX_DETECTED_FRAMES"]):
                continue

            overlap_hits = 0
            host_ids = {}
            cls_name = str(rows[0][1].get("class", ""))
            for frame_id, row in rows:
                frame_rows = frame_details.get(frame_id, {}).get("data", [])
                box = self._row_to_box(row)
                best_host = None
                best_score = -1.0
                for other in frame_rows:
                    if other is row:
                        continue
                    if int(other.get("detected", 0)) != 1:
                        continue
                    if str(other.get("class", "")) != cls_name:
                        continue
                    other_tid = int(other.get("track_id", -1))
                    if other_tid == tid:
                        continue
                    other_box = self._row_to_box(other)
                    iou = compute_iou(box, other_box)
                    contain_ab = self._box_contain_ratio(box, other_box)
                    contain_ba = self._box_contain_ratio(other_box, box)
                    if (
                        iou >= float(self.parameters["POST_DUP_IOU"])
                        or contain_ab >= float(self.parameters["POST_DUP_CONTAIN"])
                        or contain_ba >= float(self.parameters["POST_DUP_CONTAIN"])
                    ):
                        score = max(iou, contain_ab, contain_ba)
                        if score > best_score:
                            best_score = score
                            best_host = other_tid
                if best_host is not None:
                    overlap_hits += 1
                    host_ids[best_host] = host_ids.get(best_host, 0) + 1

            need_hits = max(1, int(np.ceil(float(self.parameters["GHOST_ROLLBACK_OVERLAP_RATIO"]) * len(rows))))
            if overlap_hits < need_hits:
                continue
            # Require at least one clearly longer host to reduce false suppression.
            has_long_host = any(
                detect_counts.get(host_id, 0) >= (len(rows) + int(self.parameters["GHOST_ROLLBACK_HOST_EXTRA_FRAMES"]))
                for host_id in host_ids.keys()
            )
            if not has_long_host:
                continue
            ignored_track_ids.add(int(tid))

        if not ignored_track_ids:
            return set()

        for details in frame_details.values():
            new_rows = []
            for row in details.get("data", []):
                tid = int(row.get("track_id", -1))
                if tid in ignored_track_ids:
                    if bool(emit_ignored):
                        self._append_ignored_from_row(details, row)
                    continue
                new_rows.append(row)
            details["data"] = new_rows
        return ignored_track_ids


    def _post_split_merge_stabilize(self, frame_details, video_name, scale):
        # Segment-level stabilizer:
        # - detect pair conflict windows
        # - if >60% frames are dual-present, keep dual and fill short gaps
        # - else keep single winner and move loser rows to ignored
        conflict_frames = {}

        for frame_id, details in frame_details.items():
            rows = [r for r in details.get("data", []) if int(r.get("detected", 0)) == 1]
            n = len(rows)
            for i in range(n):
                ri = rows[i]
                ti = int(ri.get("track_id", -1))
                if ti < 0:
                    continue
                bi = self._row_to_box(ri)
                ci = str(ri.get("class", ""))
                for j in range(i + 1, n):
                    rj = rows[j]
                    tj = int(rj.get("track_id", -1))
                    if tj < 0 or tj == ti:
                        continue
                    if str(rj.get("class", "")) != ci:
                        continue
                    bj = self._row_to_box(rj)
                    iou = compute_iou(bi, bj)
                    dist = bbox_distance(bi, bj)
                    min_w = max(1.0, min(float(bi[2]), float(bj[2])))
                    if iou < float(self.parameters["POST_SPLIT_MERGE_PAIR_IOU"]) and dist > float(self.parameters["POST_SPLIT_MERGE_PAIR_DIST_FACTOR"]) * min_w:
                        continue
                    pair = (min(ti, tj), max(ti, tj), ci)
                    conflict_frames.setdefault(pair, set()).add(int(frame_id))

        if not conflict_frames:
            return

        def _detected_row(frame_id, tid, cls_name):
            details = frame_details.get(frame_id, {})
            for row in details.get("data", []):
                if int(row.get("detected", 0)) != 1:
                    continue
                if int(row.get("track_id", -1)) != int(tid):
                    continue
                if str(row.get("class", "")) != cls_name:
                    continue
                return row
            return None

        for (tid_a, tid_b, cls_name), fset in conflict_frames.items():
            if len(fset) < int(self.parameters["POST_SPLIT_MERGE_MIN_PAIR_FRAMES"]):
                continue
            frames = sorted(int(f) for f in fset)
            segments = []
            seg_start = frames[0]
            prev = frames[0]
            for f in frames[1:]:
                if (f - prev) <= (int(self.parameters["POST_SPLIT_MERGE_MAX_GAP_FRAMES"]) + 1):
                    prev = f
                    continue
                segments.append((seg_start, prev))
                seg_start = f
                prev = f
            segments.append((seg_start, prev))

            for seg_start, seg_end in segments:
                seg_len = int(seg_end - seg_start + 1)
                if seg_len < int(self.parameters["POST_SPLIT_MERGE_MIN_SEG_FRAMES"]):
                    continue
                seg_frames = list(range(int(seg_start), int(seg_end) + 1))

                a_rows = []
                b_rows = []
                two_count = 0
                for f in seg_frames:
                    ra = _detected_row(f, tid_a, cls_name)
                    rb = _detected_row(f, tid_b, cls_name)
                    if ra is not None:
                        a_rows.append((f, ra))
                    if rb is not None:
                        b_rows.append((f, rb))
                    if ra is not None and rb is not None:
                        two_count += 1

                two_ratio = float(two_count) / max(1.0, float(seg_len))
                if two_ratio >= float(self.parameters["POST_SPLIT_MERGE_TWO_RATIO_THRESHOLD"]):
                    # Dual-track segment: fill short missing gaps by interpolation.
                    for tid, observed in ((tid_a, a_rows), (tid_b, b_rows)):
                        if len(observed) < 2:
                            continue
                        for k in range(len(observed) - 1):
                            f1, r1 = observed[k]
                            f2, r2 = observed[k + 1]
                            gap = int(f2 - f1 - 1)
                            if gap <= 0 or gap > int(self.parameters["POST_SPLIT_MERGE_MAX_FILL_GAP_FRAMES"]):
                                continue
                            b1 = self._row_to_box(r1)
                            b2 = self._row_to_box(r2)
                            for f in range(int(f1) + 1, int(f2)):
                                if _detected_row(f, tid, cls_name) is not None:
                                    continue
                                details = frame_details.get(f, None)
                                if details is None:
                                    continue
                                if any(int(row.get("track_id", -1)) == int(tid) for row in details.get("data", [])):
                                    continue
                                ratio = float(f - f1) / max(1.0, float(f2 - f1))
                                x = float(b1[0] + (b2[0] - b1[0]) * ratio)
                                y = float(b1[1] + (b2[1] - b1[1]) * ratio)
                                w = float(b1[2] + (b2[2] - b1[2]) * ratio)
                                h = float(b1[3] + (b2[3] - b1[3]) * ratio)
                                details["data"].append(
                                    self._build_track_item(
                                        video_name, scale, int(f), int(tid), -1, 0, np.nan, w * h,
                                        cls_name, "interp", "occluded", x, y, w, h
                                    )
                                )
                else:
                    # Single-track segment: keep winner, move loser to ignored.
                    count_a = len(a_rows)
                    count_b = len(b_rows)
                    winner = int(tid_a) if (count_a > count_b or (count_a == count_b and int(tid_a) < int(tid_b))) else int(tid_b)
                    loser = int(tid_b) if winner == int(tid_a) else int(tid_a)
                    for f in seg_frames:
                        details = frame_details.get(f, None)
                        if details is None:
                            continue
                        new_rows = []
                        for row in details.get("data", []):
                            if int(row.get("track_id", -1)) == loser and str(row.get("class", "")) == cls_name:
                                self._append_ignored_from_row(details, row)
                                continue
                            new_rows.append(row)
                        details["data"] = new_rows


    def _run_post_ignore_module(self, frame_details, video_name, scale):
        # Fully decoupled from online tracker state: post-process only.
        if not bool(self.modules["post_ignore"]):
            return
        for details in frame_details.values():
            details.setdefault("ignored", [])
        self._post_split_merge_stabilize(frame_details, video_name, scale)


    def _dedupe_same_frame_detected(self, frame_details):
        for details in frame_details.values():
            rows = details.get('data', [])
            best_idx = {}
            best_conf = {}
            for idx, item in enumerate(rows):
                if int(item.get('detected', 0)) != 1:
                    continue
                tid = int(item.get('track_id', -1))
                conf = float(item.get('confidence')) if pd.notna(item.get('confidence')) else -1e9
                if tid not in best_idx or conf > best_conf[tid]:
                    best_idx[tid] = idx
                    best_conf[tid] = conf

            if not best_idx:
                continue
            keep_detected_index = set(best_idx.values())
            filtered = []
            for idx, item in enumerate(rows):
                if int(item.get('detected', 0)) == 1 and idx not in keep_detected_index:
                    continue
                filtered.append(item)
            details['data'] = filtered


    def _sort_frame_details_data(self, frame_details):
        for details in frame_details.values():
            details['data'].sort(
                key=lambda d: (
                    -int(d.get('detected', 0)),
                    int(d.get('track_id', -1)),
                    str(d.get('class', ''))
                )
            )


    def _mark_first_and_last_windows(self, frame_details):
        for details in frame_details.values():
            for item in details['data']:
                item['is_first_frame'] = False
                item['is_last_frame'] = False

        per_track_frames = {}
        for frame_id, details in frame_details.items():
            for item in details['data']:
                if int(item.get('detected', 0)) != 1:
                    continue
                per_track_frames.setdefault(item['track_id'], set()).add(frame_id)

        for track_id, frames in per_track_frames.items():
            if not frames:
                continue
            first_anchor = int(min(frames))
            last_anchor = int(max(frames))
            first_frames = {first_anchor, first_anchor + 1, first_anchor + 2}
            last_frames = {last_anchor - 2, last_anchor - 1, last_anchor}
            candidate_frames = sorted(first_frames.union(last_frames))
            for f in candidate_frames:
                if f not in frame_details:
                    continue
                for item in frame_details[f]['data']:
                    if item['track_id'] != track_id:
                        continue
                    if f in first_frames:
                        item['is_first_frame'] = True
                    if f in last_frames:
                        item['is_last_frame'] = True


    def _stage_publish(self, ctx):
        camera_motion_row = {
            "camera_motion_dx": float(ctx.frame_camera_motion.get("dx", 0.0)),
            "camera_motion_dy": float(ctx.frame_camera_motion.get("dy", 0.0)),
        }
        for item in ctx.current_frame_data:
            item.update(camera_motion_row)
        bee_count = sum(1 for item in ctx.current_frame_data if item['class'] == 'bee')
        hornet_count = sum(1 for item in ctx.current_frame_data if item['class'] == 'hornet')
        ctx.frame_details[ctx.frame_id] = {
            'data': ctx.current_frame_data,
            'ignored': (ctx.ignored_frame_data if bool(self.modules["post_ignore"]) else []),
            'motion_arrows': [],
            'camera_motion': dict(ctx.frame_camera_motion),
            'bee_count': bee_count,
            'hornet_count': hornet_count
        }
        self._update_recent_bee_history(ctx.frame_id, ctx.detections)
        if self.enable_relink_debug:
            ctx.frame_details[ctx.frame_id]['relink_diag'] = dict(ctx.relink_diag)

